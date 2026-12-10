"""Build a numeric-only dashboard snapshot. Currency is calculated before grouping."""

import argparse
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile

import pricing
from settings import get_baseline_cutoff
from comparison import _possibly_same_account
from supplement import chat_catalog, reconcile_speed

ROOT = Path(__file__).resolve().parent
PRIVATE = ROOT / ".private"
CUTOFF = get_baseline_cutoff()
CN = timezone(timedelta(hours=8))
MODES = (
    ("historical", True),
    ("historical", False),
    ("snapshot", True),
    ("snapshot", False),
)

LABELS = {
    "cc_databases": "CC Switch 当前库与备份库数",
    "cc_distinct_request_ids": "CC Switch 独立请求编号",
    "cc_current_recovered": "当前代理库补回的明细",
    "cc_backup_recovered": "历史代理库额外补回的明细",
    "cc_already_present": "CC Switch 与已收录请求重合",
    "pool_already_present": "CodexPool 与其他来源重合",
    "pool_recovered": "CodexPool 单独补回的请求",
    "desktop_recovered": "桌面端单独补回的请求",
    "repeated_response_copies": "已排除的重复响应副本",
    "snapshot_response_matches": "双通道相同用量快照",
    "repeated_snapshot_copies": "已排除的重复累计快照",
    "compaction_context_estimates_excluded": "压缩上下文估值（排除）",
    "state_only_threads": "只有 state 线程计数的线程",
    "state_only_reported_tokens": "只有 state 记录的 Token（单列校验）",
    "files_rollout_plain": "普通会话明文文件",
    "files_rollout_zst": "普通会话压缩文件",
    "files_archive_zst": "归档压缩文件",
    "files_archive_plain": "归档明文文件",
    "files_probe_plain": "探测会话文件",
    "state_total_above": "状态表累计量高于自有明细的线程",
    "state_total_below": "状态表累计量低于明细的线程",
    "state_total_equal": "状态表累计量与明细相等的线程",
    "daily_exact": "分项完全相等的 CC 日×模型",
    "daily_covered-by-component-totals": "分项由账本覆盖的 CC 日×模型",
    "indexed_rollouts_present": "存在本地日志文件的截止前索引线程",
    "inherited_usage_notifications": "排除的分叉继承通知",
    "renamed_thread_files": "按文件内线程标识纠正的重命名文件",
    "cc_inherited_notifications": "CC 库内的继承通知副本",
}
SOURCE_LABELS = {
    "cc-current": "CC Switch 当前库",
    "cc-backup": "CC Switch 历史备份",
    "pool-request": "CodexPool 独有请求",
    "desktop-metric": "桌面端计量",
    "rollout-response": "Codex 响应明细",
    "rollout-snapshot": "Codex 用量快照",
    "archive-response": "Codex 归档响应",
    "rollout-last": "早期逐次用量快照",
    "pool-legacy-day": "CodexPool 日级独有计量",
    "compaction-checkpoint": "压缩检查点保留的响应计量",
}
RECOVERY_SOURCES = frozenset(SOURCE_LABELS) - {"rollout-response"}
COVERAGE = [
    "本机 ChatGPT 网页启动器可见启动、登录及会话活动。其日志未检出请求 Token 计数字段。普通网页对话用量未知，浏览器存储占用及访问次数均未折算为 Token。",
    "归档恢复写入独立的审计库。原始客户端日志保持在原位置。桌面运行日志只投影模型、时间与数值计量；未使用浏览器 Cookie、凭据库、对话文本或分词估算。",
    "服务器返回的 reset_at、窗口长度和百分比决定额度窗口。主窗口和次窗口分别看待，同一请求只计入总量一次。额度表盘走完与逐请求日志覆盖是两项证据。",
    "网络错误只定位到对应错误事件。长时间无采样若缺少传输或错误证据，保留为观测缺口。账号、档位、计量政策和模型速度模式均可能影响每个百分点的 Token。",
    "本机检查了当前与归档会话、代理及滚动备份、线程状态、运行日志、历史测速快照、桌面启动器，以及常用导出目录和可访问的回收站索引。",
]


def records(db, sql, args=()):
    return [dict(row) for row in db.execute(sql, args)]


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="snapshot-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(
                data, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def keep_initial_audit(db_path, snapshot):
    """Retain the first published cutoff ledger when source-side histories later rotate."""
    folder = PRIVATE / "initial-audit"
    if folder.is_dir():
        return
    with tempfile.TemporaryDirectory(dir=PRIVATE, prefix="initial-") as temp:
        staged = Path(temp) / "audit"
        staged.mkdir()
        with (
            closing(
                sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
            ) as src,
            closing(sqlite3.connect(staged / "usage.sqlite3")) as dest,
        ):
            src.backup(dest)
        atomic_json(staged / "dashboard.json", snapshot)
        try:
            staged.rename(folder)
        except FileExistsError:
            if not folder.is_dir():
                raise


