"""Private local audit of Codex metering. Only numeric counters and allowlisted metadata leave the reader."""

from __future__ import annotations

import argparse
import bisect
import collections
import contextlib
import ctypes
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import zlib

import zstandard
from settings import get_baseline_cutoff, get_cc_switch_dir, get_codex_home, get_extra_rollout_roots


BASE = Path(__file__).resolve().parent
PRIVATE = BASE / ".private"
DEFAULT_CUTOFF = get_baseline_cutoff()
VERSION = 5
UUID = re.compile(
    r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl(?:\.zst)?$", re.I
)
HEADER = re.compile(
    rb'^\s*\{\s*"timestamp"\s*:\s*"([^"]+)".*?"type"\s*:\s*"([^"]+)"\s*,\s*"payload"\s*:\s*\{(?:\s*"type"\s*:\s*"([^"]+)")?'
)
LABEL = re.compile(r"^[a-zA-Z0-9_./:+-]{1,100}$")
FIELDS = (
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
    "total_tokens",
)


def utc(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def anon(value):
    return hashlib.sha256(str(value).encode()).hexdigest()[:20] if value else None


def label(value, default=None):
    return value if isinstance(value, str) and LABEL.fullmatch(value) else default


def usage(value):
    if not isinstance(value, dict) or "total_tokens" not in value:
        return None
    values = tuple(value.get(k, 0) for k in FIELDS)
    if any(not isinstance(x, int) or x < 0 for x in values):
        return None
    return values


def opened(p):
    return sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def get_files():
    home = Path.home()
    codex_home = get_codex_home()
    roots = [
        (codex_home / "sessions", "rollout"),
        (codex_home / "archived_sessions", "archive"),
        (home / ".codex/sessions", "rollout"),
        (home / ".codex/archived_sessions", "archive"),
        (home / ".codex-probe", "probe"),
        (home / ".codex-chatgpt-web/runtime/sessions", "web-launcher"),
    ]
    roots += [(p_extra, "backup") for p_extra in get_extra_rollout_roots()]
    files = {}
    for root, kind in roots:
        if root.is_dir():
            for file in root.rglob("rollout-*.jsonl*"):
                if UUID.search(file.name) and file.is_file():
                    files.setdefault(file.resolve(), kind)
    return files


def checkpoint(line):
    # The surrounding compacted history may contain messages. Decode only the metering object.
    match = line.rfind(b'"latest_token_usage_record":')
    if match < 0:
        return None
    start = match + len(b'"latest_token_usage_record":')
    try:
        return json.JSONDecoder().raw_decode(
            line[start : start + 16_384].decode("utf-8", "replace")
        )[0]
    except ValueError:
        return None


if os.name == "nt":
    import msvcrt
    from ctypes import wintypes

    class _FileBasicInfo(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_longlong)
            for name in ("created", "accessed", "written", "changed")
        ] + [("attributes", wintypes.DWORD)]

    _file_info = ctypes.WinDLL(
        "kernel32", use_last_error=True
    ).GetFileInformationByHandleEx
    _file_info.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    _file_info.restype = wintypes.BOOL


def file_stamp(path):
    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        change = stat.st_ctime_ns
        if os.name == "nt":
            value = _FileBasicInfo()
            if (
                _file_info(
                    msvcrt.get_osfhandle(stream.fileno()),
                    0,
                    ctypes.byref(value),
                    ctypes.sizeof(value),
                )
                and value.changed
            ):
                change = value.changed
            else:
                # Some remote filesystems do not expose NTFS ChangeTime. Their preserved
                # LastWriteTime alone cannot invalidate a same-length file replacement.
                change = hashlib.file_digest(stream, "sha256").hexdigest()
        return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, change)


class _PrefixReader(io.RawIOBase):
    def __init__(self, source, limit):
        self.source = source
        self.remaining = limit
        self.digest = hashlib.sha256()
        self.consumed = 0

    def readable(self):
        return True

    def readinto(self, target):
        target = memoryview(target)[: self.remaining]
        size = self.source.readinto(target) if target else 0
        self.digest.update(target[:size])
        self.remaining -= size
        self.consumed += size
        return size


def prefix_agrees(path, length, digest):
    with path.open("rb") as stream:
        checked = hashlib.sha256()
        while length:
            block = stream.read(min(1 << 20, length))
            if not block:
                return False
            checked.update(block)
            length -= len(block)
    return checked.digest() == digest


