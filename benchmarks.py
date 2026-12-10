"""Public measurement cohorts. All observation dates below are in 2026.

Peer values remain attributed to their authors. No local identifiers or
telemetry are required to look them up.
"""

from datetime import date, datetime, timezone

HELP = "https://help.openai.com/en/articles/"
RELEASE = HELP + "6825453-chatgpt-release-notes"
TIERS = HELP + "9793128-about-chatgpt-pro-tiers"
RESETS = HELP + "20001498-how-resets-work-in-codex"
ASTRA = HELP + "20001516-managing-usage-with-gpt-6-astra-in-work-and-codex"
MERGER = HELP + "20001625-understanding-chatgpt-and-codex-usage-limits"
CORRECTION = "https://x.com/thsottiaux/status/2125784147889393806"
TEMPORARY = "https://community.openai.com/t/feature-request-replace-weekly-usage-limits-with-a-5-hour-rolling-window/1387606/2"


def _policy(day, title, plans, note, url):
    return dict(date=day, title=title, plans=plans, note=note, url=url, source=url)


POLICIES = [
    _policy(
        "2026-04-09",
        "Pro $100 上线及限时加量",
        ["plus", "prolite", "pro"],
        "官方公布 Pro $100 常规额度为 Plus 的 5 倍，活动期间最高 10 倍。Pro $200 当时的活动持续至 5 月 31 日。",
        RELEASE,
    ),
    _policy(
        "2026-07-23",
        "五小时窗口短期调整",
        [],
        "OpenAI 支持说明五小时限制曾因事件临时移除。当时是否适用仍须查看本机账户的计量记录。",
        TEMPORARY,
    ),
    _policy(
        "2026-07-30",
        "GPT-5.6 Terra / Luna 消耗变化",
        [],
        "官方降低两款模型的 API 价格和信用点消耗，订阅标价与配额预算不变。",
        "https://openai.com/index/advancing-the-price-performance-frontier-with-gpt-5-6/",
    ),
    _policy(
        "2026-09-03",
        "Astra 上线期间发放可留存的重置",
        ["plus", "prolite", "pro", "business"],
        "9 月 3、4 日各有一次合资格发放。获赠记录只能证明持有，需另查是否使用。",
        ASTRA,
    ),
    _policy(
        "2026-09-07",
        "合资格账户自动重置",
        ["plus", "prolite", "pro", "business"],
        "官方确认当日对部分账户自动刷新。具体用户和受影响窗口以自身额度观测为准。",
        ASTRA,
    ),
    _policy(
        "2026-09-29",
        "Pro $500 上线，Pro $200 出现不同额度群组",
        ["pro", "promax"],
        "新 Pro $500 提供 Ultrafast。Pro $200 后续出现高、低两组额度，单凭 pro 标签不能区分。",
        RELEASE,
    ),
    _policy(
        "2026-10-29",
        "Pro 周额度调整",
        ["prolite", "pro", "promax"],
        "Pro $100/$500 额度翻倍。Pro $200 仅先前额度较低的群组翻倍，较高群组维持原额；Plus 不变。",
        TIERS,
    ),
    _policy(
        "2026-11-17",
        "GPT-6.2 上线，增加按模型区分的加速计量",
        ["pro", "promax"],
        "GPT-6.2 Sol / Astra 开始供应。不同模型与速度组合可消耗不同额度。",
        "https://openai.com/index/introducing-gpt-6-2-astra-sol/",
    ),
    _policy(
        "2026-11-26",
        "GPT-6.2 订阅计量纠正公告",
        ["go", "plus", "prolite", "pro", "promax", "business"],
        "OpenAI 的 Codex 负责人报告，先前多数用户的 6.2 用量被低估。修正后 Astra 和 Sol 较上周分别快 40% 和 25% 触限，既往差额不追收。公告发放的是可留存重置，个体切换时刻未知。",
        CORRECTION,
    ),
    _policy(
        "2026-12",
        "计划逐步合并 ChatGPT 与 Codex 用量",
        ["plus", "prolite", "pro", "promax", "business"],
        "官方预告 12 月推广，Instant chat 例外。主推广期在本次截止之后，历史记录需独立确认是否参加提前试行。",
        MERGER,
    ),
]

