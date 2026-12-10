import unittest

from benchmarks import compare_cycle
from comparison import _possibly_same_account
from pricing import quote


class PricingTests(unittest.TestCase):
    def test_long_threshold_uses_inclusive_request_input(self):
        short = quote("gpt-6.2-astra", 272_000, 250_000, 800_000)
        self.assertAlmostEqual(
            short["usd"], (22_000 * 8 + 250_000 * 0.4 + 800_000 * 40) / 1e6
        )
        long = quote("gpt-6.2-astra", 272_001, 250_000, 100)
        self.assertAlmostEqual(
            long["usd"], (22_001 * 16 + 250_000 * 0.8 + 100 * 60) / 1e6
        )
        self.assertIsNone(
            quote("gpt-6.2-astra", 272_001, 250_000, 100, per_request=False)["usd"]
        )

    def test_legacy_session_scope_can_remain_unknown(self):
        for flag, value in [(False, 0.000025), (True, 0.000050), (None, None)]:
            with self.subTest(flag=flag):
                result = quote("gpt-5.4", 10, 0, 0, session_long=flag)
                self.assertEqual(result["usd"], value)
        self.assertEqual(
            quote("gpt-5.4", 10, 0, 0, long_context=False)["usd"], 0.000025
        )

    def test_dated_card_and_unknowns(self):
        for day, expected in [
            ("2026-08-20", 5),
            ("2026-08-21", 4),
            ("2026-12-01", None),
        ]:
            with self.subTest(day=day):
                self.assertEqual(
                    quote(
                        "gpt-5.6-sol",
                        1_000_000,
                        0,
                        0,
                        long_context=False,
                        basis="historical",
                        when=day,
                    )["usd"],
                    expected,
                )
        self.assertIsNone(quote("codex-auto-review", 20, 5, 1)["usd"])
        self.assertIsNone(quote("gpt-6.2-sol", 20, 21, 1)["usd"])

    def test_only_reverified_models_price_the_new_cycle_dates(self):
        for model, expected in [("gpt-6.2-astra", 8), ("gpt-6-luna", 0.1)]:
            for day in ("2026-11-29", "2026-11-30", "2026-12-01"):
                with self.subTest(model=model, day=day):
                    self.assertEqual(
                        quote(model, 1_000_000, 0, 0, long_context=False,
                              basis="historical", when=day)["usd"], expected
                    )
        for model, day in [
            ("gpt-6.2-astra", "2026-12-02"),
            ("gpt-6.2-sol", "2026-11-29"),
            ("gpt-5.6-sol", "2026-12-01"),
        ]:
            with self.subTest(model=model, day=day):
                self.assertIsNone(
                    quote(model, 1_000_000, 0, 0, long_context=False,
                          basis="historical", when=day)["usd"]
                )
        self.assertEqual(
            quote("gpt-5.6-sol", 1_000_000, 0, 0,
                  long_context=False, basis="snapshot")["usd"], 4
        )

    def test_cache_writes_replace_an_input_category(self):
        cost = quote("gpt-6.2-sol", 400, 200, 3, write_30m=100, write_12h=100)
        self.assertAlmostEqual(
            cost["usd"], (200 * 0.1 + 100 * 2.5 + 100 * 5 + 3 * 10) / 1e6
        )
        self.assertEqual(cost["unknown_write_uplift_max_usd"], 0)
        self.assertIsNone(
            quote(
                "gpt-5.6-sol",
                100,
                0,
                0,
                basis="historical",
                when="2026-08-21",
                write_12h=1,
            )["usd"]
        )

    def test_peer_window_and_account_namespaces(self):
        args = dict(
            plan="plus",
            start="2026-09-29",
            end="2026-09-30",
            minutes=300,
            total_tokens=48_931_116,
            complete=True,
            exhausted=True,
        )
        self.assertEqual(compare_cycle(**args)[0]["ratio"], 1)
        self.assertEqual(compare_cycle(**args, coverage=False), [])
        self.assertEqual(compare_cycle(**dict(args, plan="promax")), [])
        self.assertFalse(_possibly_same_account("pool-a", "pool-b"))
        self.assertTrue(_possibly_same_account("pool-a", "a"))
        self.assertTrue(_possibly_same_account("a", "b"))


if __name__ == "__main__":
    unittest.main()
