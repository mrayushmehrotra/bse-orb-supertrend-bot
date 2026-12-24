"""Unit tests for pure-Python Supertrend(10, 3) indicator."""

from __future__ import annotations

import unittest

from bot.indicators import Candle, compute_supertrend


class TestSupertrend(unittest.TestCase):
    def test_empty_and_short_series(self) -> None:
        self.assertEqual(compute_supertrend([], period=10, multiplier=3.0), [])
        short = [Candle(ts=i * 300, open=100, high=102, low=99, close=101) for i in range(5)]
        pts = compute_supertrend(short, period=10, multiplier=3.0)
        self.assertEqual(len(pts), 5)
        self.assertTrue(all(p is None for p in pts))

    def test_uptrend_and_flip_to_downtrend(self) -> None:
        candles: list[Candle] = []
        # 15 rising candles to establish bullish Supertrend(10, 3)
        price = 100.0
        for i in range(15):
            candles.append(
                Candle(
                    ts=1_700_000_000 + i * 300,
                    open=price,
                    high=price + 2.0,
                    low=price - 1.0,
                    close=price + 1.5,
                )
            )
            price += 1.5

        # Sharp drop to force bearish flip
        for j in range(15, 20):
            price -= 8.0
            candles.append(
                Candle(
                    ts=1_700_000_000 + j * 300,
                    open=price + 4.0,
                    high=price + 5.0,
                    low=price - 2.0,
                    close=price,
                )
            )

        pts = compute_supertrend(candles, period=10, multiplier=3.0)
        self.assertIsNone(pts[8])
        self.assertIsNotNone(pts[9])
        self.assertEqual(pts[14].direction, 1)  # type: ignore[union-attr]
        self.assertEqual(pts[-1].direction, -1)  # type: ignore[union-attr]
        # In uptrend, supertrend support is below close; in downtrend, resistance is above close
        self.assertLess(pts[14].supertrend, candles[14].close)  # type: ignore[union-attr]
        self.assertGreater(pts[-1].supertrend, candles[-1].close)  # type: ignore[union-attr]


if __name__ == "__main__":
    unittest.main()
