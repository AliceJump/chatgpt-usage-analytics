"""Whitelist local desktop metrics and independently reconcile the output-only speed report."""

import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
from datetime import datetime
from pathlib import Path
from settings import get_cc_switch_dir, get_codex_desktop_logs_dir, get_codex_home, get_token_speed_report_js

ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT / ".private"
STAMP = re.compile(rb"^(\d{4}-\d{2}-\d{2}T[\d:.]+Z)")
COUNTERS = re.compile(
    rb"\b(inputTokens|cachedInputTokens|outputTokens|reasoningOutputTokens|totalTokens)=(\d+)\b"
)
MODEL = re.compile(rb"\bmodel=(gpt-[A-Za-z0-9.-]{1,40})\b")


def desktop_metrics(cutoff):
    result = set()
    root = get_codex_desktop_logs_dir()
    for path in (root.rglob("codex-desktop-*.log") if root.is_dir() else ()):
        with path.open("rb") as stream:
            for line in stream:
                if b"inputTokens=" not in line:
                    continue
                ts, model = STAMP.match(line), MODEL.search(line)
                fields = {k.decode(): int(v) for k, v in COUNTERS.findall(line)}
                if (
                    not ts
                    or not model
                    or not {"inputTokens", "outputTokens", "totalTokens"}
                    <= fields.keys()
                ):
                    continue
                timestamp = datetime.fromisoformat(ts[1].decode()).timestamp()
                i, o, total = (
                    fields[k] for k in ("inputTokens", "outputTokens", "totalTokens")
                )
                if timestamp <= cutoff and i + o == total:
                    result.add(
                        (
                            timestamp,
                            model[1].decode(),
                            i,
                            fields.get("cachedInputTokens", 0),
                            o,
                            fields.get("reasoningOutputTokens", 0),
                            total,
                        )
                    )
    return sorted(result)


def speed_report():
    path = get_token_speed_report_js()
    if not path.is_file():
        return Counter()
    assignment = "window.CODEX_USAGE_DATA="
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text.startswith(assignment):
        return Counter()
    data = json.loads(text[len(assignment) :].removesuffix(";"))
    return Counter((int(t), data["models"][m], int(o)) for t, m, o, *_ in data["rows"])


def reconcile_speed(db, cutoff):
    """The old export lacks request IDs and input counts. Keep unmatched units visible."""
    report = Counter({k: v for k, v in speed_report().items() if k[0] <= cutoff})
    by_model = Counter()
    for (t, m, o), n in report.items():
        by_model[m] += n
    # Align multisets inside each source. A repeated request across DB snapshots only counts once.
    cc = get_cc_switch_dir()
    union = Counter()
    for path in [cc / "cc-switch.db", *cc.glob("**/db_backup_*.db")]:
        if not path.is_file():
            continue
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        try:
            rows = conn.execute(
                """SELECT created_at,coalesce(model,'unknown'),coalesce(output_tokens,0)
                                   FROM proxy_request_logs WHERE app_type='codex' AND data_source='codex_session'
                                   AND created_at BETWEEN ? AND ?""",
                (
                    min((k[0] for k in report), default=0),
                    min(cutoff, max((k[0] for k in report), default=0)),
                ),
            )
            union |= Counter(rows)
        finally:
            conn.close()
    left = report - union
    native = Counter(
        tuple(row)
        for row in db.execute(
            "SELECT CAST(ts AS INTEGER), model, output FROM events WHERE ts<=?",
            (cutoff,),
        )
    )
    # Reconcile to both candidate collections by multiset maximum so one event cannot satisfy two rows.
    residual = report - (union | native)
    # Sorted one-to-one tolerant alignment, because the proxy and client timestamp
    # request completion at different instants. With output-only data this is corroboration.
    candidates = defaultdict(list)
    for (t, m, o), n in native.items():
        candidates[m.split("/")[-1], o].extend([t] * n)
    targets = defaultdict(list)
    for (t, m, o), n in report.items():
        targets[m, o].extend([t] * n)
    nearby = 0
    for key, times in targets.items():
        pool = sorted(candidates.get(key, ()))
        pos = 0
        for t in sorted(times):
            while pos < len(pool) and pool[pos] < t - 180:
                pos += 1
            if pos < len(pool) and pool[pos] <= t + 180:
                pos += 1
                nearby += 1
    return {
        "report_rows": sum(report.values()),
        "matched_cc": sum(report.values()) - sum(left.values()),
        "matched_cc_or_events": sum(report.values()) - sum(residual.values()),
        "unmatched": sum(residual.values()),
        "unmatched_output": sum(o * n for (_, _, o), n in residual.items()),
        "near_native": nearby,
    }


def chat_catalog(db, cutoff):
    chats = {}
    for name in ("codex.db", "codex-dev.db"):
        path = get_codex_home() / "sqlite" / name
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src:
            for chat, ts in src.execute(
                """SELECT thread_id,source_created_at FROM local_thread_catalog
                WHERE source_kind='chatgpt' AND source_created_at<=?""",
                (cutoff,),
            ):
                sid = sha256(chat.encode()).hexdigest()[:20]
                chats[sid] = min(ts, chats.get(sid, ts))
    metered = {
        r[0]
        for r in db.execute(
            "SELECT DISTINCT session FROM events WHERE session IS NOT NULL"
        )
    }
    return {
        "count": len(chats),
        "earliest": min(chats.values(), default=None),
        "linked_by_id": len(metered.intersection(chats)),
    }
