"""Reconstruct local quota windows from server-reported reset times and observed meters."""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import sqlite3


RANK = {"free": 0, "go": 1, "plus": 2, "prolite": 3, "pro": 4, "promax": 5}
# Clients compute reset_at from a relative server header. A mode-based bin does not chain
# successive small differences into one window. Distinct corroborated resets are retained.
RESET_JITTER = 90
SCHEMA = [
    """CREATE TABLE cycles(id INTEGER PRIMARY KEY,bucket TEXT,limit_id TEXT,account TEXT,
    window_minutes INTEGER,start_at REAL,reset_at INTEGER,first_seen REAL,last_seen REAL,
    completeness TEXT,reason TEXT,plans TEXT,min_used REAL,max_used REAL,closure TEXT)""",
    """CREATE TABLE cycle_segments(cycle_id INTEGER,plan TEXT,first_seen REAL,last_seen REAL,
    first_used REAL,last_used REAL,min_used REAL,max_used REAL,observations INTEGER,
    reconciled_labels INTEGER,exhausted_at REAL)""",
    """CREATE TABLE cycle_events(cycle_id INTEGER,event_id INTEGER,plan TEXT,method TEXT,
    PRIMARY KEY(cycle_id,event_id)) WITHOUT ROWID""",
    """CREATE TABLE transitions(ts REAL,bucket TEXT,lower_plan TEXT,higher_plan TEXT,
    decision TEXT,reason TEXT,evidence_json TEXT,from_cycle INTEGER,to_cycle INTEGER)""",
    """CREATE TABLE audit_findings(ts REAL,end_ts REAL,kind TEXT,detail TEXT,source TEXT,n INTEGER)""",
]


@dataclass(slots=True)
class Obs:
    id: int
    ts: float
    session: str
    account: str
    limit: str
    plan: str
    bucket: str
    minutes: int
    reset: int
    used: float
    anchor: int = 0
    cid: int = 0
    meter_plan: str = None

    def meter(self):
        return self.limit, self.bucket, self.minutes


@dataclass
class Segment:
    rows: list
    plan: str
    cid: int = 0

    @property
    def first(self):
        return self.rows[0]

    @property
    def last(self):
        return self.rows[-1]

    @property
    def account(self):
        return next((r.account for r in self.rows if r.account), None)


def anchors(rows):
    counts = defaultdict(Counter)
    for r in rows:
        counts[r.meter()][r.reset] += 1
    lookup = {}
    for meter, histogram in counts.items():
        keys = sorted(histogram)
        normalized = {}
        for t, _ in histogram.most_common():
            if t in normalized:
                continue
            for other in keys[
                bisect_left(keys, t - RESET_JITTER) : bisect_right(
                    keys, t + RESET_JITTER
                )
            ]:
                normalized.setdefault(other, t)
        lookup[meter] = normalized
    for r in rows:
        r.anchor = lookup[r.meter()][r.reset]
    # Slow responses can report the same deadline late. Accept a secondary, rare
    # cluster only if a dominant cluster independently shows the same meter at that time.
    groups = defaultdict(lambda: defaultdict(list))
    for r in rows:
        groups[r.meter()][r.anchor].append(r)
    for family in groups.values():
        times = {key: [r.ts for r in vals] for key, vals in family.items()}
        by_session = defaultdict(list)
        for key, values in family.items():
            for r in values:
                by_session[key, r.session].append(r)
        session_times = {
            pair: [r.ts for r in vals] for pair, vals in by_session.items()
        }
        for key, vals in family.items():
            near = [
                other
                for other, main in family.items()
                if 0 < abs(other - key) <= 900 and len(main) >= max(20, 10 * len(vals))
            ]
            for r in vals:
                for other in near:
                    i = bisect_left(times[other], r.ts)
                    immediate = any(
                        abs(v.ts - r.ts) <= 180
                        and abs(v.used - r.used) <= 1
                        and (not r.plan or not v.plan or r.plan == v.plan)
                        for v in family[other][max(0, i - 2) : i + 2]
                    )
                    around = family[other][max(0, i - 1) : i + 1]
                    bracket = (
                        len(around) == 2
                        and around[0].ts <= r.ts <= around[1].ts
                        and all(
                            abs(v.ts - r.ts) <= 1800
                            and abs(v.used - r.used) <= 2
                            and (not r.plan or not v.plan or r.plan == v.plan)
                            for v in around
                        )
                    )
                    synchronized = (
                        abs(other - key) <= 180
                        and len(around) == 2
                        and around[0].ts <= r.ts <= around[1].ts
                        and all(
                            abs(v.ts - r.ts) <= 60
                            and v.used == r.used
                            and (
                                not r.account or not v.account or r.account == v.account
                            )
                            for v in around
                        )
                    )
                    same = by_session.get((other, r.session), [])
                    j = bisect_left(session_times.get((other, r.session), []), r.ts)
                    local = 0 < j < len(same) and all(
                        abs(v.ts - r.ts) <= 7200
                        and abs(v.used - r.used) <= 2
                        and (not r.plan or not v.plan or r.plan == v.plan)
                        for v in same[j - 1 : j + 1]
                    )
                    if immediate or bracket or local or synchronized:
                        r.anchor = other
                        break


