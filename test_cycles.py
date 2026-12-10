import json
from pathlib import Path
import sqlite3
import unittest

from cycles import build_cycles


class CycleTests(unittest.TestCase):
    start = 1_700_000_000
    duration = 3600

    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE events(id INTEGER PRIMARY KEY,ts REAL,session TEXT,account TEXT,
                plan TEXT,total INTEGER,account_basis TEXT);
            CREATE TABLE limits(id INTEGER PRIMARY KEY, ts REAL, session TEXT,account TEXT,
                limit_id TEXT,plan TEXT,bucket TEXT,window_minutes INTEGER,reset_at INTEGER,used REAL);
            CREATE TABLE signals(ts REAL,session TEXT,kind TEXT);
        """)

    def obs(
        self,
        seconds,
        plan,
        percent,
        *,
        end=3600,
        account="a",
        session="s",
        bucket="primary",
        minutes=60,
    ):
        self.db.execute(
            "INSERT INTO limits VALUES(NULL,?,?,?,?,?,?,?,?,?)",
            (
                self.start + seconds,
                session,
                account,
                "codex",
                plan,
                bucket,
                minutes,
                self.start + end,
                percent,
            ),
        )
        self.db.execute(
            "INSERT INTO events VALUES(NULL,?,?,?,?,?,?)",
            (
                self.start + seconds,
                session,
                account,
                plan,
                100,
                "account-scoped-thread",
            ),
        )

    def run_audit(self, cutoff=10800):
        self.db.commit()
        build_cycles(self.db, self.start + cutoff, Path("missing-synthetic-pool"))
        return list(
            self.db.execute(
                "SELECT decision,reason,evidence_json FROM transitions ORDER BY ts"
            )
        )

    def test_upgrade_and_repeatable_totals(self):
        self.obs(0, "prolite", 0)
        self.obs(300, "prolite", 85)
        self.obs(380, "promax", 17)
        self.obs(2900, "promax", 100)
        for _ in range(2):
            rows = self.run_audit()
            self.assertEqual([x[0] for x in rows], ["merge"])
            self.assertEqual(
                self.db.execute(
                    "select plans,completeness,closure from cycles"
                ).fetchall(),
                [("prolite+promax", "complete", "exhausted")],
            )
            self.assertEqual(
                self.db.execute(
                    "select plan,count(*) from cycle_events group by 1"
                ).fetchall(),
                [("prolite", 2), ("promax", 2)],
            )

    def test_exhaustion_then_same_anchor(self):
        self.obs(0, "prolite", 0)
        self.obs(300, "prolite", 100)
        self.obs(500, "promax", 19)
        self.assertEqual(self.run_audit()[0][0], "separate")

    def test_reanchored_and_account_switch(self):
        self.obs(0, "prolite", 0, account="pool-a")
        self.obs(300, "prolite", 33, account="pool-a")
        self.obs(1500, "promax", 0, end=5100, account="pool-b")
        self.assertEqual(self.run_audit()[0][:2], ("separate", "账号标识不同"))

    def test_zero_or_unidentified_remains_unknown(self):
        self.obs(0, "prolite", 0, account=None)
        self.obs(300, "prolite", 86, account=None)
        self.obs(500, "promax", 0, account=None)
        self.assertEqual(self.run_audit()[0][0], "unknown")
        self.db.execute("UPDATE limits SET used=17 WHERE plan=?", ("promax",))
        self.assertEqual(self.run_audit()[0][0], "unknown")

    def test_natural_reset_without_exhaustion(self):
        self.obs(0, "plus", 0)
        self.obs(3597, "plus", 62)
        self.obs(3604, "plus", 0, end=7204)
        self.run_audit(3900)
        self.assertEqual(
            self.db.execute(
                "select completeness,closure from cycles order by id"
            ).fetchall(),
            [("complete", "observed-reset"), ("open", "unobserved")],
        )

    def test_same_anchor_blocked_by_limit_error(self):
        self.obs(0, "prolite", 0)
        self.obs(300, "prolite", 86)
        self.obs(500, "promax", 17)
        self.db.execute(
            "INSERT INTO signals VALUES(?,?,?)", (self.start + 320, "s", "limit-error")
        )
        self.assertEqual(self.run_audit()[0][0], "unknown")

    def test_cached_old_tier_requires_parallel_meter_evidence(self):
        self.obs(0, "prolite", 0)
        self.obs(300, "prolite", 87)
        self.obs(320, "prolite", 17)
        for delta, p in [(400, 18), (500, 20), (730, 24), (840, 26)]:
            self.obs(delta, "prolite", p)
            self.obs(delta + 1, "promax", p, session="another")
        self.obs(2900, "promax", 100, session="another")
        rows = self.run_audit()
        self.assertEqual(rows[0][0], "merge")
        proof = json.loads(rows[0][2])
        self.assertEqual(
            (
                proof["previous_used"],
                proof["next_used"],
                proof["first_explicit_tier_used"],
            ),
            (87, 17, 18),
        )
        self.assertEqual(
            self.db.execute(
                "select count(*) from cycle_events where method like ?",
                ("%tier-inferred",),
            ).fetchone()[0],
            5,
        )
        self.assertEqual(
            self.db.execute(
                "select count(*) from events where plan='prolite'"
            ).fetchone()[0],
            7,
        )

    def test_simultaneous_short_and_weekly_buckets(self):
        self.obs(0, "plus", 0)
        self.obs(0, "plus", 0, end=7200, bucket="secondary", minutes=120)
        self.obs(100, "plus", 3)
        self.obs(100, "plus", 1, end=7200, bucket="secondary", minutes=120)
        self.run_audit(200)
        self.assertEqual(
            self.db.execute("select count(*) from cycles").fetchone()[0], 2
        )
        self.assertEqual(
            self.db.execute(
                "select count(distinct event_id) from cycle_events"
            ).fetchone()[0],
            4,
        )


if __name__ == "__main__":
    unittest.main()