MULLET = "https://mulletiq.com/blog/claude-max-5x-vs-codex-pro"
FINOPS = "https://finopsllm.com/research/codex-pro-100-heavy-user-resets-log"
WOKEY = "https://wokey.ai/codex-usage-limits"
MESMER = "https://mesmer.tools/blog/codex-usage-limits"
REDDIT_500 = "https://www.reddit.com/r/OpenaiCodex/comments/1xv3ke3/500_plan_4_chats_at_sol_61_max_3_days_and_14_hours/"
FORUM_500 = "https://community.openai.com/t/1421156"
REDDIT_PLUS = "https://www.reddit.com/r/codex/comments/1y62rne/psa_after_the_second_email_allowance_has_been/"


def _sample(
    key,
    title,
    plan,
    start,
    end,
    metric,
    value,
    method,
    note,
    url,
    *,
    minutes=10080,
    model=None,
    bounds=None,
    eligibility=True,
):
    return dict(
        id=key,
        title=title,
        plan=plan,
        start=start,
        end=end,
        minutes=minutes,
        model=model,
        metric=metric,
        value=value,
        method=method,
        note=note,
        url=url,
        bounds=bounds,
        eligibility=eligibility,
    )


COMMUNITY = [
    _sample(
        "plus-09week",
        "公开数据集 · 3 个 Plus 账户 · 周窗",
        "plus",
        "2026-09-05",
        "2026-10-05",
        "tokens",
        323_978_790,
        "26 段周窗的加权整管外推",
        "按公开数据文件的 1,901 个百分点计算。分母为额度表变化，分子含缓存；各账户与模型组合存在差异。",
        "https://github.com/edynasty/codex-plus-usage-data/blob/145a926dbab9289da0242ae0cadb59be2c69760f/data/current/quota_efficiency.json",
    ),
    _sample(
        "plus-09short",
        "公开数据集 · 3 个 Plus 账户 · 五小时窗",
        "plus",
        "2026-09-05",
        "2026-10-05",
        "tokens",
        48_931_116,
        "170 段五小时窗的加权整管外推",
        "按公开数据文件的 12,104 个百分点计算。五小时窗口独立于周额度，数值含缓存。",
        "https://github.com/edynasty/codex-plus-usage-data/blob/145a926dbab9289da0242ae0cadb59be2c69760f/data/current/quota_efficiency.json",
        minutes=300,
    ),
    _sample(
        "plus-0526",
        "MesmerTools · Plus · GPT-5.5",
        "plus",
        "2026-05-31",
        "2026-06-06",
        "tokens_per_pct",
        1_720_000,
        "部分窗实测，每个百分点",
        "单账户周窗走过 32%，模型为 GPT-5.5。表中为每 1 个百分点对应的原始 Token。",
        MESMER,
        model="gpt-5.5",
    ),
    _sample(
        "plus-0612",
        "MesmerTools · Plus · GPT-5.5",
        "plus",
        "2026-06-12",
        "2026-06-18",
        "tokens_per_pct",
        900_000,
        "部分窗实测，每个百分点",
        "该周窗口观测 36 个百分点。",
        MESMER,
        model="gpt-5.5",
    ),
    _sample(
        "lite-0714",
        "MesmerTools · Pro $100 · GPT-5.6 Sol",
        "prolite",
        "2026-07-14",
        "2026-07-20",
        "tokens_per_pct",
        11_950_000,
        "部分窗实测，每个百分点",
        "该周窗口观测 29 个百分点。",
        MESMER,
        model="gpt-5.6-sol",
    ),
    _sample(
        "plus-0814",
        "MesmerTools · Plus · GPT-5.6 Sol",
        "plus",
        "2026-08-14",
        "2026-08-20",
        "tokens_per_pct",
        1_650_000,
        "部分窗实测，每个百分点",
        "该周窗口观测 81 个百分点。",
        MESMER,
        model="gpt-5.6-sol",
    ),
    _sample(
        "lite-0910",
        "MulletIQ · Pro $100 · 模型混合",
        "prolite",
        "2026-09-07",
        "2026-10-07",
        "usd",
        325,
        "百分比观测回归至整管",
        "611 段周额度读数，主要使用 Astra。作者给出 95% 重采样区间，按请求计入长上下文。",
        MULLET,
        bounds=[314, 335],
    ),
    _sample(
        "lite-1002",
        "FinOps LLM · Pro $100 · 实际耗尽",
        "prolite",
        "2026-09-30",
        "2026-10-02",
        "usd",
        100,
        "完整耗尽样本",
        "单账户 9 月 30 日 00:16 至 10 月 2 日 08:48 UTC，长会话以 GPT-6 Sol 为主。作者未详细说明超长上下文的计价实现。",
        FINOPS,
    ),
    _sample(
        "lite-1007",
        "FinOps LLM · Pro $100 · 实际耗尽",
        "prolite",
        "2026-10-07",
        "2026-10-07",
        "usd",
        234,
        "完整耗尽样本",
        "单账户 10 月 7 日 05:59 至 23:17 UTC，来源记录 100% 耗尽。",
        FINOPS,
    ),
    _sample(
        "plus-1008",
        "MulletIQ · Plus · Sol",
        "plus",
        "2026-10-08",
        "2026-10-20",
        "usd",
        63,
        "百分比观测回归至整管",
        "作者列出的首段 Plus 实测区间为 $60–73，主要使用 Sol。",
        MULLET,
        bounds=[60, 73],
        model="gpt-6.1-sol",
    ),
    _sample(
        "plus-1021",
        "MulletIQ · Plus · GPT-6.1 Sol",
        "plus",
        "2026-10-21",
        "2026-11-15",
        "usd",
        60,
        "百分比观测回归至整管",
        "作者给出的区间 $59–61。同模型的后续窗口报告了不同结果。",
        MULLET,
        bounds=[59, 61],
        model="gpt-6.1-sol",
    ),
    _sample(
        "max-1109",
        "Reddit · Pro $500 · 周额度从 0% 到 100%",
        "promax",
        "2026-11-09",
        "2026-11-10",
        "tokens",
        4_750_000_000,
        "完整耗尽样本",
        "单账户自报 19 小时用完整管，日志合计 47.5 亿 Token，输入缓存率 98.7%。发帖人描述该窗使用 Astra High，后台归因未获证实。",
        REDDIT_500,
        model="gpt-6-astra",
    ),
    _sample(
        "plus-1116",
        "Wokey · Plus · 5 个账户",
        "plus",
        "2026-11-16",
        "2026-11-23",
        "usd",
        44,
        "真实流量分段外推的跨账户中位数",
        "每段至少消耗 10 个百分点，按账户取中位数。括号为账户中间一半区间。模型混合，来源的 Pro $200 降额说法与官方 10 月 29 日更新冲突，未采信其政策说明。",
        WOKEY,
        bounds=[15, 46],
    ),
    _sample(
        "pro-1116",
        "Wokey · Pro $200 · 14 个账户",
        "pro",
        "2026-11-16",
        "2026-11-23",
        "tokens",
        2_680_000_000,
        "真实流量分段外推的跨账户中位数",
        "来源报告含缓存 26.8 亿 Token，约 94% 为缓存读取，账户实测而非模型硬上限。",
        WOKEY,
    ),
    _sample(
        "max-1115",
        "开发者社区 · Pro $500 · 多个部分窗",
        "promax",
        "2026-11-15",
        "2026-11-20",
        "tokens_per_pct",
        None,
        "部分窗实测，每个百分点",
        "多个部分窗各消耗 6–37 个百分点，速率/模型覆盖不完全且跨 GPT-6.2 上线。仅作异常案例。",
        FORUM_500,
        bounds=[2_350_000, 10_500_000],
        eligibility=False,
    ),
    _sample(
        "lite-1124",
        "开发者社区 · Pro $100 · 跨计量纠正",
        "prolite",
        "2026-11-24",
        "2026-11-26",
        "tokens_per_pct",
        None,
        "部分窗实测，每个百分点",
        "报告的多段消耗为 8–100 个百分点，跨 GPT-6.2 计量纠正。具体归属未知，无法用于同政策倍数。",
        FORUM_500,
        bounds=[16_580_000, 22_550_000],
        eligibility=False,
    ),
    _sample(
        "max-1126",
        "开发者社区 · Pro $500 · 手动重置后",
        "promax",
        "2026-11-26",
        "2026-11-26",
        "tokens_per_pct",
        83_320_000,
        "部分窗实测，每个百分点",
        "单账户 830 次调用、0%→3%。百分比取整与速度配置对该估算影响大，纠正当日时序未知。",
        FORUM_500,
        eligibility=False,
    ),
    _sample(
        "plus-1126",
        "Reddit · Plus · GPT-6.2 Sol 五小时窗",
        "plus",
        "2026-11-26",
        "2026-11-26",
        "usd",
        7.80,
        "按五小时表盘估算",
        "作者报告更新后的单账户 API 等价值，其他账户读数有差异；个人纠正时点未知。",
        REDDIT_PLUS,
        minutes=300,
        model="gpt-6.2-sol",
        eligibility=False,
    ),
]