def runs(rows):
    """Separate a sustained near-zero meter after exhaustion, including close reset anchors."""
    start = 0
    max_used = -1
    for i, r in enumerate(rows):
        if i and max_used >= 99 and r.used <= 2:
            following = rows[i + 1 : i + 4]
            if following and all(v.used < 20 for v in following):
                yield rows[start:i]
                start, max_used = i, -1
        max_used = max(max_used, r.used)
    yield rows[start:]


def reconcile_tiers(group):
    """Detect an old client's retained plan label across a re-denomination.

    Require a sharp nonzero drop on that client, independent new-tier samples on
    a different thread, and at least two distinct matching percentages over time.
    Preserve the original label on every input row and in the canonical ledger.
    """
    changes = []
    for high in {r.plan for r in group if r.plan in RANK}:
        high_rows = [r for r in group if r.plan == high]
        first = high_rows[0]
        times = [r.ts for r in high_rows]
        low_threads = defaultdict(list)
        for r in group:
            if r.plan in RANK and RANK[r.plan] < RANK[high]:
                low_threads[r.session, r.plan].append(r)
        for (sid, low), series in low_threads.items():
            if first.ts < series[0].ts or first.ts > series[-1].ts:
                continue
            for i, (a, b) in enumerate(zip(series, series[1:]), 1):
                if not (
                    a.used - b.used >= 15
                    and 0 < b.used <= a.used * 0.65
                    and abs(b.ts - first.ts) <= 1800
                    and a.ts <= first.ts
                ):
                    continue
                overlaps = []
                for r in series[i:]:
                    j = bisect_left(times, r.ts)
                    neighbours = high_rows[max(0, j - 1) : j + 1]
                    if any(
                        v.session != sid
                        and abs(v.ts - r.ts) <= 120
                        and abs(v.used - r.used) <= 1
                        and (not v.account or not r.account or v.account == r.account)
                        for v in neighbours
                    ):
                        overlaps.append(r)
                if (
                    len(overlaps) < 3
                    or overlaps[-1].ts - overlaps[0].ts < 120
                    or len({r.used for r in overlaps}) < 2
                ):
                    continue
                end = overlaps[-1].ts + 120
                affected = [r for r in series[i:] if r.ts <= end]
                for r in affected:
                    r.meter_plan = high
                changes.append(
                    (
                        a.ts,
                        affected[-1].ts,
                        "retained-plan-label",
                        f"旧端仍报 {low}，同线程用量从 {a.used:g}% 降至 {b.used:g}%；与独立 {high} 线程有 {len(overlaps)} 次同步读数，保留原标签并按折算后的档位分段",
                        "Codex.limits",
                        len(affected),
                    )
                )
                break
    return changes