def unmatched_in_observed_spans(cycles, unmatched):
    """Scope notes only. These observations never contribute tokens or dollars to a cycle."""
    for bucket, observations in unmatched.items():
        observations.sort(key=lambda observation: observation[0])
        times = [observation[0] for observation in observations]
        for cycle in cycles:
            if cycle["bucket"] != bucket:
                continue
            start = bisect_left(times, cycle["first_seen"])
            end = bisect_right(times, cycle["last_seen"])
            groups = {}
            for ts, model, plan, account, tokens in observations[start:end]:
                if not _possibly_same_account(cycle["account"], account):
                    continue
                after = cycle["exhausted_at"] is not None and ts > cycle["exhausted_at"]
                key = (model, plan, after)
                if key not in groups:
                    groups[key] = dict(model=model, plan=plan, after=after, n=0, t=0)
                groups[key]["n"] += 1
                groups[key]["t"] += tokens
            cycle["unassigned"] = list(groups.values())


def make_snapshot(db_path, cutoff):
    db = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    with closing(db):
        audit = {k: json.loads(v) for k, v in db.execute("select key,value from audit")}
        if abs(audit["cutoff_epoch"] - cutoff) > 0.00001:
            raise ValueError("截止点与审计库不一致")
        cycles = records(db, "select * from cycles")
        by_id = {}
        for c in cycles:
            c["id"] = str(c["id"])
            by_id[c["id"]] = c
            c["segments"] = []
            c["unassigned"] = []
        for row in records(db, "select * from cycle_segments order by first_seen"):
            by_id[str(row.pop("cycle_id"))]["segments"].append(row)
        for c in cycles:
            c["exhausted_at"] = min(
                (
                    seg["exhausted_at"]
                    for seg in c["segments"]
                    if seg.get("exhausted_at") is not None
                ),
                default=None,
            )
        associations = defaultdict(lambda: defaultdict(set))
        for (
            eid,
            cid,
            bucket,
            plan,
        ) in db.execute("""select ce.event_id,c.id,c.bucket,ce.plan from cycle_events ce
                                                     join cycles c on c.id=ce.cycle_id"""):
            associations[eid][bucket].add((str(cid), plan or "unknown"))
        long_sessions = {
            tuple(r)
            for r in db.execute(
                """select distinct session,model from events
            where session is not null and request_input>272000 and ts<=?""",
                (cutoff,),
            )
        }
        groups = {}
        unmatched = defaultdict(list)
        for e in db.execute("select * from events where ts<=? order by id", (cutoff,)):
            links = associations.get(e["id"], {})
            ids = {}
            inferred_plans = set()
            for bucket in ("primary", "secondary"):
                pair = links.get(bucket, set())
                unique = {x[0] for x in pair}
                ids[bucket] = next(iter(unique)) if len(unique) == 1 else None
                if ids[bucket]:
                    inferred_plans.update(plan for _, plan in pair if plan != "unknown")
            plan = (
                inferred_plans.pop()
                if len(inferred_plans) == 1
                else (e["plan"] or "unknown")
            )
            model = e["model"] or "unknown"
            # A recovered day bucket has no event timestamp. Its sorting key cannot
            # establish overlap with a cycle measured to the second.
            if e["request_input"] is not None:
                observation = (e["ts"], model, plan, e["account"], e["total"])
                for bucket, linked_cycle in ids.items():
                    if linked_cycle is None:
                        unmatched[bucket].append(observation)
            day = datetime.fromtimestamp(e["ts"], CN).date().isoformat()
            after = [
                bool(
                    cid
                    and by_id[cid]["exhausted_at"] is not None
                    and e["ts"] > by_id[cid]["exhausted_at"]
                )
                for cid in (ids["primary"], ids["secondary"])
            ]
            key = (
                day,
                model,
                plan,
                ids["primary"],
                ids["secondary"],
                *after,
            )
            if key not in groups:
                groups[key] = dict(
                    zip(
                        (
                            "day",
                            "model",
                            "plan",
                            "primary",
                            "secondary",
                            "after_primary",
                            "after_secondary",
                        ),
                        key,
                    ),
                    n=0,
                    i=0,
                    c=0,
                    o=0,
                    r=0,
                    t=0,
                    cost=[[0.0, 0.0, 0] for _ in MODES],
                    bounded=[0 for _ in MODES],
                    unpriced=[{} for _ in MODES],
                    recovered=0,
                    recoverySources={},
                )
            row = groups[key]
            row["n"] += 1
            source = e["source"]
            if source in RECOVERY_SOURCES:
                row["recovered"] += e["total"]
                restored = row["recoverySources"]
                restored[source] = restored.get(source, 0) + e["total"]
            for short, col in (
                ("i", "input"),
                ("c", "cached"),
                ("o", "output"),
                ("r", "reasoning"),
                ("t", "total"),
            ):
                row[short] += e[col] or 0
            for j, (basis, premium) in enumerate(MODES):
                q = pricing.quote(
                    key[1],
                    e["input"],
                    e["cached"],
                    e["output"],
                    long_context=premium,
                    per_request=e["request_input"] is not None,
                    when=e["ts"],
                    basis=basis,
                    session_long=True
                    if (e["session"], key[1]) in long_sessions
                    else None,
                )
                if q["low_usd"] is not None:
                    cost = row["cost"][j]
                    cost[0] += q["low_usd"]
                    cost[1] += q["high_usd"]
                    cost[2] += e["total"]
                    if q["status"] == "context_bounds":
                        row["bounded"][j] += e["total"]
                else:
                    missing = row["unpriced"][j]
                    reason = q["status"]
                    missing[reason] = missing.get(reason, 0) + e["total"]
        unmatched_in_observed_spans(cycles, unmatched)
        for cycle in cycles:
            cycle.pop("account", None)
        rows = list(groups.values())
        for row in rows:
            for j, cost in enumerate(row["cost"]):
                if cost[2] + sum(row["unpriced"][j].values()) != row["t"]:
                    raise ValueError("已估与未估 Token 未覆盖该分组")
                if not cost[2]:
                    cost[:2] = [None, None]
        raw_checks = dict(
            db.execute(
                "select 'records',count(*) from events union all select 'tokens',coalesce(sum(total),0) from events"
            )
        )
        if (
            sum(r["t"] for r in rows) != raw_checks["tokens"]
            or sum(r["n"] for r in rows) != raw_checks["records"]
        ):
            raise ValueError("筛选维度汇总不守恒")
        sources = records(
            db,
            "select source,count(*) n,coalesce(sum(total),0) t from events group by source order by t desc",
        )
        for s in sources:
            s["source"] = SOURCE_LABELS.get(s["source"], s["source"])
        ts = records(db, "select * from transitions order by ts desc")
        for t in ts:
            t["evidence"] = json.loads(t.pop("evidence_json"))
            for k in ("previous_account", "next_account"):
                t["evidence"].pop(k, None)
        findings = records(
            db, "select ts,end_ts,kind,detail,n from audit_findings order by ts desc"
        )
        checks = [
            [LABELS.get(k, k), v]
            for k, v in sorted(audit.items())
            if k not in ("cutoff_epoch", "cached_files", "processed_files")
        ]
        comparison = pricing.comparison_candidates(db)
        matches = [item for item in comparison if item["strict"]]
        context = [item for item in comparison if not item["strict"]]
        bucket_checks = (
            records(
                db,
                "select day,model,reported,total,ledger_tokens,status,excess_tokens from bucket_reconciliation order by day,model",
            )
            if db.execute(
                "select 1 from sqlite_master where name='bucket_reconciliation'"
            ).fetchone()
            else []
        )
        return dict(
            cutoff=cutoff,
            rows=rows,
            cycles=cycles,
            transitions=ts,
            findings=findings,
            bucket_checks=bucket_checks,
            checks=checks,
            sources=sources,
            reference=pricing.reference_data(),
            coverage=COVERAGE,
            speed=reconcile_speed(db, cutoff),
            chat=chat_catalog(db, cutoff),
            matches=matches,
            context=context,
        )