def read_rollout(p, cutoff, *, byte_limit=None, proof=None):
    sid = anon(UUID.search(p.name).group(1))
    model = "unknown"
    context_times = []
    context_models = []
    account = None
    birth = None
    known_scope = False
    cutoff_hit = False
    parents = []
    issues = collections.Counter()
    rows, limits, signals = [], [], []
    with contextlib.ExitStack() as stack:
        source = stack.enter_context(p.open("rb"))
        prefix = _PrefixReader(
            source,
            os.fstat(source.fileno()).st_size if byte_limit is None else byte_limit,
        )
        raw = stack.enter_context(io.BufferedReader(prefix, 1 << 20))
        f = raw
        if p.suffix == ".zst":
            f = stack.enter_context(
                io.BufferedReader(
                    zstandard.ZstdDecompressor().stream_reader(raw), 1 << 20
                )
            )
        for line in f:
            m = HEADER.match(line[:600])
            if not m:
                if line.strip():
                    issues["unrecognized_headers"] += 1
                continue
            time, kind, subtype = m.groups()
            if kind not in (
                b"session_meta",
                b"turn_context",
                b"token_usage_record",
                b"compacted",
            ) and not (
                kind == b"event_msg"
                and subtype in (b"token_count", b"error", b"stream_error")
            ):
                continue
            try:
                ts = utc(time.decode())
                if ts > cutoff:
                    cutoff_hit = True
                    if kind == b"session_meta" and birth is None:
                        break
                    continue
                if kind == b"compacted":
                    v = checkpoint(line)
                    if not isinstance(v, dict):
                        continue
                else:
                    v = json.loads(line)["payload"]
            except (ValueError, UnicodeError, KeyError):
                issues["malformed_metering_records"] += 1
                continue
            if kind == b"session_meta":
                if birth is None:
                    declared = anon(v.get("id") or v.get("session_id"))
                    if declared and declared != sid:
                        issues["renamed_thread_files"] += 1
                        sid = declared
                    birth = utc(v["timestamp"]) if v.get("timestamp") else ts
                    parents = [
                        anon(value)
                        for value in (
                            v.get("forked_from_id"),
                            v.get("parent_thread_id"),
                            (v.get("history_base") or {}).get("thread_id"),
                        )
                        if value
                    ]
                    account = anon(v.get("creator_account_id"))
                    known_scope = v.get("account_scoped") is True
                continue
            if kind == b"turn_context":
                if not birth or ts >= birth:
                    model = label(v.get("model"), "unknown")
                    position = bisect.bisect_right(context_times, ts)
                    context_times.insert(position, ts)
                    context_models.insert(position, model)
                continue
            if context_times and context_times[-1] > ts:
                index = bisect.bisect_right(context_times, ts) - 1
                model = context_models[index] if index >= 0 else "unknown"
            elif context_models:
                model = context_models[-1]
            if kind in (b"token_usage_record", b"compacted"):
                val = usage(v.get("usage"))
                c = usage(v.get("thread_token_usage"))
                owner = anon(v.get("thread_id")) or sid
                if val and val[-1] and v.get("response_id"):
                    rows.append(
                        [
                            ts,
                            owner,
                            "r" if kind == b"token_usage_record" else "k",
                            anon(v["response_id"]),
                            val,
                            c,
                            model if owner == sid else "unknown",
                            None,
                        ]
                    )
                continue
            if birth and ts < birth:
                issues["inherited_notifications"] += 1
                continue
            if subtype != b"token_count":
                err = (
                    str(v.get("codex_error_info", "")).lower()
                    + " "
                    + str(v.get("message", "")).lower()
                )
                if any(
                    s in err
                    for s in (
                        "network error",
                        "disconnected",
                        "connection reset",
                        "connection refused",
                        "stream disconnect",
                        "error sending request",
                        "dns error",
                        "unexpected eof",
                        "connection timed out",
                    )
                ):
                    signals.append([ts, sid, "network-error"])
                elif "usage limit" in err or "usagelimit" in err or "rate limit" in err:
                    signals.append([ts, sid, "limit-error"])
                continue
            rate = v.get("rate_limits") or {}
            plan = label(rate.get("plan_type"))
            for bucket in ("primary", "secondary"):
                b = rate.get(bucket)
                if isinstance(b, dict) and isinstance(
                    b.get("used_percent"), (int, float)
                ):
                    limits.append(
                        [
                            ts,
                            sid,
                            label(rate.get("limit_id"), "codex"),
                            plan,
                            bucket,
                            b.get("window_minutes"),
                            b.get("resets_at"),
                            b["used_percent"],
                        ]
                    )
            info = v.get("info") or {}
            c = usage(info.get("total_token_usage"))
            last = usage(info.get("last_token_usage"))
            if c or last:
                rows.append([ts, sid, "s", None, last, c, model, plan])
        if proof is not None:
            proof.append((prefix.consumed, prefix.digest.digest()))
    return dict(
        sid=sid,
        birth=birth,
        creator=account,
        scoped=known_scope,
        parents=parents,
        rows=rows,
        limits=limits,
        signals=signals,
        hit=cutoff_hit,
        issues=issues,
        as_of=cutoff,
    )


