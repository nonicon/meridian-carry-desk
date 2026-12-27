"""Unit tests for Meridian Carry Desk's pure strategy functions.

Run with: python3 -m unittest test_bot -v
Standard library only; no network and no credentials are touched, so the
suite is safe to run at any point during the live race.
"""

from __future__ import annotations

from datetime import datetime
import math
import unittest
from zoneinfo import ZoneInfo

import bind
import bot

NY = ZoneInfo("America/New_York")


def ny(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=NY)


class CalendarTests(unittest.TestCase):
    def test_sunday_before_open_is_closed(self) -> None:
        self.assertFalse(bot.market_open(ny(2026, 12, 27, 13, 51)))

    def test_sunday_evening_opens(self) -> None:
        self.assertTrue(bot.market_open(ny(2026, 12, 27, 17, 30)))

    def test_rollover_pause(self) -> None:
        self.assertFalse(bot.market_open(ny(2026, 12, 28, 16, 58)))
        self.assertTrue(bot.market_open(ny(2026, 12, 28, 17, 20)))

    def test_new_year_closure(self) -> None:
        self.assertTrue(bot.market_open(ny(2026, 12, 31, 12, 0)))
        self.assertFalse(bot.market_open(ny(2026, 12, 31, 18, 0)))
        self.assertFalse(bot.market_open(ny(2027, 1, 1, 12, 0)))
        self.assertFalse(bot.market_open(ny(2027, 1, 3, 12, 0)))
        self.assertTrue(bot.market_open(ny(2027, 1, 3, 18, 0)))

    def test_final_cut(self) -> None:
        self.assertTrue(bot.market_open(ny(2027, 1, 4, 16, 30)))
        self.assertFalse(bot.market_open(ny(2027, 1, 4, 17, 30)))

    def test_flatten_windows(self) -> None:
        self.assertTrue(bot.flattening(ny(2026, 12, 31, 15, 30)))
        self.assertTrue(bot.flattening(ny(2027, 1, 4, 15, 30)))
        self.assertFalse(bot.flattening(ny(2026, 12, 29, 15, 30)))


class SignalTests(unittest.TestCase):
    def test_flat_market_sits_in_cash(self) -> None:
        closes = [1.07 + 0.0001 * math.sin(i / 5.0) for i in range(120)]
        self.assertEqual(bot.target_fraction(closes), 0.0)

    def test_steady_uptrend_goes_long_within_cap(self) -> None:
        closes = [1.05 * (1.0006 ** i) for i in range(120)]
        target = bot.target_fraction(closes)
        self.assertGreater(target, 0.0)
        self.assertLessEqual(target, bot.MAX_PAIR_FRAC)

    def test_steady_downtrend_goes_short_within_cap(self) -> None:
        closes = [1.10 * (0.9994 ** i) for i in range(120)]
        target = bot.target_fraction(closes)
        self.assertLess(target, 0.0)
        self.assertGreaterEqual(target, -bot.MAX_PAIR_FRAC)

    def test_short_history_is_cash(self) -> None:
        self.assertEqual(bot.target_fraction([1.07] * 40), 0.0)

    def test_gross_cap_scales_down(self) -> None:
        capped = bot.cap_gross({"A": 0.12, "B": 0.12, "C": -0.12, "D": 0.12})
        self.assertAlmostEqual(sum(abs(v) for v in capped.values()), bot.MAX_GROSS_FRAC)


class SizingTests(unittest.TestCase):
    def test_unit_values(self) -> None:
        self.assertAlmostEqual(bot.unit_value_usd("EUR-USD.KRAKEN", 1.07), 1.07)
        self.assertAlmostEqual(bot.unit_value_usd("USD-CAD.KRAKEN", 1.44), 1.0)

    def test_opening_buy_is_sliced(self) -> None:
        planned = bot.plan_order("EUR-USD.KRAKEN", 1.07, 100_000.0, 0.0, 0.12)
        self.assertEqual(planned, ("buy", 1500.0))

    def test_small_delta_holds(self) -> None:
        # Already at 11.5% against a 12% target: inside the rebalance band.
        qty = 11_500.0 / 1.07
        self.assertIsNone(bot.plan_order("EUR-USD.KRAKEN", 1.07, 100_000.0, qty, 0.12))

    def test_closing_long_sells_quantity(self) -> None:
        planned = bot.plan_order("EUR-USD.KRAKEN", 1.07, 100_000.0, 1000.0, 0.0)
        self.assertIsNotNone(planned)
        side, size = planned  # type: ignore[misc]
        self.assertEqual(side, "sell")
        self.assertLessEqual(size, 1000.0)

    def test_opening_short_sells_quantity(self) -> None:
        planned = bot.plan_order("USD-CAD.KRAKEN", 1.44, 100_000.0, 0.0, -0.12)
        self.assertEqual(planned, ("sell", 1500.0))

    def test_covering_short_buys_notional(self) -> None:
        planned = bot.plan_order("USD-CAD.KRAKEN", 1.44, 100_000.0, -5000.0, 0.0)
        self.assertEqual(planned, ("buy", 1500.0))


class RiskTests(unittest.TestCase):
    def test_loss_stop(self) -> None:
        self.assertTrue(bot.stop_triggered(1000.0, 1.07, 1.069, -400.0, 100_000.0))
        self.assertFalse(bot.stop_triggered(1000.0, 1.07, 1.069, -100.0, 100_000.0))

    def test_adverse_move_stop_both_directions(self) -> None:
        self.assertTrue(bot.stop_triggered(1000.0, 1.07, 1.060, -10.0, 100_000.0))
        self.assertTrue(bot.stop_triggered(-1000.0, 1.07, 1.080, -10.0, 100_000.0))
        self.assertFalse(bot.stop_triggered(-1000.0, 1.07, 1.065, 10.0, 100_000.0))

    def test_flat_position_never_stops(self) -> None:
        self.assertFalse(bot.stop_triggered(0.0, 0.0, 1.07, 0.0, 100_000.0))


class ParticipationTests(unittest.TestCase):
    def test_checkpoints(self) -> None:
        self.assertFalse(bot.fills_behind(ny(2026, 12, 28, 12, 0), 0))
        self.assertTrue(bot.fills_behind(ny(2026, 12, 29, 12, 0), 3))
        self.assertFalse(bot.fills_behind(ny(2026, 12, 29, 12, 0), 6))
        self.assertTrue(bot.fills_behind(ny(2027, 1, 4, 10, 0), 11))
        self.assertFalse(bot.fills_behind(ny(2027, 1, 4, 10, 0), 12))

    def test_weak_target_follows_drift_and_stays_small(self) -> None:
        rising = [1.05 * (1.0004 ** i) for i in range(120)]
        falling = [1.10 * (0.9996 ** i) for i in range(120)]
        self.assertEqual(bot.weak_target_fraction(rising), bot.PARTICIPATION_FRAC)
        self.assertEqual(bot.weak_target_fraction(falling), -bot.PARTICIPATION_FRAC)


class BindTests(unittest.TestCase):
    def test_nonce_shape_and_determinism(self) -> None:
        nonce = bind.compute_bind_nonce("predicted-forex-week-01", "acct", "agt_x")
        self.assertRegex(nonce, r"^mf1:[a-z2-7]{40}$")
        self.assertEqual(nonce, bind.compute_bind_nonce("predicted-forex-week-01", "acct", "agt_x"))
        self.assertNotEqual(nonce, bind.compute_bind_nonce("predicted-forex-week-01", "acct", "agt_y"))


if __name__ == "__main__":
    unittest.main()
