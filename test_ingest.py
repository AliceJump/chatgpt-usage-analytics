import collections
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import ingest


class MeteringTests(unittest.TestCase):
    def test_declared_owner_and_cutoff(self):
        original = "11111111-1111-4111-8111-111111111111"
        renamed = "22222222-2222-4222-8222-222222222222"
        stamp = "2026-04-22T01:00:00Z"
        tokens = {
            "input_tokens": 2,
            "cached_input_tokens": 1,
            "output_tokens": 3,
            "total_tokens": 5,
        }
        payloads = [
            (stamp, "session_meta", {"id": original, "timestamp": stamp}),
            (
                stamp,
                "token_usage_record",
                {
                    "response_id": "one",
                    "thread_id": original,
                    "usage": tokens,
                    "thread_token_usage": tokens,
                },
            ),
            (
                "2026-04-22T01:00:01Z",
                "token_usage_record",
                {
                    "response_id": "two",
                    "thread_id": original,
                    "usage": tokens,
                    "thread_token_usage": tokens,
                },
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"rollout-2026-04-22T09-00-00-{renamed}.jsonl"
            path.write_text(
                "".join(
                    json.dumps({"timestamp": t, "type": k, "payload": p}) + "\n"
                    for t, k, p in payloads
                ),
                encoding="utf-8",
            )
            result = ingest.read_rollout(path, ingest.utc(stamp))
        self.assertEqual(result["sid"], ingest.anon(original))
        self.assertEqual(len(result["rows"]), 1)
        self.assertTrue(result["hit"])

    def test_compaction_and_copied_usage_do_not_create_requests(self):
        usage = (100, 64, 5, 2, 105)
        drifted = (1100, 864, 55, 12, 1155)
        parent_rows = [
            [10, "original", "r", "response", usage, usage, "gpt-test", None],
            [11, "original", "s", None, usage, drifted, "gpt-test", "plus"],
        ]
        child_rows = [
            [20, "original", "k", "response", usage, usage, "unknown", None],
            [20.5, "child", "s", None, usage, usage, "gpt-test", None],
            [21, "child", "r", "other-response", usage, drifted, "gpt-test", None],
        ]

        def data(sid, rows):
            return (
                "rollout",
                dict(
                    sid=sid,
                    rows=rows,
                    creator=None,
                    scoped=False,
                    limits=[],
                    signals=[],
                ),
            )

        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(ingest.SCHEMA)
        ingest.build_rollouts(
            conn,
            [data("original", parent_rows), data("child", child_rows)],
            22,
            collections.Counter(),
        )
        self.assertEqual(
            conn.execute("select count(*),sum(total) from events").fetchone(), (2, 210)
        )
        self.assertEqual(
            conn.execute("select plan from events where session='original'").fetchone(),
            ("plus",),
        )

    def test_checkpoint_mirror_and_early_legacy_meter(self):
        usage = (100, 64, 5, 2, 105)

        def data(sid, rows):
            return (
                "archive",
                dict(
                    sid=sid,
                    rows=rows,
                    creator=None,
                    scoped=False,
                    limits=[],
                    signals=[],
                ),
            )

        rows = [
            data("a", [[1, "a", "r", "ok", usage, usage, "gpt-test", None]]),
            data(
                "b",
                [
                    [2, "a", "k", "ok", usage, usage, "unknown", None],
                    [2.1, "b", "s", None, usage, usage, "unknown", None],
                ],
            ),
            data(
                "legacy",
                [
                    [1, "legacy", "s", None, usage, usage, "gpt-test", None],
                    [2, "legacy", "s", None, usage, usage, "gpt-test", None],
                    [3, "legacy", "s", None, (0, 0, 0, 0, 99), usage, "gpt-test", None],
                ],
            ),
        ]
        conn = sqlite3.connect(":memory:")
        self.addCleanup(conn.close)
        conn.executescript(ingest.SCHEMA)
        stats = collections.Counter()
        ingest.build_rollouts(conn, rows, 4, stats)
        self.assertEqual(
            conn.execute("select count(*),sum(total) from events").fetchone(), (2, 210)
        )
        self.assertEqual(stats["inherited_usage_notifications"], 1)
        self.assertEqual(stats["compaction_context_estimates_excluded"], 1)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.sid = "22222222-2222-4222-8222-222222222222"
        self.path = (
            Path(self.tmp.name) / f"rollout-2026-04-22T09-00-00-{self.sid}.jsonl"
        )
        self.start = ingest.utc("2026-04-22T01:00:00Z")
        self.header = self.line(
            0, "session_meta", {"id": self.sid, "timestamp": "2026-04-22T01:00:00Z"}
        )
        self.path.write_bytes(self.header + self.evidence(1, 3) + self.evidence(2, 4))

    def line(self, second, kind, payload):
        return (
            json.dumps(
                {
                    "timestamp": f"2026-04-22T01:00:{second:02}Z",
                    "type": kind,
                    "payload": payload,
                },
                separators=(",", ":"),
            )
            + "\n"
        ).encode()

    def evidence(self, second, output):
        tokens = {
            "input_tokens": 2,
            "cached_input_tokens": 1,
            "output_tokens": output,
            "total_tokens": 2 + output,
        }
        meter = self.line(
            second,
            "token_usage_record",
            {
                "thread_id": self.sid,
                "response_id": "r" + str(second),
                "usage": tokens,
                "thread_token_usage": tokens,
            },
        )
        quota = self.line(
            second,
            "event_msg",
            {
                "type": "token_count",
                "rate_limits": {
                    "primary": {
                        "used_percent": second,
                        "resets_at": 2000000000,
                        "window_minutes": 300,
                    }
                },
            },
        )
        signal = self.line(
            second, "event_msg", {"type": "stream_error", "message": "network error"}
        )
        return meter + quota + signal

    def collect(self, second, files=None):
        stats = collections.Counter()
        paths = (
            ({self.path: "rollout"} if self.path.exists() else {})
            if files is None
            else files
        )
        result = list(ingest.cache_read(self.db, paths, self.start + second, stats))
        if not result:
            return [], stats
        self.assertEqual(len(result), 1)
        value = result[0][1]
        for field in ["rows", "limits", "signals"]:
            self.assertTrue(all(r[0] <= self.start + second for r in value[field]))
        return [r[4][2] for r in value["rows"]], stats

    def test_advance_rewind_and_retained_missing_file(self):
        self.assertEqual(self.collect(1)[0], [3])
        self.assertEqual(self.collect(2)[0], [3, 4])
        rows, stats = self.collect(1)
        self.assertEqual((rows, stats["cached_files"]), ([3], 1))
        with self.path.open("ab") as stream:
            stream.write(self.evidence(3, 5))
        self.assertEqual(self.collect(1)[0], [3])
        self.path.unlink()
        self.assertEqual(self.collect(0)[0], [])
        self.assertEqual(self.collect(1)[0], [3])
        rows, stats = self.collect(3)
        self.assertEqual((rows, stats["retained_rollouts_partial"]), ([3, 4], 1))

    def test_same_length_preserved_mtime_rewrite_and_truncation(self):
        self.assertEqual(self.collect(3)[0], [3, 4])
        old = self.path.stat()
        self.path.write_bytes(self.header + self.evidence(1, 6) + self.evidence(2, 4))
        os.utime(self.path, ns=(old.st_atime_ns, old.st_mtime_ns))
        self.assertEqual(old.st_size, self.path.stat().st_size)
        self.assertEqual(self.collect(3)[0], [6, 4])
        self.path.write_bytes(self.header + self.evidence(1, 6))
        self.assertEqual(self.collect(3)[0], [6])
        self.path.unlink()
        self.assertEqual(self.collect(3)[0], [6])

    def test_concurrent_append_cannot_mix_prefixes(self):
        read = ingest.read_rollout

        def append_before_read(path, cutoff, **kwargs):
            if not hasattr(append_before_read, "done"):
                with path.open("ab") as stream:
                    stream.write(self.evidence(3, 5))
                append_before_read.done = True
            return read(path, cutoff, **kwargs)

        with patch.object(ingest, "read_rollout", side_effect=append_before_read):
            self.assertEqual(self.collect(5)[0], [3, 4, 5])
        self.assertEqual(self.collect(5)[0], [3, 4, 5])

    def test_continuous_append_publishes_a_verified_prefix_and_recovers_the_tail(self):
        read = ingest.read_rollout
        timestamps = iter((3, 4))

        def append_before_read(path, cutoff, **kwargs):
            moment = next(timestamps)
            with path.open("ab") as stream:
                stream.write(self.evidence(moment, 5))
            return read(path, cutoff, **kwargs)

        with patch.object(ingest, "read_rollout", side_effect=append_before_read):
            rows, stats = self.collect(5)
            self.assertEqual((rows, stats["concurrent_append_prefix"]), ([3, 4, 5], 1))
        self.assertEqual(self.collect(5)[0], [3, 4, 5, 5])

    def test_concurrent_replacement_retries_new_source(self):
        read = ingest.read_rollout

        def replace_after_read(path, cutoff, **kwargs):
            result = read(path, cutoff, **kwargs)
            if not hasattr(replace_after_read, "done"):
                replacement = path.with_suffix(".replacement")
                replacement.write_bytes(self.header + self.evidence(1, 6))
                os.replace(replacement, path)
                replace_after_read.done = True
            return result

        with patch.object(ingest, "read_rollout", side_effect=replace_after_read):
            self.assertEqual(self.collect(5)[0], [6])

    def test_future_context_cannot_change_earlier_charge(self):
        self.path.write_bytes(
            self.header
            + self.line(1, "turn_context", {"model": "old"})
            + self.line(3, "turn_context", {"model": "new"})
            + self.evidence(2, 4)
        )
        paths = {self.path: "rollout"}
        for cutoff in (3, 2):
            [(_, projection)] = list(
                ingest.cache_read(
                    self.db, paths, self.start + cutoff, collections.Counter()
                )
            )
            self.assertEqual(projection["rows"][0][6], "old")

    def test_archive_rotation_deduplicates_or_updates_a_retained_response(self):
        self.collect(5)
        archive = self.path.with_suffix(".jsonl.zst")
        archive.write_bytes(
            ingest.zstandard.ZstdCompressor().compress(
                self.header + self.evidence(1, 6) + self.evidence(2, 4)
            )
        )
        self.path.unlink()
        stats = collections.Counter()
        files = ingest.cache_read(self.db, {archive: "archive"}, self.start + 5, stats)
        with sqlite3.connect(":memory:") as target:
            target.executescript(ingest.SCHEMA)
            ingest.build_rollouts(target, files, self.start + 5, stats)
            self.assertEqual(
                target.execute("select count(*),sum(output) from events").fetchone(),
                (2, 10),
            )
        target.close()
        self.assertEqual(stats["retained_rollouts"], 1)

    def test_rotated_desktop_log_is_retained_and_clipped(self):
        rows = [(t, "model", 4, 2, 3, 1, 7) for t in (1, 2)]
        self.assertEqual(list(ingest.desktop_evidence(self.db, rows, 2)), rows)
        self.assertEqual(list(ingest.desktop_evidence(self.db, [], 1)), rows[:1])


if __name__ == "__main__":
    unittest.main()