def update(cutoff=CUTOFF, *, collect=True, db_path=None, output=None):
    from ingest import run, utc
    from cycles import build_cycles

    PRIVATE.mkdir(exist_ok=True)
    cutoff_epoch = utc(cutoff)
    db_path = Path(db_path or PRIVATE / "usage.sqlite3")
    output = Path(output or PRIVATE / "dashboard.json")
    if collect:
        run(cutoff, PRIVATE, db_path)
    with closing(sqlite3.connect(db_path)) as db:
        build_cycles(db, cutoff_epoch)
    snap = make_snapshot(db_path, cutoff_epoch)
    if (
        db_path.resolve() == (PRIVATE / "usage.sqlite3").resolve()
        and output.resolve() == (PRIVATE / "dashboard.json").resolve()
        and cutoff_epoch == utc(CUTOFF)
    ):
        keep_initial_audit(db_path, snap)
    atomic_json(output, snap)
    return len(snap["rows"])


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--cutoff", default=CUTOFF)
    cli.add_argument(
        "--existing",
        action="store_true",
        help="use an already collected metering database",
    )
    cli.add_argument("--db", type=Path)
    cli.add_argument("--out", type=Path)
    opts = cli.parse_args()
    print(
        "Aggregate groups:",
        update(
            opts.cutoff, collect=not opts.existing, db_path=opts.db, output=opts.out
        ),
    )
