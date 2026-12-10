"""Cycle pricing, recovery and attribution evidence on a small forensic ledger."""

from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import cycles
import dashboard
import ingest


class CyclePricingDataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        start = datetime(2026, 11, 22, tzinfo=timezone.utc).timestamp()
        cutoff = start + 70
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private-fixture.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(ingest.SCHEMA)
                for ddl in cycles.SCHEMA:
                    db.execute(ddl)
                db.execute("INSERT INTO audit VALUES('cutoff_epoch',?)", (str(cutoff),))
                db.executemany(
                    """INSERT INTO cycles(id,bucket,account,first_seen,last_seen,plans)
                       VALUES(?, 'primary', 'pool-A', ?, ?, ?)""",
                    [
                        (1, start, cutoff, "prolite+promax"),
                        (2, start, cutoff, "unknown"),
                    ],
                )
                db.execute(
                    "INSERT INTO cycle_segments(cycle_id,plan,exhausted_at) VALUES(1,'promax',?)",
                    (start + 50,),
                )
                # id, seconds, model, plan, priceable input, request input, source, owner
                events = [
                    (
                        1,
                        5,
                        "gpt-6.2-astra",
                        "prolite",
                        100,
                        100,
                        "rollout-response",
                        "pool-A",
                    ),
                    (
                        2,
                        20,
                        "gpt-6.2-astra",
                        "prolite",
                        400_000,
                        400_000,
                        "archive-response",
                        "pool-A",
                    ),
                    (3, 30, "no-price", None, 20, 20, "rollout-response", "pool-A"),
                    (4, 45, "gpt-6.2-astra", None, 33, 33, "rollout-response", None),
                    (5, 48, "gpt-6.2-astra", None, 22, None, "pool-legacy-day", None),
                    (6, 50, "gpt-6-luna", "promax", 5, 5, "rollout-response", "pool-B"),
                    (7, 55, "gpt-6-luna", None, 44, 44, "rollout-response", None),
                    (8, 56, "gpt-5.5", "promax", 3, 3, "rollout-response", "pool-A"),
                ]
                db.executemany(
                    """INSERT INTO events(id,ts,model,plan,input,request_input,source,account,
                                          total,cached,output,reasoning) VALUES(?,?,?,?,?,?,?,?,?,0,0,0)""",
                    [
                        (eid, start + dt, model, plan, amt, req, src, a, amt)
                        for eid, dt, model, plan, amt, req, src, a in events
                    ],
                )
                db.executemany(
                    "INSERT INTO cycle_events(cycle_id,event_id,plan) VALUES(1,?,?)",
                    [(1, "prolite"), (2, "promax"), (3, "promax"), (8, "promax")],
                )
            with (
                patch("dashboard.reconcile_speed", return_value={}),
                patch("dashboard.chat_catalog", return_value={}),
                patch("pricing.comparison_candidates", return_value=[]),
            ):
                cls.snapshot = dashboard.make_snapshot(path, cutoff)

    def test_mixed_tier_costs_keep_corrected_plan_and_recovered_sources(self):
        rows = [r for r in self.snapshot["rows"] if r["primary"] == "1"]
        low_tier = [r for r in rows if r["plan"] == "prolite"]
        high_tier = [r for r in rows if r["plan"] == "promax"]
        self.assertEqual(sum(r["t"] for r in low_tier), 100)
        self.assertEqual(sum(r["t"] for r in high_tier), 400_023)
        self.assertAlmostEqual(
            sum(r["cost"][1][0] or 0 for r in rows), (400_100 * 8 + 3 * 5) / 1e6
        )
        self.assertAlmostEqual(
            sum(r["cost"][0][0] or 0 for r in rows),
            (400_000 * 16 + 100 * 8 + 3 * 5) / 1e6,
        )
        self.assertEqual(sum(r["bounded"][0] for r in rows), 3)
        self.assertEqual(sum(r["recovered"] for r in high_tier), 400_000)
        self.assertTrue(
            any(
                r["recoverySources"] == {"archive-response": 400_000} for r in high_tier
            )
        )

    def test_missing_quotes_and_empty_cycles_stay_unknown(self):
        missing = next(r for r in self.snapshot["rows"] if r["model"] == "no-price")
        self.assertEqual(missing["cost"], [[None, None, 0]] * 4)
        self.assertEqual(missing["unpriced"], [{"unknown_model": 20}] * 4)
        self.assertTrue(any(c["id"] == "2" for c in self.snapshot["cycles"]))
        self.assertFalse(any(r["primary"] == "2" for r in self.snapshot["rows"]))

    def test_span_gaps_do_not_inflate_cycle_estimates(self):
        cycle = next(c for c in self.snapshot["cycles"] if c["id"] == "1")
        self.assertNotIn("account", cycle)
        self.assertEqual(
            [(r["after"], r["t"]) for r in cycle["unassigned"]],
            [(False, 33), (True, 44)],
        )
        rows = [r for r in self.snapshot["rows"] if r["primary"] == "1"]
        self.assertEqual(sum(r["t"] for r in rows), 400_123)
        self.assertEqual(sum(r["t"] for r in rows if r["after_primary"]), 3)

    def test_empty_ledger_builds_zero_row_snapshot(self):
        cutoff = datetime(2026, 12, 10, tzinfo=timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "empty-fixture.sqlite3"
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript(ingest.SCHEMA)
                db.execute("INSERT INTO audit VALUES('cutoff_epoch',?)", (str(cutoff),))
                cycles.build_cycles(db, cutoff, pool_path=Path(folder) / "none.sqlite3")
            with (
                patch("dashboard.reconcile_speed", return_value={"report_rows": 0}),
                patch("dashboard.chat_catalog", return_value={"count": 0, "earliest": None, "linked_by_id": 0}),
                patch("pricing.comparison_candidates", return_value=[]),
            ):
                snap = dashboard.make_snapshot(path, cutoff)
            self.assertEqual(snap["rows"], [])
            self.assertEqual(snap["cycles"], [])
            self.assertEqual(snap["sources"], [])