def stable_rollout(path, cutoff, stamp):
    for attempt in range(3):
        proof = []
        try:
            value = read_rollout(path, cutoff, byte_limit=stamp[2], proof=proof)
        except zstandard.ZstdError:
            after = file_stamp(path)
            if after == stamp:
                raise
            stamp = after
            continue
        after = file_stamp(path)
        appended = (
            stamp[:2] == after[:2]
            and after[2] > stamp[2]
            and prefix_agrees(path, *proof[0])
        )
        if appended and attempt == 0:
            # Let a single append settle, including a JSON line completed mid-scan.
            stamp = after
            continue
        if after == stamp or appended:
            # This metering snapshot includes exactly the prefix present when scanning began.
            # Key it by its original signature; the appended tail is eligible on the next run.
            value["proof_size"], digest = proof[0]
            value["proof_hash"] = digest.hex()
            if appended:
                value["issues"]["concurrent_append_prefix"] += 1
            return stamp, value
        stamp = after
    raise OSError("rollout changed repeatedly while being scanned")


def at_cutoff(value, cutoff):
    if value["birth"] is None or value["birth"] > cutoff:
        return None
    result = dict(value)
    filtered = False
    for key in ("rows", "limits", "signals"):
        result[key] = [row for row in value[key] if row[0] <= cutoff]
        filtered |= len(result[key]) != len(value[key])
    if filtered or value.get("as_of", cutoff) > cutoff:
        # Old un-timestamped parser diagnostics cannot be projected into an earlier period.
        result["issues"] = {
            k: v for k, v in value["issues"].items() if k == "renamed_thread_files"
        }
    return result


def preserve_older_projection(db, key, path, stamp, value, cutoff):
    # A historical rewind after an append must not evict already verified later rows
    # from the recovery cache. Reuse those rows only after proving the old source
    # prefix still exists. A true truncation/rewrite supersedes the previous revision.
    previous = db.execute(
        "select payload from file_cache where path_hash=? and version=?", (key, VERSION)
    ).fetchone()
    if not previous:
        return value
    old = json.loads(zlib.decompress(previous[0]))
    if (
        old.get("as_of", 0) <= cutoff
        or old.get("proof_size", 0) > stamp[2]
        or not old.get("proof_hash")
    ):
        return value
    if not prefix_agrees(path, old["proof_size"], bytes.fromhex(old["proof_hash"])):
        return value
    merged = dict(old if value["birth"] is None else value)
    for field in ("rows", "limits", "signals"):
        merged[field] = value[field] + [x for x in old[field] if x[0] > cutoff]
    merged.update(
        as_of=old["as_of"],
        hit=True,
        proof_size=value["proof_size"],
        proof_hash=value["proof_hash"],
    )
    # The shorter scan might have stopped at a future header. Keep proof of the
    # entire older prefix whose records were retained.
    if old["proof_size"] > merged["proof_size"]:
        merged.update(proof_size=old["proof_size"], proof_hash=old["proof_hash"])
    return merged


