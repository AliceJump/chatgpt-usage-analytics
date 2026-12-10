"""Read CodexPool's usage-only history store, keeping anonymous numeric metadata."""

import argparse
import ctypes
from ctypes import wintypes
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
from settings import get_codexpool_db


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def decode_usage(encrypted):
    source = ctypes.create_string_buffer(encrypted)
    source_blob = Blob(len(encrypted), ctypes.cast(source, ctypes.c_void_p))
    dest = Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source_blob), None, None, None, None, 1, ctypes.byref(dest)
    ):
        raise OSError(
            "CodexPool usage metadata could not be unlocked by the current user"
        )
    try:
        return json.loads(ctypes.string_at(dest.data, dest.size))
    finally:
        ctypes.memset(dest.data, 0, dest.size)
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dest.data))


def pseudonym(value):
    if value is None:
        return None
    return (
        "pool-"
        + hashlib.sha256(("codexpool-usage-account\0" + value).encode()).hexdigest()[
            :18
        ]
    )


def label(value):
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:/-]{1,100}", value)
        else "unknown"
    )


def import_pool(output_path, cutoff_epoch):
    src = get_codexpool_db()
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(target, timeout=90) as out:
        out.executescript("""
            CREATE TABLE IF NOT EXISTS pool_requests(id INTEGER PRIMARY KEY, ts REAL, account TEXT, model TEXT,
              status INTEGER,outcome TEXT,attempts INTEGER,input INTEGER,cached INTEGER,output INTEGER,
              reasoning INTEGER,total INTEGER,duration_ms INTEGER);
            CREATE TABLE IF NOT EXISTS pool_switches(id INTEGER PRIMARY KEY, ts REAL, from_account TEXT,
              to_account TEXT, reason TEXT);
            CREATE TABLE IF NOT EXISTS pool_cursor(source TEXT PRIMARY KEY, last_id INTEGER);
            CREATE TABLE IF NOT EXISTS pool_signature(source TEXT PRIMARY KEY, prefix TEXT,tail TEXT);
            CREATE TABLE IF NOT EXISTS pool_daily_legacy(day TEXT,model TEXT,requests INTEGER,reported INTEGER,
              input INTEGER,cached INTEGER,output INTEGER,reasoning INTEGER,total INTEGER,
              period_end REAL,PRIMARY KEY(day,model));
            CREATE INDEX IF NOT EXISTS pool_req_time ON pool_requests(ts);
        """)
        if not src.is_file():
            return
        with sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=60) as store:
            store.execute("begin")
            for table, stamp in [("switches", "At"), ("requests", "Timestamp")]:
                dest = "pool_" + table
                cursor = out.execute(
                    "SELECT last_id FROM pool_cursor WHERE source=?", (table,)
                ).fetchone()
                last_id = cursor[0] if cursor else 0

                def signature(index):
                    v = store.execute(
                        f"SELECT payload FROM {table} WHERE id=?", (index,)
                    ).fetchone()
                    return hashlib.sha256(v[0]).hexdigest() if v else ""

                prefix = signature(1)
                previous = out.execute(
                    "SELECT prefix,tail FROM pool_signature WHERE source=?", (table,)
                ).fetchone()
                if previous and previous != (prefix, signature(last_id)):
                    out.execute(f"DELETE FROM {dest}")
                    last_id = 0
                # Re-running an earlier snapshot rewinds its cursor for a subsequent advance.
                rewind = out.execute(
                    f"SELECT MIN(id) FROM {dest} WHERE ts>?", (cutoff_epoch,)
                ).fetchone()[0]
                if rewind is not None:
                    last_id = min(last_id, rewind - 1)
                    out.execute(f"DELETE FROM {dest} WHERE ts>?", (cutoff_epoch,))
                next_id = last_id
                beyond_cutoff = False
                for row_id, encrypted in store.execute(
                    f"SELECT id,payload FROM {table} WHERE id>? ORDER BY id", (last_id,)
                ):
                    record = decode_usage(encrypted)
                    ts = dt.datetime.fromisoformat(record[stamp]).timestamp()
                    if ts > cutoff_epoch:
                        beyond_cutoff = True
                        continue
                    if not beyond_cutoff:
                        next_id = row_id
                    if table == "switches":
                        out.execute(
                            "INSERT OR REPLACE INTO pool_switches VALUES(?,?,?,?,?)",
                            (
                                row_id,
                                ts,
                                pseudonym(record.get("From")),
                                pseudonym(record["To"]),
                                label(record.get("Reason")),
                            ),
                        )
                    else:
                        usage = record.get("TokenUsage") or {}
                        out.execute(
                            "INSERT OR REPLACE INTO pool_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                row_id,
                                ts,
                                pseudonym(record["Account"]),
                                label(record.get("Model")),
                                record.get("Status"),
                                label(record.get("Outcome")),
                                record.get("Attempts"),
                                usage.get("InputTokens"),
                                usage.get("CachedInputTokens"),
                                usage.get("OutputTokens"),
                                usage.get("ReasoningOutputTokens"),
                                usage.get("TotalTokens"),
                                record.get("DurationMs"),
                            ),
                        )
                out.execute(
                    "INSERT OR REPLACE INTO pool_cursor VALUES(?,?)", (table, next_id)
                )
                out.execute(
                    "INSERT OR REPLACE INTO pool_signature VALUES(?,?,?)",
                    (table, prefix, signature(next_id)),
                )
            # Prior to request-level history the daemon persisted only local-day/model counts.
            # Subtract overlapping requests on the migration day. Keep these coarse counters
            # separate so no invented timestamps or accounts enter the canonical request log.
            metadata = store.execute(
                "SELECT payload FROM metadata WHERE id=1"
            ).fetchone()
            if not metadata:
                return
            meta = decode_usage(metadata[0])
            start = dt.datetime.fromisoformat(meta["RequestsStartedAt"])
            last_write = (
                dt.datetime.fromisoformat(meta["UpdatedAt"]).timestamp()
                if meta.get("UpdatedAt")
                else 0
            )
            migration_day = start.astimezone().date().isoformat()
            cutoff_day = dt.datetime.fromtimestamp(cutoff_epoch).date().isoformat()
            fields = [
                "Requests",
                "ReportedRequests",
                "InputTokens",
                "CachedInputTokens",
                "OutputTokens",
                "ReasoningOutputTokens",
                "TotalTokens",
            ]
            totals = {}
            for (payload,) in store.execute("SELECT payload FROM buckets"):
                row = decode_usage(payload)
                day = row.get("Day")
                if (
                    not day
                    or day > migration_day
                    or day > cutoff_day
                    or (day == cutoff_day and last_write > cutoff_epoch)
                ):
                    continue
                key = (day, label(row.get("Model")))
                v = totals.setdefault(key, [0] * len(fields))
                for i, k in enumerate(fields):
                    v[i] += int(row["Totals"].get(k, 0))
            for day, model, *counts in out.execute(
                """SELECT date(ts,'unixepoch','localtime'),model,count(*),count(total),
                      sum(input),sum(cached),sum(output),sum(reasoning),sum(total) FROM pool_requests
                      WHERE date(ts,'unixepoch','localtime')<=? GROUP BY 1,2""",
                (migration_day,),
            ):
                if (day, model) in totals:
                    for i, n in enumerate(counts):
                        totals[day, model][i] -= n or 0
            out.execute("DELETE FROM pool_daily_legacy")
            for (day, model), counts in totals.items():
                if min(counts) >= 0 and any(counts):
                    out.execute(
                        "INSERT INTO pool_daily_legacy VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (day, model, *counts, start.timestamp()),
                    )


