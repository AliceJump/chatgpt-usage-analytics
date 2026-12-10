"""Public, dated Standard API price equivalents. USD per million text tokens.

The household's Codex subscription is never priced by this module. Quotes
value observable model tokens at list rates. They do not include hosted tools,
Fast/Ultrafast service, regional uplifts, monthly fees, or purchased credits.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from functools import lru_cache

from benchmarks import COMMUNITY, POLICIES, compare_cycle as compare_cycle
from comparison import comparison_candidates as comparison_candidates

CHECKED_ON = "2026-11-28"  # UTC
PRICE_LIST = "https://developers.openai.com/api/docs/pricing.md"
MODEL_BASE = "https://developers.openai.com/api/docs/models/"
CHANGES = "https://developers.openai.com/api/docs/changelog"
LAUNCH_56 = "https://openai.com/index/previewing-gpt-5-6-sol/"
JULY_56 = (
    "https://openai.com/index/advancing-the-price-performance-frontier-with-gpt-5-6/"
)
AUG_56 = "https://community.openai.com/t/20-price-reduction-for-gpt-5-6-sol-api-codex-credits-and-chatgpt-work/1391726"
THRESHOLD = 272_000
TWELVE_HOUR_START = "2026-10-20"

# Current official Standard cards rechecked on this UTC date. Only the
# models actually reverified may price later usage; the fixed snapshot
# and the historical cutoffs for all other models remain unchanged.
HISTORICAL_VERIFIED_THROUGH = {
    "gpt-6.2-astra": "2026-12-01",
    "gpt-6-luna": "2026-12-01",
}

# (first eligible UTC date, ordinary input, cache read, output)
# For older optional models a None date means only the fixed snapshot is
# supported. Dates have the resolution of the source announcement.
CARDS = {
    "gpt-6.2-astra": [("2026-11-17", 8, 0.4, 40)],
    "gpt-6.2-sol": [("2026-11-17", 2, 0.1, 10)],
    "gpt-6.1-terra": [("2026-10-26", 1, 0.05, 5)],
    "gpt-6.1-sol": [("2026-09-29", 2, 0.1, 10)],
    "gpt-6-sol": [("2026-09-22", 2, 0.2, 10)],
    "gpt-6-luna": [("2026-09-22", 0.1, 0.01, 0.5)],
    "gpt-6-astra": [("2026-09-03", 10, 1, 50)],
    "gpt-5.6-sol": [("2026-06-26", 5, 0.5, 30), ("2026-08-21", 4, 0.4, 20)],
    "gpt-5.6-terra": [("2026-06-26", 2.5, 0.25, 15), ("2026-07-30", 2, 0.2, 12)],
    "gpt-5.6-luna": [("2026-06-26", 1, 0.1, 6), ("2026-07-30", 0.2, 0.02, 1.2)],
    "gpt-5.5": [("2026-04-24", 5, 0.5, 30)],
    "gpt-5.5-pro": [("2026-04-24", 30, None, 180)],
    "gpt-5.4": [("2026-03-05", 2.5, 0.25, 15)],
    "gpt-5.4-pro": [("2026-03-05", 30, None, 180)],
    "gpt-5.4-mini": [("2026-03-17", 0.75, 0.075, 4.5)],
    "gpt-5.4-nano": [("2026-03-17", 0.2, 0.02, 1.25)],
    "gpt-5.3-codex": [("2026-02-24", 1.75, 0.175, 14)],
    "gpt-5.2": [("2025-12-11", 1.75, 0.175, 14)],
    "gpt-5.2-codex": [("2026-01-14", 1.75, 0.175, 14)],
    "gpt-5.1-codex-mini": [(None, 0.25, 0.025, 2)],
    "gpt-5.1-codex-max": [(None, 1.25, 0.125, 10)],
    "gpt-5-codex": [(None, 1.25, 0.125, 10)],
}
SNAPSHOTS = {
    "gpt-5.4-2026-03-05": "gpt-5.4",
    "gpt-5.4-mini-2026-03-17": "gpt-5.4-mini",
    "gpt-5.5-2026-04-23": "gpt-5.5",
    "gpt-5.2-2025-12-11": "gpt-5.2",
}
SESSION_SCOPE = {"gpt-5.4", "gpt-5.4-pro", "gpt-5.5", "gpt-5.5-pro"}


def _modern(model):
    return model.startswith(("gpt-6", "gpt-5.6-"))


def _day(value):
    if isinstance(value, str):
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    elif isinstance(value, (float, int)):
        value = datetime.fromtimestamp(
            value / 1000 if abs(value) >= 1e11 else value, timezone.utc
        )
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("Timezone required")
        return value.astimezone(timezone.utc).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise ValueError("Unknown usage date")


def _unpriced(status):
    return {"usd": None, "low_usd": None, "high_usd": None, "status": status}


def _card(model, basis, when):
    if basis == "snapshot":
        return CARDS[model][-1]
    if basis != "historical":
        raise ValueError("basis must be historical or snapshot")
    try:
        day = _day(when)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    if day > HISTORICAL_VERIFIED_THROUGH.get(model, CHECKED_ON):
        return None
    for card in reversed(CARDS[model]):
        if card[0] and card[0] <= day:
            return card
    return None


def quote(
    model,
    input_tokens,
    cached_tokens,
    output_tokens,
    *,
    long_context=True,
    per_request=True,
    when=None,
    basis="snapshot",
    session_long=None,
    write_30m=None,
    write_12h=None,
):
    """Price one true request or an aggregate of requests using inclusive input.

    usd, low_usd and high_usd all represent the same three-category convention
    unless separate cache-write counts were supplied. A missing request/session
    boundary produces a range, never an automatic long-context charge on a
    multi-call cumulative total. unknown_write_uplift_max_usd is separate.
    """
    model = SNAPSHOTS.get(model, model)
    if model not in CARDS:
        return _unpriced("unknown_model")
    counts = (input_tokens, cached_tokens, output_tokens)
    if any(type(n) is not int or n < 0 for n in counts):
        return _unpriced("missing_or_invalid_counts")
    fresh = input_tokens - cached_tokens
    if fresh < 0:
        return _unpriced("invalid_cache_count")
    card = _card(model, basis, when)
    if card is None:
        return _unpriced("unknown_historical_price")
    effective, input_rate, read_rate, output_rate = card
    if cached_tokens and read_rate is None:
        return _unpriced("unknown_cache_read_rate")
    modern = _modern(model)
    long_retention = modern and (basis == "snapshot" or _day(when) >= TWELVE_HOUR_START)
    # Cache writes are a subset of otherwise non-read input, not additional tokens.
    for value in (write_30m, write_12h):
        if value is not None and (type(value) is not int or value < 0):
            return _unpriced("invalid_write_count")
    written = (write_30m or 0) + (write_12h or 0)
    if (
        written > fresh
        or (written and not modern)
        or (write_12h and not long_retention)
    ):
        return _unpriced("invalid_write_count")
    input_value = (
        fresh + 0.25 * (write_30m or 0) + 1.5 * (write_12h or 0)
    ) * input_rate
    input_value += cached_tokens * (read_rate or 0)
    output_value = output_tokens * output_rate
    short = (input_value + output_value) / 1e6
    long = (input_value * 2 + output_value * 1.5) / 1e6
    eligible = long_context and (modern or model in SESSION_SCOPE)
    scope = "short"
    if eligible and model in SESSION_SCOPE and session_long is True:
        scope = "long"
    elif eligible and per_request and input_tokens > THRESHOLD:
        scope = "long"
    elif eligible and (
        (not per_request and input_tokens > THRESHOLD)
        or (model in SESSION_SCOPE and session_long is not False)
    ):
        scope = "unknown"
    low = long if scope == "long" else short
    high = short if scope == "short" else long
    missing_writes = modern and (
        write_30m is None or (long_retention and write_12h is None)
    )
    remaining = fresh - written
    write_uplift = 0
    if missing_writes and remaining:
        max_extra = 1.5 if long_retention and write_12h is None else 0.25
        write_uplift = (
            remaining * max_extra * input_rate * (1 if scope == "short" else 2) / 1e6
        )
    return {
        "usd": low if low == high else None,
        "low_usd": low,
        "high_usd": high,
        "status": "context_bounds" if low != high else scope,
        "context": scope,
        "effective": effective,
        "unknown_write_uplift_max_usd": write_uplift,
    }


@lru_cache(maxsize=1)
def reference_data():
    prices = []
    for model, cards in CARDS.items():
        for date_from, inp, read, out in cards:
            sources = [PRICE_LIST, MODEL_BASE + model]
            if model.startswith("gpt-5.6"):
                sources.append(
                    {
                        "2026-06-26": LAUNCH_56,
                        "2026-07-30": JULY_56,
                        "2026-08-21": AUG_56,
                    }[date_from]
                )
            if date_from:
                sources.append(CHANGES)
            modern = _modern(model)
            scope = (
                "request" if modern else "session" if model in SESSION_SCOPE else "none"
            )
            entry = {
                "model": model,
                "from": date_from,
                "input": inp,
                "cached": read,
                "output": out,
                "scope": scope,
                "threshold": THRESHOLD if scope != "none" else None,
                "source": MODEL_BASE + model,
                "sources": sources,
                "write_30m": inp * 1.25 if modern else None,
                "write_12h": inp * 2.5
                if modern and cards[-1][0] == date_from
                else None,
                "write_12h_from": max(date_from, TWELVE_HOUR_START)
                if modern and cards[-1][0] == date_from
                else None,
            }
            prices.append(entry)
    return {
        "checked_on": CHECKED_ON,
        "historical_verified_through": dict(HISTORICAL_VERIFIED_THROUGH),
        "prices": prices,
        "policies": POLICIES,
        "community": COMMUNITY,
        "source": PRICE_LIST,
        "notes": [
            "Standard 全球 API 标价，单位为美元／百万 Token。历史价按用量发生日选择，快照一律采用本次核实价。日期精确至 UTC 日，调价当天的小时级生效时刻未核实。",
            "输入含缓存，输出含推理。三项列价不含单列缓存写入溢价、工具费、地区附加费和加速服务。Codex 订阅实付额需以账单为准。",
            "超过 272,000 输入 Token 才触发长上下文价格。适用模型输入及缓存费率乘 2、输出乘 1.5。GPT-5.4/5.5 的官方口径为整场 session，5.6/6.x 为整次请求。",
            "请求拆分或 session 状态未知时列出短价至长价范围。无已核实 SKU 的别名、内部路由和未知模型保留为未估价。",
            "固定价目快照仍为 2026-11-28。GPT-6.2 Astra 与 GPT-6 Luna 于 2026-12-01 UTC 复核，普通输入、缓存读取、输出及长上下文价格与固定快照相同；仅这两个模型的历史价覆盖延长至该日。",
            "其他模型保持原核实日期限制。固定快照中的 GPT-5.6 Sol 促销标注截至 2026-11-30，其后的历史价未在本次更新中核实，不自动沿用旧促销价。",
        ],
    }