def cache_read(db, files, cutoff, stats):
    db.execute(
        "create table if not exists file_cache(path_hash text primary key,version integer,size integer,mtime integer,capped real,payload blob)"
    )
    columns = {x[1] for x in db.execute("pragma table_info(file_cache)")}
    for key, typ in (("stamp", "text"), ("kind", "text"), ("compressed", "integer")):
        if key not in columns:
            db.execute(f"alter table file_cache add column {key} {typ}")
    available = set()
    for i, (p, kind) in enumerate(files.items()):
        key = anon(str(p))
        try:
            signature = file_stamp(p)
            row = db.execute(
                "select payload from file_cache where path_hash=? and version=? and stamp=? and (capped is null or capped>=?)",
                (key, VERSION, json.dumps(signature), cutoff),
            ).fetchone()
            if row:
                v = json.loads(zlib.decompress(row[0]))
                stats["cached_files"] += 1
            else:
                signature, v = stable_rollout(p, cutoff, signature)
                saved = preserve_older_projection(db, key, p, signature, v, cutoff)
                packed = zlib.compress(
                    json.dumps(saved, separators=(",", ":")).encode(), 1
                )
                db.execute(
                    """insert or replace into file_cache(path_hash,version,size,mtime,capped,payload,stamp,kind,compressed)
                              values(?,?,?,?,?,?,?,?,?)""",
                    (
                        key,
                        VERSION,
                        signature[2],
                        signature[3],
                        cutoff if saved["hit"] else None,
                        packed,
                        json.dumps(signature),
                        kind,
                        int(p.suffix == ".zst"),
                    ),
                )
                db.commit()
                stats["processed_files"] += 1
        except (OSError, zstandard.ZstdError) as exc:
            stats["unreadable_files"] += 1
            print("unreadable rollout", key, type(exc).__name__, flush=True)
            continue
        available.add(key)
        v = at_cutoff(v, cutoff)
        if v is not None:
            stats["files_" + kind + ("_zst" if p.suffix == ".zst" else "_plain")] += 1
            stats.update(v["issues"])
            yield kind, v
        if (i + 1) % 100 == 0:
            print(f"rollouts {i + 1}/{len(files)}", flush=True)
    # Deleted, rotated, or temporarily unreadable logs may be the only surviving
    # evidence for a historic charge. The cache contains metering projections only.
    missing = [
        k
        for (k,) in db.execute(
            "select path_hash from file_cache where version in (4,?)", (VERSION,)
        )
        if k not in available
    ]
    for key in missing:
        payload, kind, capped = db.execute(
            "select payload,kind,capped from file_cache where path_hash=?", (key,)
        ).fetchone()
        v = at_cutoff(json.loads(zlib.decompress(payload)), cutoff)
        if v is not None:
            stats["retained_rollouts"] += 1
            if capped is not None and cutoff > capped:
                stats["retained_rollouts_partial"] += 1
            v["retained"] = True
            yield kind or "retained", v


SCHEMA = """
create table events(id integer primary key,ts real,session text,account text,model text,plan text,input integer,cached integer,output integer,reasoning integer,total integer,request_input integer,source text,account_basis text);
create table limits(id integer primary key,ts real,session text,account text,limit_id text,plan text,bucket text,window_minutes integer,reset_at integer,used real,account_basis text);
create table signals(ts real,session text,account text,kind text,source text);
create table audit(key text primary key,value text);
create table state_checks(session text primary key,updated_at real,state_total integer,event_total integer,covered_to_cutoff integer);
create table inherited_usage(ts real,session text,input integer,cached integer,output integer);
"""