def model_family(name):
    """Compare model identifiers across provider prefixes and dated snapshots."""
    bare = (name or "").lower().rsplit("/", 1)[-1]
    bare = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", bare)
    return (
        bare
        if re.fullmatch(r"gpt-[0-9]+(?:\.[0-9]+)?-(?:luna|sol|astra|terra)", bare)
        else None
    )


def reconcile_legacy(conn, pool_path, cutoff_epoch):
    """Restore a local-day row only when the request ledger contains no eligible model.

    Midnight is a date sort key. These are coarse numeric measurements without an
    observed event time, account, tier, quota window or individual input length.
    """
    conn.execute("DELETE FROM events WHERE source=?", ("pool-legacy-day",))
    conn.execute("DROP TABLE IF EXISTS bucket_reconciliation")
    conn.execute("""CREATE TABLE bucket_reconciliation(day TEXT,model TEXT,requests INTEGER,
        reported INTEGER,input INTEGER,cached INTEGER,output INTEGER,reasoning INTEGER,total INTEGER,
        ledger_requests INTEGER,ledger_tokens INTEGER,status TEXT,excess_tokens INTEGER,event_id INTEGER,
        PRIMARY KEY(day,model))""")
    path = Path(pool_path)
    if not path.is_file():
        return 0
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as pool:
        if not pool.execute(
            "select 1 from sqlite_master where name='pool_daily_legacy'"
        ).fetchone():
            return 0
        buckets = pool.execute(
            "SELECT * FROM pool_daily_legacy ORDER BY day,model"
        ).fetchall()
    restored = 0
    for (
        day,
        model,
        requests,
        reported,
        inp,
        cached,
        out,
        reasoning,
        total,
        coverage_end,
    ) in buckets:
        date = dt.date.fromisoformat(day)
        begin = dt.datetime.combine(date, dt.time()).timestamp()
        end = min(
            dt.datetime.combine(date + dt.timedelta(days=1), dt.time()).timestamp(),
            coverage_end,
        )
        if end > cutoff_epoch or end <= begin:
            continue
        family = model_family(model)
        aggregates = conn.execute(
            """SELECT model,count(*),sum(input),sum(cached),sum(output),sum(reasoning),sum(total)
            FROM events WHERE ts>=? AND ts<? AND source<>'pool-legacy-day' GROUP BY model""",
            (begin, end),
        ).fetchall()
        eligible = [
            v
            for v in aggregates
            if family and model_family(v[0]) == family or v[0] == model
        ]
        counts = [sum((v[i] or 0) for v in eligible) for i in range(1, 7)]
        boundary = conn.execute(
            """SELECT DISTINCT model FROM events WHERE
            ((ts>=? AND ts<?) OR (ts>=? AND ts<?)) AND source<>'pool-legacy-day'""",
            (begin - 900, begin, end, end + 900),
        ).fetchall()
        ambiguous = (
            not family
            or any(model_family(v[0]) is None for v in aggregates)
            or any(model_family(v[0]) in (None, family) for v in boundary)
        )
        status = "partial-overlap"
        event_id = None
        if counts == [reported, inp, cached, out, reasoning, total]:
            status = "identical-aggregate"
        elif (
            not counts[0]
            and not ambiguous
            and total > 0
            and reported > 0
            and inp + out == total
            and 0 <= cached <= inp
            and 0 <= reasoning <= out
        ):
            status = "restored-day"
            result = conn.execute(
                """INSERT INTO events(ts,session,account,model,plan,input,cached,output,
                    reasoning,total,request_input,source,account_basis) VALUES(?,NULL,NULL,?,NULL,?,?,?,?,?,NULL,?,NULL)""",
                (begin, model, inp, cached, out, reasoning, total, "pool-legacy-day"),
            )
            event_id = result.lastrowid
            restored += total
        conn.execute(
            "INSERT INTO bucket_reconciliation VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                day,
                model,
                requests,
                reported,
                inp,
                cached,
                out,
                reasoning,
                total,
                counts[0],
                counts[-1],
                status,
                max(0, total - counts[-1]),
                event_id,
            ),
        )
    return restored


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", required=True)
    parser.add_argument("--output", default=".private/pool.sqlite3")
    args = parser.parse_args()
    import_pool(args.output, dt.datetime.fromisoformat(args.cutoff).timestamp())
