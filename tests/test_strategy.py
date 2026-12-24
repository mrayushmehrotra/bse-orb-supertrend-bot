"""Unit tests for 60m ORB + 5m Supertrend(10, 3) strategy, 10k INR sizing, and JSON ledger."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from bot.broker import PaperBroker
from bot.config import BotConfig
from bot.indicators import Candle
from bot.indstocks_api import IST, InstrumentInfo
from bot.strategy import ORBSupertrendStrategy, compute_orb_levels


def _make_session_candles(base_date: datetime) -> list[Candle]:
    """Generate warmup + 09:15..10:10 IST 5m candles."""
    candles: list[Candle] = []
    prev_start = (base_date - timedelta(days=1)).replace(hour=13, minute=0, second=0, microsecond=0)
    for i in range(20):
        ts = int((prev_start + timedelta(minutes=5 * i)).timestamp())
        candles.append(Candle(ts=ts, open=100.0, high=101.0, low=99.0, close=100.2))

    today_open = base_date.replace(hour=9, minute=15, second=0, microsecond=0)
    for i in range(12):
        ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
        high = 105.0 if i == 3 else 103.0
        low = 98.0 if i == 7 else 100.0
        candles.append(Candle(ts=ts, open=101.0, high=high, low=low, close=102.0))

    return candles


class TestORBStrategy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.log_dir = Path(self.tmpdir.name)
        self.instrument = InstrumentInfo(exchange="NSE", security_id="19585", trading_symbol="BSE")
        self.config = BotConfig(
            mode="paper",
            access_token="dummy",
            symbol="BSE",
            qty=None,  # auto-size from 10,000 INR paper capital
            capital_inr=10_000.0,
            product="INTRADAY",
            direction="BOTH",
            log_dir=self.log_dir,
        )
        self.mock_client = MagicMock()
        self.mock_client.get_ltp.side_effect = RuntimeError("use ref_price fallback")
        self.broker = PaperBroker(client=self.mock_client, log_dir=self.log_dir)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_orb_levels_60m(self) -> None:
        session = datetime(2026, 12, 24, 10, 20, tzinfo=IST)
        candles = _make_session_candles(session)
        orb = compute_orb_levels(candles, session_date=session, orb_minutes=60)
        self.assertIsNotNone(orb)
        assert orb is not None
        self.assertEqual(orb.high, 105.0)
        self.assertEqual(orb.low, 98.0)
        self.assertEqual(orb.candle_count, 12)

    def test_long_breakout_10k_sizing_and_json_ledger(self) -> None:
        session = datetime(2026, 12, 24, 10, 15, tzinfo=IST)
        candles = _make_session_candles(session)
        strat = ORBSupertrendStrategy(self.config, self.instrument, self.broker)

        # 10:15 candle breaks above ORB High (105.0) -> closes at 107.0
        # 10,000 // 107 = 93 shares
        t_1015 = int(session.replace(hour=10, minute=15).timestamp())
        candles.append(Candle(ts=t_1015, open=104.0, high=108.0, low=103.5, close=107.0))
        strat.on_candles(candles, now_ist=session + timedelta(minutes=6))

        self.assertIsNotNone(strat.position)
        assert strat.position is not None
        self.assertEqual(strat.position.side, "LONG")
        self.assertEqual(strat.position.qty, 93)
        self.assertEqual(strat.trades_today, 1)
        initial_sl = strat.position.trailing_sl

        # 10:20..10:40 rally higher -> trailing SL ratchets above entry (107.0)
        for m, close_px in [(20, 110.0), (25, 114.0), (30, 118.0), (35, 122.0), (40, 126.0)]:
            ts = int(session.replace(hour=10, minute=m).timestamp())
            candles.append(Candle(ts=ts, open=close_px - 2, high=close_px + 1, low=close_px - 3, close=close_px))
            strat.on_candles(candles, now_ist=session.replace(hour=10, minute=m + 5))

        self.assertIsNotNone(strat.position)
        self.assertGreater(strat.position.trailing_sl, initial_sl)  # type: ignore[union-attr]

        # Intrabar LTP drops below trailing SL -> closes position and writes JSON ledger
        sl_now = strat.position.trailing_sl  # type: ignore[union-attr]
        strat.check_intrabar_sl(sl_now - 0.5)
        self.assertIsNone(strat.position)
        self.assertGreater(strat.realized_pnl, 0.0)
        self.assertTrue((self.log_dir / "trades.csv").exists())

        ledger_path = self.log_dir / "paper_trades.json"
        self.assertTrue(ledger_path.exists())
        ledger_data = json.loads(ledger_path.read_text(encoding="utf-8"))
        self.assertEqual(ledger_data["starting_capital_inr"], 10000.0)
        self.assertEqual(ledger_data["total_trades"], 1)
        self.assertEqual(ledger_data["winning_trades"], 1)
        self.assertGreater(ledger_data["total_realized_pnl"], 0.0)
        self.assertEqual(ledger_data["current_capital_inr"], round(10000.0 + ledger_data["total_realized_pnl"], 2))
        self.assertIsNone(ledger_data["open_position"])
        self.assertEqual(ledger_data["trades"][0]["symbol"], "BSE")
        self.assertEqual(ledger_data["trades"][0]["qty"], 93)

    def test_square_off_closes_open_position(self) -> None:
        session = datetime(2026, 12, 24, 10, 15, tzinfo=IST)
        candles = _make_session_candles(session)
        strat = ORBSupertrendStrategy(self.config, self.instrument, self.broker)

        t_1015 = int(session.replace(hour=10, minute=15).timestamp())
        candles.append(Candle(ts=t_1015, open=99.0, high=99.5, low=95.0, close=96.0))
        strat.on_candles(candles, now_ist=session + timedelta(minutes=6))

        self.assertIsNotNone(strat.position)
        assert strat.position is not None
        self.assertEqual(strat.position.side, "SHORT")

        sq_time = session.replace(hour=15, minute=15)
        squared_off = strat.check_square_off(sq_time, ref_price=95.0)
        self.assertTrue(squared_off)
        self.assertIsNone(strat.position)


if __name__ == "__main__":
    unittest.main()
