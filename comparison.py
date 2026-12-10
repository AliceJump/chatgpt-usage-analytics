"""Side-by-side local and published meter observations, in comparable units."""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import date, datetime, timezone
import sqlite3

from benchmarks import COMMUNITY, compare_cycle


def _date(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).date()


def _possibly_same_account(bucket_owner, event_owner):
    # Proxy request identities are billing evidence. A thread creator is not
    # a proxy identity, and cannot exclude the router using a different login.
    if (
        bucket_owner
        and event_owner
        and bucket_owner.startswith("pool-")
        and event_owner.startswith("pool-")
    ):
        return bucket_owner == event_owner
    return True


def comparison_candidates(db):
    """Return UI rows from the sanitized audit database without modifying it.

    A strict match calls comparable *locally measured* consumption on the two
    sides. No local source certifies an account's usage on other devices.
    Context rows expose both measurements but suppress ratios.
    """
    from pricing import quote

    db_path = not isinstance(db, sqlite3.Connection)
    if db_path:
        from pathlib import Path

        db = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='cycle_events'"
        ).fetchone():
            return []
        # Keep related fields together rather than processing request content.
        events = {
            e[0]: e
            for e in db.execute("""
            SELECT id,ts,account,model,input,cached,output,total,request_input FROM events ORDER BY ts,id
        """)
        }
        times = [row[1] for row in events.values()]
        ordered_ids = list(events)
        members = defaultdict(set)
        for cid, plan, eid in db.execute(
            "SELECT cycle_id,plan,event_id FROM cycle_events"
        ):
            members[cid, plan].add(eid)
        result = []
        columns = {r[1] for r in db.execute("PRAGMA table_info(cycle_segments)")}
        exhausted_column = "s.exhausted_at" if "exhausted_at" in columns else "NULL"
        segments = db.execute(f"""
            SELECT c.id,c.account,c.window_minutes,c.reset_at,c.completeness,c.plans,
                   s.plan,s.first_seen,s.last_seen,s.first_used,s.last_used,c.limit_id,c.bucket,
                   c.start_at,{exhausted_column}
              FROM cycles c JOIN cycle_segments s ON s.cycle_id=c.id
             WHERE c.limit_id='codex' AND s.plan!='unknown'
             ORDER BY s.first_seen DESC
        """).fetchall()
        for (
            cid,
            account,
            minutes,
            reset,
            status,
            plans,
            plan,
            begin,
            end,
            p0,
            p1,
            limit_id,
            bucket,
            anchor_start,
            saturated,
        ) in segments:
            if saturated is None and "exhausted_at" not in columns and p1 >= 100:
                # Compatibility with an earlier audit snapshot. Only a raw
                # plan match can time saturation in the unreconciled schema.
                hits = db.execute(
                    """
                    SELECT ts,account FROM limits WHERE ts BETWEEN ? AND ? AND used>=100
                       AND window_minutes=? AND abs(reset_at-?)<=90 AND limit_id=? AND bucket=?
                       AND plan=? ORDER BY ts
                """,
                    (begin, end, minutes, reset, limit_id, bucket, plan),
                )
                saturated = next(
                    (t for t, a in hits if _possibly_same_account(account, a)), None
                )
            if saturated is not None:
                end = saturated
                p1 = 100
            peers = sorted(
                (
                    (
                        max(
                            (date.fromisoformat(p["start"]) - _date(end)).days,
                            (_date(begin) - date.fromisoformat(p["end"])).days,
                            0,
                        ),
                        p,
                    )
                    for p in COMMUNITY
                    if p["plan"] == plan and p["minutes"] == minutes
                ),
                key=lambda x: x[0],
            )
            # If there is no overlapping sample, show the closest available
            # within a month, labeled with the actual date gap. Never substitute tiers.
            if not peers or peers[0][0] > 31:
                continue
            full = status == "complete" and p0 == 0 and p1 == 100 and plans == plan
            scan_start = min(begin, anchor_start) if full else begin
            indexes = range(bisect_left(times, scan_start), bisect_right(times, end))
            ids = [ordered_ids[i] for i in indexes]
            group = members[cid, plan]
            captured = [events[i] for i in ids if i in group]
            if not captured:
                continue
            # Entries tied to a demonstrably different account cannot be
            # assigned here. Unknown owners are possible missing coverage.
            missing = sum(
                1
                for i in ids
                if i not in group and _possibly_same_account(account, events[i][2])
            )
            models = sorted({r[3] or "unknown" for r in captured})
            total = sum(r[7] for r in captured)
            usd_low = usd_high = 0.0
            unpriced = 0
            for _, ts, _, model, inp, cached, out, tokens, request_input in captured:
                cost = quote(
                    model,
                    inp,
                    cached,
                    out,
                    when=ts,
                    basis="historical",
                    per_request=request_input is not None and request_input == inp,
                )
                if cost["low_usd"] is None:
                    unpriced += tokens
                else:
                    usd_low += cost["low_usd"]
                    usd_high += cost["high_usd"]
            usd = usd_low if usd_low == usd_high and not unpriced else None
            delta = p1 - p0
            actual = compare_cycle(
                plan=plan,
                start=begin,
                end=end,
                minutes=minutes,
                models=models,
                total_tokens=total,
                usd=usd,
                complete=full,
                exhausted=p1 >= 100,
                coverage=(missing == 0 and plans == plan),
                used_delta=delta,
            )
            included = {v["peer_id"]: v for v in actual}
            for distance, peer in peers:
                # Include all truly overlapping candidates. Include equally
                # close samples if the best available observations are nearby.
                if distance > peers[0][0]:
                    break
                metric = peer["metric"]
                local = (
                    total
                    if metric == "tokens"
                    else (total / delta if delta > 0 else None)
                )
                if metric == "usd":
                    local = (
                        usd if usd is not None else usd_low if usd_high > 0 else None
                    )
                reasons = []
                if distance:
                    reasons.append(f"实测日期相隔 {distance} 天")
                if not peer["eligibility"]:
                    reasons.append("社区样本跨政策切换或无法核实个体纠正时点")
                if plan in ("prolite", "pro", "promax") and min(
                    _date(begin), date.fromisoformat(peer["start"])
                ) <= date(2026, 10, 29) <= max(
                    _date(end), date.fromisoformat(peer["end"])
                ):
                    reasons.append("跨 10 月 29 日 Pro 额度政策变更")
                if (
                    any(m.startswith("gpt-6.2") for m in models)
                    and _date(begin) <= date(2026, 11, 26)
                    and _date(end) >= date(2026, 11, 24)
                ):
                    reasons.append("本机窗口涉及 GPT-6.2 计量纠正，具体切换时刻未知")
                if plans != plan:
                    reasons.append("该周期含多档或未定档记录，本行仅覆盖所列订阅分段")
                if metric != "tokens_per_pct" and not full:
                    reasons.append("本机未观测完整 0%→100% 单档耗尽过程")
                if missing:
                    reasons.append(f"同时段有 {missing} 笔本机事件无法排除属于该窗")
                if peer["model"] and set(models) != {peer["model"]}:
                    reasons.append("双方模型组合不一致")
                if metric == "usd" and unpriced:
                    reasons.append(
                        f"本机有 {unpriced:,} 个 Token 未定价，显示已计价部分"
                    )
                if metric == "usd" and usd_high != usd_low:
                    reasons.append("请求或 session 边界不全，API 估值为区间")
                if metric == "tokens_per_pct" and delta <= 0:
                    reasons.append("本机分段没有可用的正百分比变化")
                match = included.get(peer["id"]) if not reasons else None
                if not reasons and not match:
                    reasons.append("无法证实政策与范围一致")
                result.append(
                    dict(
                        status="strict_match" if match else "context",
                        cycle_id=cid,
                        plan=plan,
                        minutes=minutes,
                        start=_date(begin).isoformat(),
                        end=_date(end).isoformat(),
                        start_ts=begin,
                        end_ts=end,
                        local=local,
                        metric=metric,
                        local_tokens=total,
                        local_usd_low=usd_low,
                        local_usd_high=usd_high,
                        unpriced_tokens=unpriced,
                        models=models,
                        used_from=p0,
                        used_to=p1,
                        unassigned_events=missing,
                        strict=bool(match),
                        ratio=match["ratio"] if match else None,
                        peer=peer["value"],
                        peer_low=(peer["bounds"] or [peer["value"]])[0],
                        peer_high=(peer["bounds"] or [peer["value"]])[-1],
                        peer_id=peer["id"],
                        title=peer["title"],
                        peer_start=peer["start"],
                        peer_end=peer["end"],
                        url=peer["url"],
                        method=peer["method"],
                        note=peer["note"],
                        reasons=reasons,
                        reason="；".join(reasons)
                        or "同期同档、同窗型，本机可归属流量与社区观测对照",
                    )
                )
        return sorted(result, key=lambda row: (not row["strict"], -row["start_ts"]))
    finally:
        if db_path:
            db.close()