def make_segments(rows, notes):
    fingerprints = defaultdict(list)
    for r in rows:
        fingerprints[r.meter(), r.anchor].append(r)
    result = []
    for group in fingerprints.values():
        notes.extend(reconcile_tiers(group))
        strong = {r.account for r in group if (r.account or "").startswith("pool-")}
        scoped = {r.account for r in group if r.account and r.account not in strong}
        if strong or len(scoped) > 1:
            # A creator-scoped account and a proxy billing identity have independent
            # namespaces. Conflicting creators of threads can consume the same meter.
            for r in group:
                if r.account not in strong:
                    r.account = None
        owners = {r.account for r in group if r.account}
        unique_owner = next(iter(owners)) if len(owners) == 1 else None
        accounts = defaultdict(list)
        for r in group:
            accounts[r.account or unique_owner].append(r)
        for owned in accounts.values():
            by_plan = defaultdict(list)
            named = [r for r in owned if r.plan]
            times = [r.ts for r in named]
            for r in owned:
                plan = r.meter_plan or r.plan
                if not plan:
                    i = bisect_left(times, r.ts)
                    before = named[i - 1] if i else None
                    after = named[i] if i < len(named) else None
                    if (
                        before
                        and after
                        and (before.meter_plan or before.plan)
                        == (after.meter_plan or after.plan)
                    ):
                        plan = before.meter_plan or before.plan
                    else:
                        near = min(
                            (x for x in (before, after) if x),
                            key=lambda x: abs(x.ts - r.ts),
                            default=None,
                        )
                        if (
                            near
                            and abs(near.ts - r.ts) <= 60
                            and not (before and after and before.plan != after.plan)
                        ):
                            plan = near.meter_plan or near.plan
                by_plan[plan or "unknown"].append(r)
            for plan, part in by_plan.items():
                result.extend(Segment(run, plan) for run in runs(part))
    return sorted(result, key=lambda s: s.first.ts)


def transition(old, new, switches, owners, errors):
    a, b = old.last, new.first
    last = max(r.used for r in old.rows if r.ts <= b.ts) if a.ts <= b.ts else a.used
    evidence = dict(
        previous_last=a.ts,
        next_first=b.ts,
        previous_used=a.used,
        previous_max=last,
        next_used=b.used,
        previous_reset=a.anchor,
        next_reset=b.anchor,
        previous_raw_reset=a.reset,
        next_raw_reset=b.reset,
        window_minutes=b.minutes,
        previous_account=old.account,
        next_account=new.account,
    )
    explicit = next((r for r in new.rows if r.plan == new.plan), None)
    if explicit:
        evidence.update(
            first_explicit_tier_ts=explicit.ts, first_explicit_tier_used=explicit.used
        )
    if (
        old.account
        and new.account
        and old.account.startswith("pool-") == new.account.startswith("pool-")
        and old.account != new.account
    ):
        return "separate", "账号标识不同", evidence
    if abs(old.first.anchor - new.first.anchor) > RESET_JITTER or (
        a.limit,
        a.minutes,
    ) != (b.limit, b.minutes):
        if last >= 100 and a.ts <= b.ts:
            return "separate", "前一档已显示 100%，后续重置锚点不同", evidence
        return "separate", "后续记录指向另一额度窗口，触发原因未知", evidence
    if a.ts > b.ts:
        return "unknown", "不同档位记录时间重叠，无法确定切换顺序", evidence
    if last >= 100:
        return "separate", "切换前已观测到该桶显示 100%", evidence
    if a.reset <= b.ts or b.used == 0:
        return "unknown", "新档位未体现用量结转，重置或另开窗口无法排除", evidence
    if bisect_right(switches, b.ts) > bisect_right(switches, a.ts):
        return "unknown", "两次采样之间代理记录了账号切换", evidence
    involved = {r.session for r in old.rows} | {r.session for r in new.rows}
    if any(a.ts < t <= b.ts and (s in involved or not s) for t, s in errors):
        return "unknown", "档位切换区间有拒额记录，无法证明旧档尚有余额", evidence
    previous, following = {r.session for r in old.rows}, {r.session for r in new.rows}
    old_ids = {owners[s][0] for s in previous if s in owners}
    new_ids = {owners[s][0] for s in following if s in owners}
    evidence.update(
        shared_sessions=len(previous & following),
        shared_creator=len(old_ids & new_ids),
        sample_gap_seconds=round(b.ts - a.ts),
    )
    identity = old.account and old.account == new.account
    # For non-account-scoped logs require independent ownership evidence on both sides.
    # A creator alone cannot identify the subscription charged by an account router.
    inferred = bool(
        len(old_ids) == len(new_ids) == 1
        and old_ids == new_ids
        and previous & following
    )
    plausible = (
        b.ts - a.ts <= 12 * 3600
        and abs(a.reset - b.reset) <= RESET_JITTER
        and b.used < a.used
        and last < 99
        and RANK.get(old.plan, -1) >= 0
        and RANK.get(new.plan, -1) > RANK[old.plan]
    )
    if (identity or inferred) and plausible:
        evidence["identity_basis"] = (
            "account-scoped" if identity else "thread-creator-and-shared-session"
        )
        return (
            "merge",
            "推断延续同一管：低档末次读数未满，同锚点高档首笔仍有用量",
            evidence,
        )
    return "unknown", "账号连续性、低档余额或用量结转的证据不足", evidence