def _day(value):
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(
            value / 1000 if abs(value) >= 1e11 else value, timezone.utc
        ).date()
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date() if value.tzinfo else None
    if isinstance(value, date):
        return value
    try:
        if len(value) == 10:
            return date.fromisoformat(value)
        return _day(datetime.fromisoformat(value.replace("Z", "+00:00")))
    except (TypeError, ValueError):
        return None


def compare_cycle(
    *,
    plan,
    start,
    end,
    minutes,
    models=(),
    total_tokens=None,
    usd=None,
    complete=False,
    exhausted=False,
    coverage=True,
    used_delta=None,
    policy_verified=True,
):
    """Comparison of observable peers sharing an intersecting date and policy.

    Monetary and per-full-pool comparisons require a documented complete,
    exhausted local pool. Partial peer samples can only compare measured
    tokens per percentage point with the exact same local measurement span.
    A partial local span requires the caller to supply its actual token sum.
    """
    first, last = _day(start), _day(end)
    if not (first and last and first <= last and coverage and policy_verified):
        return []
    if isinstance(models, str):
        models = [models]
    result = []
    for peer in COMMUNITY:
        if (
            not peer["eligibility"]
            or peer["plan"] != plan
            or peer["minutes"] != minutes
        ):
            continue
        p0, p1 = _day(peer["start"]), _day(peer["end"])
        if last < p0 or first > p1:
            continue
        if peer["model"] and set(models) != {peer["model"]}:
            continue
        # Exclude local windows straddling a material policy transition. The
        # Oct 29 Pro revision did not affect Plus. The late-Nov correction
        # includes an uncertain rollout interval, not a universal instant.
        if plan in ("prolite", "pro", "promax") and first <= date(2026, 10, 29) <= last:
            continue
        if plan == "pro" and first < date(2026, 10, 30) and last >= date(2026, 9, 29):
            continue
        affected_models = not models or any(m.startswith("gpt-6.2") for m in models)
        if (
            affected_models
            and first <= date(2026, 11, 26)
            and last >= date(2026, 11, 24)
        ):
            continue
        if peer["metric"] == "tokens_per_pct":
            if total_tokens is None or used_delta is None or not 0 < used_delta <= 100:
                continue
            local = total_tokens / used_delta
        else:
            if not complete or not exhausted:
                continue
            local = total_tokens if peer["metric"] == "tokens" else usd
        if local is None or local < 0 or peer["value"] is None:
            continue
        result.append(
            dict(
                peer_id=peer["id"],
                label=peer["title"],
                metric=peer["metric"],
                local=local,
                peer=peer["value"],
                ratio=local / peer["value"],
                url=peer["url"],
                method=peer["method"],
                note=peer["note"],
                bounds=peer["bounds"],
            )
        )
    return result
