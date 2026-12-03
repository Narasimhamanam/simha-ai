from dataclasses import replace
from decimal import Decimal
import unittest

from scripts.simha_capacity_check import Capacity, estimate_cost, simulate


class CapacityTests(unittest.TestCase):
    def setUp(self):
        self.c = Capacity(200, 1_000_000, 4_000, 3_000_000, 400, 100, 3, 1, 8, 1.0, 15)

    def test_day_can_fit_target(self):
        result = simulate(self.c, 1000, 20)
        self.assertEqual(result["completed_in_simulation"], 1000)
        self.assertEqual(result["attempts_reserved"], 3000)
        self.assertEqual(result["tokens_reserved"], 1_500_000)

    def test_explicit_minute_and_concurrency_bursts(self):
        quota = simulate(replace(self.c, rpm=3), 2, 2)
        self.assertEqual(quota["not_completed"]["queue_deadline"], 1)
        concurrency = simulate(replace(self.c, concurrency=1, max_queue_seconds=2), 2, 2)
        self.assertEqual(concurrency["not_completed"]["queue_deadline"], 1)
        self.assertEqual(concurrency["p95_modeled_completion_seconds"], 3)

    def test_call_amplification_and_daily_token_ceiling(self):
        config = replace(self.c, calls_per_reply=2, daily_tokens=3_000)
        self.assertEqual(config.ceilings()["provider_daily_tokens"], 1)
        result = simulate(config, 2, 0)
        self.assertEqual(result["not_completed"]["daily_budget"], 1)
        self.assertEqual(result["attempts_reserved"], 6)

    def test_single_reply_larger_than_minute_budget_does_not_fit(self):
        result = simulate(replace(self.c, rpm=2), 4, 1)
        self.assertEqual(result["not_completed"]["minute_budget"], 4)

    def test_cost_uses_tries_and_both_token_prices(self):
        self.assertEqual(estimate_cost(self.c, 1000, Decimal(".2"), Decimal(".5")), Decimal(".39"))


if __name__ == "__main__":
    unittest.main()