def table_exists(conn, name):
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def findings(conn, rows, signals, pool, cutoff):
    report = []
    if pool is not None:
        for ts, old, new, reason in pool.execute(
            "select ts,from_account,to_account,reason from pool_switches where ts<=?",
            (cutoff,),
        ):
            if old != new:
                report.append(
                    (
                        ts,
                        ts,
                        "account-switch",
                        f"{old or '未知'} → {new} · {reason}",
                        "CodexPool.switches",
                        1,
                    )
                )
        for kind, desc in [
            ("quota_rejected", "代理收到额度拒绝，具体额度桶未知"),
            ("stream_interrupted", "上游流中断，原因未细分"),
            ("request_deadline", "请求超时，原因未细分"),
            ("upstream_unavailable", "上游不可用，原因未细分"),
        ]:
            for lo, hi, n in pool.execute(
                "select min(ts),max(ts),count(*) from pool_requests where ts<=? and outcome=? group by cast(ts/86400 as int)",
                (cutoff, kind),
            ):
                report.append((lo, hi, kind, desc, "CodexPool.requests", n))
    daily = defaultdict(list)
    for t, s, k in signals:
        daily[int(t // 86400), k].append(t)
    for (d, k), times in daily.items():
        report.append(
            (
                min(times),
                max(times),
                k,
                "当日独立客户端错误信号，不延伸为整日断网",
                "Codex.events",
                len(times),
            )
        )
    # A silent interval is evidence of missing observations, not proof of a network outage.
    ts = [r.ts for r in rows]
    for a, b in zip(ts, ts[1:]):
        if b - a >= 12 * 3600:
            report.append(
                (
                    a,
                    b,
                    "observation-gap",
                    "连续至少 12 小时无有效额度读数，离线、停用或日志缺失未能区分",
                    "Codex.limits",
                    1,
                )
            )
    for plan, bucket, minutes, start, end, n in conn.execute(
        """SELECT plan,bucket,window_minutes,min(ts),max(ts),count(*)
          FROM limits WHERE ts<=? AND plan IS NOT NULL AND window_minutes>0 AND reset_at>ts
          GROUP BY plan,bucket,window_minutes""",
        (cutoff,),
    ):
        report.append(
            (
                start,
                end,
                "meter-schema",
                f"{plan} · {bucket} · {minutes} 分钟；本机实际报告的桶结构",
                "Codex.limits",
                n,
            )
        )
    return report


def assign_events(conn, rows, cycle_segments, cutoff):
    # Attribute only unambiguous pairs of bracketing samples, or a near-simultaneous
    # endpoint in the same session. Never smear a time budget across all app activity.
    streams = defaultdict(lambda: defaultdict(list))
    for r in rows:
        streams[r.session][r.meter()].append(r)
    attributed_plan = {id(r): s.plan for s in cycle_segments for r in s.rows}
    indexed = {
        s: {m: ([r.ts for r in vals], vals) for m, vals in series.items()}
        for s, series in streams.items()
    }
    inserts = []
    for eid, ts, sid, acc, plan in conn.execute(
        "SELECT id,ts,session,account,plan FROM events WHERE ts<=?", (cutoff,)
    ):
        for (lid, b, w), (times, vals) in indexed.get(sid, {}).items():
            i = bisect_left(times, ts)
            if i < len(times) and times[i] == ts:
                matches = vals[i : bisect_right(times, ts)]
                if len({r.cid for r in matches}) != 1:
                    continue
                r = matches[0]
                how = "snapshot"
            else:
                left = vals[i - 1] if i else None
                right = vals[i] if i < len(vals) else None
                if (
                    left
                    and right
                    and left.cid == right.cid
                    and right.ts - left.ts <= 1800
                    and attributed_plan[id(left)] == attributed_plan[id(right)]
                ):
                    r = left
                    how = "bracket"
                else:
                    r = min(
                        (v for v in (left, right) if v),
                        key=lambda v: abs(v.ts - ts),
                        default=None,
                    )
                    if (
                        not r
                        or abs(r.ts - ts) > 2
                        or (
                            left
                            and right
                            and left.cid != right.cid
                            and min(abs(left.ts - ts), abs(right.ts - ts)) > 0.25
                        )
                    ):
                        continue
                    how = "adjacent"
            p = attributed_plan[id(r)]
            reconciled = bool(r.meter_plan and r.plan == plan and r.meter_plan == p)
            if (
                r.account
                and acc
                and acc.startswith("pool-") == r.account.startswith("pool-")
                and acc != r.account
            ) or (plan and p != "unknown" and plan != p and not reconciled):
                continue
            if not (r.anchor - w * 60 - RESET_JITTER <= ts < r.anchor + RESET_JITTER):
                continue
            inserts.append(
                (
                    r.cid,
                    eid,
                    p if reconciled else plan or p,
                    how + "-tier-inferred" if reconciled else how,
                )
            )
            if len(inserts) >= 10000:
                conn.executemany(
                    "INSERT OR IGNORE INTO cycle_events VALUES(?,?,?,?)", inserts
                )
                inserts.clear()
    conn.executemany("INSERT OR IGNORE INTO cycle_events VALUES(?,?,?,?)", inserts)


def build_cycles(conn, cutoff_epoch, pool_path=None):
    cutoff = float(cutoff_epoch)
    records = conn.execute(
        """SELECT id,ts,session,account,limit_id,plan,bucket,window_minutes,reset_at,used
        FROM limits WHERE ts<=? AND window_minutes>0 AND used BETWEEN 0 AND 100
        AND reset_at>ts AND reset_at<=ts+window_minutes*60+300 ORDER BY ts,id""",
        (cutoff,),
    )
    rows = [Obs(*v) for v in records]
    # An independently matched proxy settlement is stronger than the creator of a
    # thread. Use it only on same-session samples with an adjacent completion.
    cols = {r[1] for r in conn.execute("pragma table_info(events)")}
    if "account_basis" in cols:
        proxy = defaultdict(list)
        for sid, ts, acc in conn.execute(
            """SELECT session,ts,account FROM events WHERE ts<=?
              AND account_basis='proxy-request' AND account IS NOT NULL ORDER BY ts""",
            (cutoff,),
        ):
            proxy[sid].append((ts, acc))
        for r in rows:
            timeline = proxy.get(r.session, [])
            i = bisect_left(timeline, (r.ts - 2, ""))
            j = bisect_left(timeline, (r.ts + 2.000001, ""))
            ids = {acc for _, acc in timeline[i:j]}
            if len(ids) == 1:
                r.account = next(iter(ids))
    anchors(rows)
    reconciled_notes = []
    parts = make_segments(rows, reconciled_notes)
    owners = (
        dict(
            (s, (a, t))
            for s, a, t in conn.execute(
                "select session,creator_account,created_at from thread_owners"
            )
            if a
        )
        if table_exists(conn, "thread_owners")
        else {}
    )
    sig = (
        list(conn.execute("SELECT ts,session,kind FROM signals WHERE ts<=?", (cutoff,)))
        if table_exists(conn, "signals")
        else []
    )
    limit_errors = [(t, s) for t, s, k in sig if k == "limit-error"]
    source = (
        Path(pool_path)
        if pool_path
        else Path(__file__).parent / ".private/pool.sqlite3"
    )
    pool = (
        sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
        if source.is_file()
        else None
    )
    try:
        switches = (
            sorted(
                t[0]
                for t in pool.execute(
                    "select ts from pool_switches where ts<=?", (cutoff,)
                )
            )
            if pool
            else []
        )
        notes = findings(conn, rows, sig, pool, cutoff) + reconciled_notes
        proxy_rejects = (
            sorted(
                t[0]
                for t in pool.execute(
                    "select ts from pool_requests where ts<=? and outcome='quota_rejected'",
                    (cutoff,),
                )
            )
            if pool
            else []
        )
    finally:
        if pool:
            pool.close()
    seq = defaultdict(list)
    part_times = {id(s): [r.ts for r in s.rows] for s in parts}
    next_id = 1
    changes = []
    ambiguous = set()
    all_plans = defaultdict(set)
    for s in parts:
        if s.plan != "unknown":
            all_plans[s.first.meter(), s.first.anchor].add(s.plan)
    for current in parts:
        b = current.first
        prior = seq[b.limit, b.minutes]
        # Prefer the preceding segment of this anchor. If absent, compare the last
        # non-overlapping named plan. Distinct concurrent accounts have separate IDs.
        named = [s for s in prior if s.plan != "unknown" and current.plan != "unknown"]
        same = [
            s
            for s in named
            if abs(s.first.anchor - b.anchor) <= RESET_JITTER and s.plan != current.plan
        ]
        old = max(same, key=lambda s: s.last.ts, default=None)
        if not old:

            def latest_before(s):
                points = part_times[id(s)]
                pos = bisect_right(points, b.ts) - 1
                return points[pos] if pos >= 0 else float("-inf")

            old = max(named, key=latest_before, default=None)
        if (
            old
            and old.plan == current.plan
            and old.first.anchor != b.anchor
            and current.first.used <= 1
            and old.last.ts <= b.ts < old.first.anchor - RESET_JITTER
        ):
            within = bisect_right(switches, b.ts) - bisect_right(switches, old.last.ts)
            notes.append(
                (
                    old.last.ts,
                    b.ts,
                    "new-window-before-expiry",
                    f"{current.plan} 的 {b.minutes} 分钟桶在旧到期前有了新锚点，前次 {old.last.used:g}%，新窗口 {b.used:g}%，间隔内代理记录 {within} 次切换；重置或换号原因未归属",
                    "Codex.limits",
                    1,
                )
            )
        cid = next_id
        unnamed = next(
            (
                s
                for s in reversed(prior)
                if s.first.meter() == b.meter()
                and s.first.anchor == b.anchor
                and s.account == current.account
                and "unknown" in (s.plan, current.plan)
                and len(all_plans[b.meter(), b.anchor]) == 1
            ),
            None,
        )
        if unnamed:
            cid = unnamed.cid
        if (
            old
            and old.plan != current.plan
            and (not unnamed or old.first.anchor != b.anchor)
        ):
            decision, reason, evidence = transition(
                old, current, switches, owners, limit_errors
            )
            lo, hi = old.last.ts, b.ts
            if hi >= lo:
                q = conn.execute(
                    """SELECT count(*),coalesce(sum(total),0),
                  count(*) FILTER (WHERE plan IS NULL OR plan='unknown'),
                  coalesce(sum(total) FILTER (WHERE plan IS NULL OR plan='unknown'),0)
                  FROM events WHERE ts>? AND ts<?""",
                    (lo, hi),
                ).fetchone()
                evidence.update(
                    gap_requests=q[0],
                    gap_tokens=q[1],
                    gap_unknown_plan_requests=q[2],
                    gap_unknown_plan_tokens=q[3],
                    gap_proxy_rejections=bisect_right(proxy_rejects, hi)
                    - bisect_right(proxy_rejects, lo),
                    gap_proxy_switches=bisect_right(switches, hi)
                    - bisect_right(switches, lo),
                    gap_client_limit_errors=sum(
                        lo < t <= hi for t, _, k in sig if k == "limit-error"
                    ),
                )
                siblings = conn.execute(
                    """SELECT bucket,window_minutes,used,reset_at FROM limits
                    WHERE session=? AND ts=? AND limit_id=? AND bucket<>?
                    AND reset_at>? AND window_minutes>0""",
                    (old.last.session, lo, b.limit, old.last.bucket, hi),
                ).fetchall()
                evidence["prior_other_active_meters"] = siblings
                if any(x[2] >= 100 for x in siblings):
                    decision, reason = (
                        "separate",
                        "切换前同次快照中的另一有效额度桶已显示 100%",
                    )
                elif decision == "merge" and evidence["gap_proxy_rejections"]:
                    decision, reason = (
                        "unknown",
                        "采样区间出现代理拒额，无法确定所属额度桶",
                    )
            if decision == "merge":
                cid = old.cid
            if decision == "unknown" and old.first.anchor == b.anchor:
                ambiguous.update((old.cid, cid))
            changes.append(
                (
                    b.ts,
                    b.bucket,
                    old.plan,
                    current.plan,
                    decision,
                    reason,
                    json.dumps(evidence, separators=(",", ":")),
                    old.cid,
                    cid,
                )
            )
        if cid == next_id:
            next_id += 1
        current.cid = cid
        for r in current.rows:
            r.cid = cid
        prior.append(current)
    groups = defaultdict(list)
    for s in parts:
        groups[s.cid].append(s)
    with conn:
        if not conn.in_transaction:
            conn.execute("BEGIN")
        for name in [
            "cycle_events",
            "cycle_segments",
            "transitions",
            "audit_findings",
            "cycles",
        ]:
            conn.execute("DROP TABLE IF EXISTS " + name)
        for ddl in SCHEMA:
            conn.execute(ddl)
        conn.executemany("INSERT INTO transitions VALUES(?,?,?,?,?,?,?,?,?)", changes)
        for cid, segments in groups.items():
            samples = sorted((r for s in segments for r in s.rows), key=lambda r: r.ts)
            a, b = samples[0], samples[-1]
            start = a.anchor - a.minutes * 60
            seen_start = (
                a.used <= 1
                and abs(a.ts - start) <= min(1800, a.minutes * 6) + RESET_JITTER
            )
            saturated = max(r.used for r in samples) >= 100
            last_account = next(
                (s.account for s in reversed(segments) if s.account), None
            )
            horizon = min(1800, a.minutes * 6) + RESET_JITTER
            near_rollover = next(
                (
                    s
                    for s in parts
                    if s.first.meter() == a.meter()
                    and s.cid != cid
                    and s.first.anchor > a.anchor + RESET_JITTER
                    and a.anchor - 2 <= s.first.ts <= a.anchor + horizon
                    and s.first.used <= 1
                    and abs(s.first.ts - (s.first.anchor - s.first.minutes * 60))
                    <= horizon
                    and (
                        (last_account and last_account == s.account)
                        or b.session == s.first.session
                    )
                ),
                None,
            )
            natural = bool(near_rollover and a.anchor - horizon <= b.ts <= a.anchor + 2)
            closure = (
                "exhausted-and-reset"
                if saturated and natural
                else "exhausted"
                if saturated
                else "observed-reset"
                if natural
                else "unobserved"
            )
            if cid in ambiguous:
                status, reason = "unknown", "切档归属证据不足，保留独立分段"
            elif seen_start and saturated:
                status, reason = "complete", "起点附近显示 ≤1%，同一窗口随后显示 100%"
            elif seen_start and natural:
                status, reason = (
                    "complete",
                    "起点附近显示 ≤1%，到期两侧读数确认后续窗口已重新计量",
                )
            elif seen_start and cutoff < a.anchor:
                status, reason = "open", "截止时报告的到期时间尚未来到，未观测到耗尽"
            else:
                status, reason = (
                    "partial",
                    "首尾未充分覆盖，或到期前缺少耗尽及实际重置证据",
                )
            acc = next((s.account for s in segments if s.account), None)
            conn.execute(
                "INSERT INTO cycles VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    cid,
                    a.bucket,
                    a.limit,
                    acc,
                    a.minutes,
                    start,
                    a.anchor,
                    a.ts,
                    b.ts,
                    status,
                    reason,
                    "+".join(dict.fromkeys(s.plan for s in segments)),
                    min(r.used for r in samples),
                    max(r.used for r in samples),
                    closure,
                ),
            )
            for s in segments:
                uses = [r.used for r in s.rows]
                conn.execute(
                    "INSERT INTO cycle_segments VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        cid,
                        s.plan,
                        s.first.ts,
                        s.last.ts,
                        uses[0],
                        uses[-1],
                        min(uses),
                        max(uses),
                        len(uses),
                        sum(bool(r.meter_plan) for r in s.rows),
                        next((r.ts for r in s.rows if r.used >= 100), None),
                    ),
                )
        conn.executemany("INSERT INTO audit_findings VALUES(?,?,?,?,?,?)", notes)
        assign_events(conn, rows, parts, cutoff)
        conn.execute("CREATE INDEX cycle_member_event ON cycle_events(event_id)")
        conn.execute("CREATE INDEX cycle_member_plan ON cycle_events(cycle_id,plan)")
    return {
        "windows": len(groups),
        "segments": len(parts),
        "transitions": len(changes),
        "observations": len(rows),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default=".private/usage.sqlite3")
    parser.add_argument("--cutoff", required=True)
    args = parser.parse_args()
    when = datetime.fromisoformat(args.cutoff)
    if not when.tzinfo:
        parser.error("specify a timezone")
    with sqlite3.connect(args.db, timeout=60) as c:
        print(json.dumps(build_cycles(c, when.timestamp())))