def build_rollouts(conn, files, cutoff, stats):
    by_session = collections.defaultdict(list)
    limits = set()
    signals = set()
    meta = {}
    parents = {}
    copied_records = set()
    for kind, v in files:
        sid = v["sid"]
        if v.get("parents"):
            parents[sid] = v["parents"]
        if v["creator"] or sid not in meta:
            meta[sid] = (v["creator"], v["scoped"])
        for row in v["rows"]:
            if row[0] <= cutoff:
                if row[2] in ("r", "k") and row[1] != sid and row[4] and row[5]:
                    copied_records.add((sid, tuple(row[5]), tuple(row[4])))
                by_session[row[1]].append(
                    (
                        row[0],
                        row[2],
                        row[3],
                        tuple(row[4]) if row[4] else None,
                        tuple(row[5]) if row[5] else None,
                        row[6],
                        row[7],
                        kind,
                        row[1] == sid,
                        not v.get("retained", False),
                    )
                )
        limits.update(tuple(x) for x in v["limits"] if x[0] <= cutoff)
        signals.update(tuple(x) for x in v["signals"] if x[0] <= cutoff)

    # Creator identity without account-scoped enforcement does not prove request billing identity.
    def identity(sid):
        acct, scoped = meta.get(sid, (None, False))
        return (acct, "account-scoped-thread") if acct and scoped else (None, None)

    for t, s, l, p, b, w, r, u in sorted(
        limits,
        key=lambda x: (x[0], x[1], x[2], x[3] or "", x[4], x[5] or 0, x[6] or 0, x[7]),
    ):
        a, basis = identity(s)
        conn.execute(
            "insert into limits values(null,?,?,?,?,?,?,?,?,?,?)",
            (t, s, a, l, p, b, w, r, u, basis),
        )
    for t, s, k in sorted(signals):
        conn.execute(
            "insert into signals values(?,?,?,?,?)",
            (t, s, identity(s)[0], k, "rollout"),
        )
    seen_responses = {}

    def ancestor_snapshot(sid, t, val):
        pending = list(parents.get(sid, []))
        visited = {sid}
        while pending:
            parent = pending.pop()
            if parent in visited:
                continue
            visited.add(parent)
            if any(x[0] <= t and x[3] == val for x in by_session.get(parent, ())):
                return True
            pending.extend(parents.get(parent, []))
        return False

    for sid, rows in by_session.items():
        a, basis = identity(sid)
        observed = {}
        snapshots = {}
        no_cumulative = []
        live_snapshot_times = {x[0] for x in rows if x[1] == "s" and x[9]}
        for t, typ, rid, val, c, m, p, k, native, live in rows:
            if typ in ("r", "k"):
                old = observed.get(rid)
                rank = (typ == "r", live, native, m != "unknown", -t)
                if old is None or rank > old[0]:
                    observed[rid] = (rank, t, typ, val, c, m, k)
            elif c:
                if not live and t in live_snapshot_times:
                    continue
                old = snapshots.get((c, val))
                if old is None or (native, -t) > (old[0], -old[1]):
                    snapshots[(c, val)] = (native, t, m, p, k)
                elif not old[3] and p:
                    snapshots[(c, val)] = (*old[:3], p, old[4])
            elif val:
                no_cumulative.append((t, val, m, p, k))
        # Older retained copies may carry a revised response's previous cumulative.
        # Their associated notifications still describe that same response ID.
        observed_c = {
            (x[4], x[3]) for x in rows if x[1] in ("r", "k") and x[4] is not None
        }
        observed_by_val = collections.defaultdict(list)
        for rid, (_, t, typ, val, c, m, k) in observed.items():
            observed_by_val[val].append((t, rid))
        linked = {}
        for key, (_, t, m, p, k) in snapshots.items():
            c, val = key
            candidates = observed_by_val.get(val, ())
            if candidates:
                rt, rid = min(candidates, key=lambda x: abs(x[0] - t))
                if abs(rt - t) < 3600:
                    observed_c.add(key)
                    if p and rid not in linked:
                        linked[rid] = p
        rows_out = []
        for rid, (_, t, typ, val, c, m, k) in observed.items():
            if rid in seen_responses:
                stats["global_response_duplicates"] += 1
                continue
            seen_responses[rid] = sid
            snap = snapshots.get((c, val))
            if c:
                observed_c.add((c, val))
            if m == "unknown" and snap:
                m = snap[2]
            src = (
                "compaction-checkpoint"
                if typ == "k"
                else ("archive-response" if k == "archive" else "rollout-response")
            )
            rows_out.append(
                (
                    t,
                    sid,
                    a,
                    m,
                    (snap[3] if snap else None) or linked.get(rid),
                    *val,
                    val[0],
                    src,
                    basis,
                )
            )
        # A token_count notification can be repeated on every quota update. Within a session,
        # its unchanged cumulative vector + last vector identifies the same charge.
        for (c, val), (_, t, m, p, k) in sorted(
            snapshots.items(), key=lambda x: x[1][1]
        ):
            if (c, val) in observed_c:
                continue
            if val and val[-1] and val[0] + val[2] == val[-1] and val[1] <= val[0]:
                if (sid, c, val) in copied_records or ancestor_snapshot(sid, t, val):
                    conn.execute(
                        "insert into inherited_usage values(?,?,?,?,?)",
                        (t, sid, val[0], val[1], val[2]),
                    )
                    stats["inherited_usage_notifications"] += 1
                else:
                    rows_out.append(
                        (t, sid, a, m, p, *val, val[0], "rollout-last", basis)
                    )
            elif val and val[0] == val[2] == 0 and val[-1]:
                stats["compaction_context_estimates_excluded"] += 1
            else:
                stats["snapshots_without_last"] += 1
        for t, val, m, p, k in set(no_cumulative):
            stats["unidentified_last_without_cumulative"] += 1
        conn.executemany(
            "insert into events values(null,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows_out
        )
        stats["repeated_response_copies"] += sum(
            x[1] in ("r", "k") for x in rows
        ) - len(observed)
        stats["snapshot_response_matches"] += len(observed_c.intersection(snapshots))
        stats["repeated_snapshot_copies"] += sum(
            x[1] == "s" and x[4] is not None for x in rows
        ) - len(snapshots)
    return meta


class Matcher:
    def __init__(self, conn):
        self.conn = conn
        self.by_usage = collections.defaultdict(list)
        for row in conn.execute("select input,cached,output,ts,session,id from events"):
            self.by_usage[tuple(row[:3])].append(tuple(row[3:]))

    def find(self, ts, key, sessions=(), tolerance=180):
        candidates = self.by_usage.get(key, ())
        if not candidates:
            return None
        same = [x for x in candidates if x[1] in sessions and abs(x[0] - ts) < 3600]
        if same:
            return min(same, key=lambda x: abs(x[0] - ts))
        close = [x for x in candidates if abs(x[0] - ts) <= tolerance]
        if close:
            return min(close, key=lambda x: abs(x[0] - ts))
        return None

    def add(self, ts, sid, account, model, i, c, o, r, total, src, basis):
        eid = self.conn.execute(
            "insert into events values(null,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, sid, account, model, None, i, c, o, r, total, i, src, basis),
        ).lastrowid
        self.by_usage[(i, c, o)].append((ts, sid, eid))


