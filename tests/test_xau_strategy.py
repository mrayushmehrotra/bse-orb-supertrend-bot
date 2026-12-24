"""Unit tests for Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10, 3) tighten_only strategy."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot.indicators import Candle
from shark_gold.broker import PaperGoldBroker
from shark_gold.strategy import AsiaGoldORBStrategy, GoldConfig


def _make_utc_candles(session_day: datetime, orb_high: float = 3655.0, orb_low: float = 3650.0) -> list[Candle]:
    candles: list[Candle] = []
    # 15 warmup candles before 00:00 UTC
    warm_start = session_day - timedelta(minutes=75)
    for i in range(15):
        ts = int((warm_start + timedelta(minutes=5 * i)).timestamp())
        candles.append(Candle(ts=ts, open=3652.0, high=3653.0, low=3651.0, close=3652.0))

    # 6 ORB candles in [00:00, 00:30) UTC
    for i in range(6):
        ts = int((session_day + timedelta(minutes=5 * i)).timestamp())
        h = orb_high if i == 2 else 3653.0
        l = orb_low if i == 4 else 3651.0
        candles.append(Candle(ts=ts, open=3652.0, high=h, low=l, close=3652.5))
    return candles


class TestAsiaGoldStrategy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.log_dir = Path(self.tmpdir.name)
        self.broker = PaperGoldBroker()

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_skip_narrow_or_range(self) -> None:
        day = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)
        candles = _make_utc_candles(day, orb_high=3650.05, orb_low=3650.00)  # width = 0.05 < 0.10
        # Override ORB candles to stay inside 0.05
        for i in range(15, 21):
            candles[i] = Candle(ts=candles[i].ts, open=3650.02, high=3650.05, low=3650.00, close=3650.02)
        candles.append(Candle(ts=int((day + timedelta(minutes=30)).timestamp()), open=3650.03, high=3651.0, low=3650.0, close=3650.8))

        cfg = GoldConfig(mode="paper", min_or_range=0.10, log_dir=self.log_dir)
        strat = AsiaGoldORBStrategy(cfg, self.broker)
        strat.on_candles(candles, now_utc=day + timedelta(minutes=36))
        self.assertTrue(strat.session_skipped)
        self.assertIsNone(strat.position)

    def test_cutoff_blocks_late_breakout(self) -> None:
        day = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)
        candles = _make_utc_candles(day, orb_high=3655.0, orb_low=3650.0)
        # 06:30 UTC candle closes at 06:35 UTC (> 06:30 cutoff)
        candles.append(Candle(ts=int((day + timedelta(hours=6, minutes=30)).timestamp()), open=3654.0, high=3657.0, low=3653.0, close=3656.5))

        cfg = GoldConfig(mode="paper", entry_cutoff_hours=6.0, log_dir=self.log_dir)
        strat = AsiaGoldORBStrategy(cfg, self.broker)
        strat.on_candles(candles, now_utc=day + timedelta(hours=6, minutes=36))
        self.assertIsNone(strat.position)

    def test_risk_sizing_tighten_only_and_no_close_on_st_flip(self) -> None:
        day = datetime(2026, 12, 24, 0, 0, 0, tzinfo=timezone.utc)
        candles = _make_utc_candles(day, orb_high=3655.0, orb_low=3650.0)

        # 00:30 UTC breakout at 3656.0 -> initial_sl = 3650.0, 1R = 6.0
        # equity=1000, risk=0.5% ($5) -> qty = 5 / 6 = 0.833
        candles.append(Candle(ts=int((day + timedelta(minutes=30)).timestamp()), open=3654.0, high=3657.0, low=3653.5, close=3656.0))
        cfg = GoldConfig(mode="paper", equity_usdt=1000.0, risk_per_trade_pct=0.5, log_dir=self.log_dir)
        strat = AsiaGoldORBStrategy(cfg, self.broker)
        strat.on_candles(candles, now_utc=day + timedelta(minutes=36))

        self.assertIsNotNone(strat.position)
        assert strat.position is not None
        self.assertEqual(strat.position.side, "LONG")
        self.assertEqual(strat.position.initial_sl, 3650.0)
        self.assertEqual(strat.position.qty, 0.833)

        # Rally to tighten SL above 3650.0
        for m, cl in [(35, 3660.0), (40, 3665.0), (45, 3670.0)]:
            candles.append(Candle(ts=int((day + timedelta(minutes=m)).timestamp()), open=cl - 2, high=cl + 1, low=cl - 3, close=cl))
        strat.on_candles(candles, now_utc=day + timedelta(minutes=51))
        self.assertIsNotNone(strat.position)
        tightened_sl = strat.position.current_sl
        self.assertGreater(tightened_sl, 3650.0)

        # Bearish Supertrend flip WITHOUT hitting current_sl -> must NOT market-close!
        # Keep low strictly > tightened_sl while close drops enough? Or check that SL never widens.
        # If low > tightened_sl, position stays open even if ST flips bearish.
        safe_drop = tightened_sl + 0.5
        candles.append(Candle(ts=int((day + timedelta(minutes=50)).timestamp()), open=3669.0, high=3669.5, low=safe_drop, close=safe_drop))
        strat.on_candles(candles, now_utc=day + timedelta(minutes=56))
        self.assertIsNotNone(strat.position)
        self.assertEqual(strat.position.current_sl, tightened_sl)

        # Now hit SL -> Paper SL closes position and writes JSON ledger
        candles.append(Candle(ts=int((day + timedelta(minutes=55)).timestamp()), open=tightened_sl + 0.2, high=tightened_sl + 0.3, low=tightened_sl - 1.0, close=tightened_sl - 0.5))
        strat.on_candles(candles, now_utc=day + timedelta(minutes=61))
        self.assertIsNone(strat.position)
        self.assertTrue((self.log_dir / "paper_xauusdt_trades.json").exists())


if __name__ == "__main__":
    unittest.main()