def include_cc(conn, matcher, cutoff, stats):
    parent = get_cc_switch_dir()
    source_files = [
        parent / "cc-switch.db",
        *sorted((parent / "backups").glob("db_backup_*.db"), reverse=True),
    ]
    seen = set()
    inherited = {
        (s, i, c, o)
        for s, i, c, o in conn.execute(
            "select session,input,cached,output from inherited_usage"
        )
    }
    conn.execute(
        "create table cc_daily_checks(day text,model text,requests integer,input integer,cached integer,output integer,semantics integer)"
    )
    for n, path in enumerate(source_files):
        if not path.is_file():
            continue
        with contextlib.closing(opened(path)) as source:
            columns = {
                r[1] for r in source.execute("pragma table_info(proxy_request_logs)")
            }
            if not {"data_source", "cache_read_tokens", "session_id"} <= columns:
                continue
            sem = (
                "input_token_semantics"
                if "input_token_semantics" in columns
                else "null"
            )
            query = f"""select request_id,session_id,created_at,model,input_tokens,cache_read_tokens,output_tokens,{sem}
                      from proxy_request_logs where app_type='codex' and data_source='codex_session'
                      and created_at<=? order by created_at"""
            for rid, sid, t, m, i, c, o, semantics in source.execute(query, (cutoff,)):
                if rid in seen:
                    continue
                seen.add(rid)
                if (
                    not isinstance(rid, str)
                    or not isinstance(t, int)
                    or None in (i, c, o)
                    or min(i, c, o) < 0
                    or not i + o
                ):
                    stats["cc_invalid_rows"] += 1
                    continue
                if semantics == 2:
                    i += c
                elif semantics != 1 or c > i:
                    stats["cc_unresolved_semantics"] += 1
                    continue
                parts = rid.split(":")
                physical = (
                    anon(parts[2])
                    if len(parts) == 4 and parts[1] == "thread-v1"
                    else None
                )
                s = anon(sid)
                if (physical, i, c, o) in inherited or (s, i, c, o) in inherited:
                    stats["cc_inherited_notifications"] += 1
                    continue
                match = matcher.find(t, (i, c, o), tuple(x for x in (physical, s) if x))
                if match:
                    stats["cc_already_present"] += 1
                    continue
                if t + 1 > cutoff:
                    # The collector truncated its timestamp to seconds. At the cutoff second,
                    # only a link to a more precise pre-cutoff observation can establish inclusion.
                    stats["cc_cutoff_second_unresolved"] += 1
                    continue
                # Session collectors sometimes tag the physical fork as the request owner.
                # Forks preserve the same usage triple and copy its timestamp. The matcher
                # accepts the filename UUID, the source's session UUID, or cross-thread time.
                matcher.add(
                    t,
                    physical or s,
                    None,
                    label(m, "unknown"),
                    i,
                    c,
                    o,
                    None,
                    i + o,
                    "cc-current" if n == 0 else "cc-backup",
                    None,
                )
                stats["cc_current_recovered" if n == 0 else "cc_backup_recovered"] += 1
            if n == 0:
                for d, m, req, i, c, o, semantics in source.execute(
                    """select date,model,sum(request_count),sum(input_tokens),
                        sum(cache_read_tokens),sum(output_tokens),input_token_semantics from usage_daily_rollups
                        where app_type='codex' and date<? group by 1,2,7""",
                    (dt.datetime.fromtimestamp(cutoff).date().isoformat(),),
                ):
                    conn.execute(
                        "insert into cc_daily_checks values(?,?,?,?,?,?,?)",
                        (
                            d,
                            label(m, "unknown"),
                            req,
                            i + c if semantics == 2 else i,
                            c,
                            o,
                            semantics,
                        ),
                    )
            stats["cc_databases"] += 1
    stats["cc_distinct_request_ids"] = len(seen)


def include_pool(conn, matcher, cutoff, stats, private):
    pool = private / "pool.sqlite3"
    if not pool.exists():
        return
    with contextlib.closing(opened(pool)) as src:
        used = set()
        for rid, t, a, m, i, c, o, r, total, duration in src.execute(
            """select id,ts,account,model,input,cached,output,reasoning,total,duration_ms
            from pool_requests where ts<=? and total>0 order by ts,id""",
            (cutoff,),
        ):
            if i is None or o is None or i + o != total or c is None or c > i:
                stats["pool_unresolved_detail"] += 1
                continue
            # A gateway completion and a client usage notification share the same token counts.
            # Allow clock/notification delay. Retain individual upstream billable responses.
            candidates = matcher.by_usage.get((i, c, o), ())
            close = [
                x
                for x in candidates
                if x[2] not in used
                and t - max(180, (duration or 0) / 1000 + 15) <= x[0] <= t + 180
            ]
            if close:
                _, _, eid = min(close, key=lambda x: abs(x[0] - t))
                used.add(eid)
                conn.execute(
                    "update events set account=?,account_basis=?,reasoning=coalesce(reasoning,?) where id=?",
                    (a, "proxy-request", r, eid),
                )
                stats["pool_already_present"] += 1
            else:
                matcher.add(
                    t,
                    None,
                    a,
                    label(m, "unknown"),
                    i,
                    c,
                    o,
                    r,
                    total,
                    "pool-request",
                    "proxy-request",
                )
                newest = matcher.by_usage[(i, c, o)][-1][2]
                used.add(newest)
                stats["pool_recovered"] += 1


def desktop_evidence(cache, fresh, cutoff):
    cache.execute("""create table if not exists desktop_history(ts real,model text,input integer,cached integer,
        output integer,reasoning integer,total integer,primary key(ts,model,input,cached,output,reasoning,total))""")
    cache.executemany(
        "insert or ignore into desktop_history values(?,?,?,?,?,?,?)",
        (x for x in fresh if x[0] <= cutoff),
    )
    cache.commit()
    return cache.execute(
        "select * from desktop_history where ts<=? order by ts", (cutoff,)
    )


def state_checks(conn, cutoff, stats):
    conn.execute(
        "create table thread_owners(session text primary key,creator_account text,created_at real)"
    )
    db = get_codex_home() / "state_5.sqlite"
    if not db.is_file():
        return
    event_totals = dict(
        conn.execute(
            "select session,sum(total) from events where session is not null group by 1"
        )
    )
    with contextlib.closing(opened(db)) as src:
        for sid, acct, created, updated, total, path in src.execute(
            """select id,creator_account_id,
             coalesce(created_at_ms/1000.,created_at),coalesce(updated_at_ms/1000.,updated_at),tokens_used,rollout_path
             from threads where created_at<=?""",
            (cutoff,),
        ):
            if created > cutoff:
                continue
            sid = anon(sid)
            if path:
                path = Path(path)
                stats[
                    "indexed_rollouts_present"
                    if path.is_file() or Path(str(path) + ".zst").is_file()
                    else "indexed_rollouts_absent"
                ] += 1
            conn.execute(
                "insert into thread_owners values(?,?,?)", (sid, anon(acct), created)
            )
            if updated <= cutoff:
                stats[
                    "state_total_equal"
                    if total == event_totals.get(sid, 0)
                    else (
                        "state_total_below"
                        if (total or 0) < event_totals.get(sid, 0)
                        else "state_total_above"
                    )
                ] += 1
                conn.execute(
                    "insert into state_checks values(?,?,?,?,1)",
                    (sid, updated, total, event_totals.get(sid, 0)),
                )
                if total and not event_totals.get(sid):
                    stats["state_only_threads"] += 1
                    stats["state_only_reported_tokens"] += total
            else:
                conn.execute(
                    "insert into state_checks values(?,null,null,?,0)",
                    (sid, event_totals.get(sid, 0)),
                )


def daily_checks(conn, stats, cutoff):
    # CC-Switch aggregates local calendar days. request.input in its semantics=2 rows
    # excludes cached inputs; include_cc normalized that before storing the checks.
    native = collections.defaultdict(lambda: [0, 0, 0, 0])
    for t, m, i, c, o in conn.execute("""select ts,model,input,cached,output from events
        where source in ('rollout-last','archive-response','rollout-response','compaction-checkpoint')"""):
        key = (
            dt.datetime.fromtimestamp(t).date().isoformat(),
            m.removeprefix("chatgpt-web/"),
        )
        row = native[key]
        row[0] += 1
        row[1] += i
        row[2] += c
        row[3] += o
    conn.execute("""create table daily_reconciliation(day text,model text,result text,
                  native_requests integer,native_input integer,native_cached integer,native_output integer)""")
    end_day = dt.datetime.fromtimestamp(cutoff).date().isoformat()
    for d, m, n, i, c, o, sem in conn.execute("select * from cc_daily_checks"):
        values = native[(d, m.removeprefix("chatgpt-web/"))]
        if d >= end_day:
            result = "partial-day"
        elif values == [n, i, c, o]:
            result = "exact"
        elif all(a >= b for a, b in zip(values, [n, i, c, o])):
            result = "covered-by-component-totals"
        else:
            result = "unresolved-overlap"
        conn.execute(
            "insert into daily_reconciliation values(?,?,?,?,?,?,?)",
            (d, m, result, *values),
        )
        stats["daily_" + result] += 1


def operational_signals(conn, cutoff):
    # Query predefined error categories in-place; SQLite returns only times and thread IDs.
    db = get_codex_home() / "logs_2.sqlite"
    if not db.is_file():
        return
    with contextlib.closing(opened(db)) as src:
        rows = src.execute(
            """select ts,ts_nanos,thread_id from logs where ts<=?
            and level in ('WARN','ERROR') and target='codex_core::responses_retry'
            and (lower(feedback_log_body) like '%disconnected%' or lower(feedback_log_body) like '%connection reset%'
            or lower(feedback_log_body) like '%error sending request%' or lower(feedback_log_body) like '%network error%')""",
            (cutoff,),
        )
        for t, n, s in rows:
            when = t + (n or 0) / 1e9
            if when <= cutoff:
                conn.execute(
                    "insert into signals values(?,?,?,?,?)",
                    (when, anon(s), None, "network-error", "runtime"),
                )


def run(cutoff=DEFAULT_CUTOFF, private=PRIVATE, target=None):
    """Build a replacement DB in one transaction; only publish once metadata and checks pass."""
    import tempfile
    from supplement import desktop_metrics
    from pool import import_pool, reconcile_legacy

    private = Path(private)
    private.mkdir(parents=True, exist_ok=True)
    target = Path(target) if target else private / "usage.sqlite3"
    cutoff = utc(cutoff) if isinstance(cutoff, str) else float(cutoff)
    stats = collections.Counter()
    files = get_files()
    handle, stage = tempfile.mkstemp(dir=private, prefix="build-", suffix=".sqlite3")
    os.close(handle)
    try:
        with (
            contextlib.closing(sqlite3.connect(stage)) as conn,
            contextlib.closing(
                sqlite3.connect(private / "usage-cache.sqlite3", timeout=60)
            ) as cache,
        ):
            conn.executescript(SCHEMA)
            build_rollouts(conn, cache_read(cache, files, cutoff, stats), cutoff, stats)
            matcher = Matcher(conn)
            include_cc(conn, matcher, cutoff, stats)
            import_pool(private / "pool.sqlite3", cutoff)
            include_pool(conn, matcher, cutoff, stats, private)
            for t, m, i, c, o, r, total in desktop_evidence(
                cache, desktop_metrics(cutoff), cutoff
            ):
                if matcher.find(t, (i, c, o)):
                    stats["desktop_already_present"] += 1
                else:
                    matcher.add(
                        t, None, None, m, i, c, o, r, total, "desktop-metric", None
                    )
                    stats["desktop_recovered"] += 1
            stats["pool_legacy_day_tokens"] = reconcile_legacy(
                conn, private / "pool.sqlite3", cutoff
            )
            stats["pool_legacy_day_rows"] = conn.execute(
                "select count(*) from events where source='pool-legacy-day'"
            ).fetchone()[0]
            state_checks(conn, cutoff, stats)
            daily_checks(conn, stats, cutoff)
            operational_signals(conn, cutoff)
            conn.execute("create index events_ts on events(ts)")
            conn.execute("create index events_session on events(session)")
            conn.execute("create index limits_ts on limits(ts)")
            conn.execute("create index limits_session on limits(session)")
            conn.executemany(
                "insert into audit values(?,?)",
                [
                    (k, json.dumps(v))
                    for k, v in {**stats, "cutoff_epoch": cutoff}.items()
                ],
            )
            invalid = conn.execute(
                "select count(*) from events where ts>? or total<=0 or input<cached or input+output!=total",
                (cutoff,),
            ).fetchone()[0]
            if invalid:
                raise ValueError(f"invalid metering vector(s): {invalid}")
            conn.commit()
        os.replace(stage, target)
    finally:
        Path(stage).unlink(missing_ok=True)
    return dict(stats)


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--cutoff", default=DEFAULT_CUTOFF)
    cli.add_argument("--private", type=Path, default=PRIVATE)
    cli.add_argument("--db", type=Path)
    args = cli.parse_args()
    print(json.dumps(run(args.cutoff, args.private, args.db), indent=2))
