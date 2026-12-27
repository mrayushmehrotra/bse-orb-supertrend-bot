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

        ledger_path = self.log_dir / "paper_bse_trades.json"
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

    def test_adanipower_30m_orb_filters_and_5x_sizing(self) -> None:
        session = datetime(2026, 12, 24, 9, 45, tzinfo=IST)
        candles = _make_session_candles(session)[:20]  # 20 warmup candles
        # 30m ORB: 09:15..09:40 (6 candles) between 100.0 and 102.0 -> OR% = 2.0% (<= 2.5%)
        today_open = session.replace(hour=9, minute=15, second=0, microsecond=0)
        for i in range(6):
            ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=100.5, high=102.0, low=100.0, close=101.0))

        adani_inst = InstrumentInfo(exchange="NSE", security_id="17388", trading_symbol="ADANIPOWER")
        adani_cfg = BotConfig(
            mode="paper",
            access_token="dummy",
            symbol="ADANIPOWER",
            qty=None,
            capital_inr=7_000.0,
            leverage=5.0,
            product="INTRADAY",
            direction="BOTH",
            orb_minutes=30,
            entry_cutoff_time="12:30",
            max_or_pct=2.5,
            log_dir=self.log_dir,
        )
        strat = ORBSupertrendStrategy(adani_cfg, adani_inst, self.broker)

        # Breakout after 12:30 cutoff (12:35) must be ignored
        t_1235 = int(session.replace(hour=12, minute=35).timestamp())
        candles_late = list(candles) + [Candle(ts=t_1235, open=101.5, high=104.0, low=101.0, close=103.5)]
        strat.on_candles(candles_late, now_ist=session.replace(hour=12, minute=41))
        self.assertIsNone(strat.position)

        # Fresh strategy: breakout before 12:30 (09:45) at 103.0 -> qty = (7000*5)//103 = 339
        strat2 = ORBSupertrendStrategy(adani_cfg, adani_inst, self.broker)
        t_0945 = int(session.replace(hour=9, minute=45).timestamp())
        candles_early = list(candles) + [Candle(ts=t_0945, open=101.5, high=103.5, low=101.0, close=103.0)]
        strat2.on_candles(candles_early, now_ist=session.replace(hour=9, minute=51))
        self.assertIsNotNone(strat2.position)
        assert strat2.position is not None
        self.assertEqual(strat2.position.qty, 339)

    def test_or_max_pct_filter_skips_overextended_range(self) -> None:
        session = datetime(2026, 12, 24, 9, 45, tzinfo=IST)
        candles = _make_session_candles(session)[:20]
        # 30m ORB: 100.0 to 104.0 -> OR% = 4.0% (> 2.5%)
        today_open = session.replace(hour=9, minute=15, second=0, microsecond=0)
        for i in range(6):
            ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=101.0, high=104.0, low=100.0, close=102.0))

        adani_inst = InstrumentInfo(exchange="NSE", security_id="17388", trading_symbol="ADANIPOWER")
        adani_cfg = BotConfig(
            mode="paper",
            access_token="dummy",
            symbol="ADANIPOWER",
            capital_inr=7_000.0,
            leverage=5.0,
            orb_minutes=30,
            entry_cutoff_time="12:30",
            max_or_pct=2.5,
            log_dir=self.log_dir,
        )
        strat = ORBSupertrendStrategy(adani_cfg, adani_inst, self.broker)
        t_0945 = int(session.replace(hour=9, minute=45).timestamp())
        candles.append(Candle(ts=t_0945, open=103.5, high=106.0, low=103.0, close=105.5))
        strat.on_candles(candles, now_ist=session.replace(hour=9, minute=51))
        self.assertTrue(strat.orb_filtered_out)
        self.assertIsNone(strat.position)

    def test_bse_combined_preset_or_midpoint_sl_and_min_or(self) -> None:
        session = datetime(2026, 12, 24, 10, 15, tzinfo=IST)
        # 1) Too-tight OR (100.0 to 100.2 -> 0.2% < 0.5% min_or_pct) is filtered out
        candles_tight = _make_session_candles(session)[:20]
        today_open = session.replace(hour=9, minute=15, second=0, microsecond=0)
        for i in range(12):
            ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
            candles_tight.append(Candle(ts=ts, open=100.1, high=100.2, low=100.0, close=100.1))

        bse_cfg = BotConfig(
            mode="paper",
            access_token="dummy",
            symbol="BSE",
            capital_inr=10_000.0,
            leverage=5.0,
            orb_minutes=60,
            initial_sl_mode="or_midpoint",
            entry_cutoff_time="13:30",
            min_or_pct=0.5,
            max_or_pct=3.0,
            log_dir=self.log_dir,
        )
        strat_tight = ORBSupertrendStrategy(bse_cfg, self.instrument, self.broker)
        candles_tight.append(Candle(ts=int(session.timestamp()), open=100.2, high=101.0, low=100.1, close=100.8))
        strat_tight.on_candles(candles_tight, now_ist=session + timedelta(minutes=6))
        self.assertTrue(strat_tight.orb_filtered_out)
        self.assertIsNone(strat_tight.position)

        # 2) Valid OR (99.0 to 101.0 -> 2.02% in [0.5%, 3.0%]), OR Midpoint = 100.0
        candles_ok = _make_session_candles(session)[:20]
        for i in range(12):
            ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
            candles_ok.append(Candle(ts=ts, open=100.0, high=101.0, low=99.0, close=100.2))

        strat_ok = ORBSupertrendStrategy(bse_cfg, self.instrument, self.broker)
        candles_ok.append(Candle(ts=int(session.timestamp()), open=100.8, high=102.0, low=100.5, close=101.5))
        strat_ok.on_candles(candles_ok, now_ist=session + timedelta(minutes=6))
        self.assertIsNotNone(strat_ok.position)
        assert strat_ok.position is not None
        self.assertEqual(strat_ok.position.trailing_sl, 100.0)  # OR Midpoint
        self.assertEqual(strat_ok.position.qty, 492)  # (10,000 * 5) // 101.5 = 492

    def test_dynamic_wallet_balance_sizing_3k_at_5x(self) -> None:
        session = datetime(2026, 12, 24, 10, 15, tzinfo=IST)
        candles = _make_session_candles(session)[:20]
        today_open = session.replace(hour=9, minute=15, second=0, microsecond=0)
        # Scale candles to BSE ~4200 price level (OR 4160..4210 -> ~1.2% in [0.5%, 3.0%])
        for i in range(12):
            ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=4180.0, high=4210.0, low=4160.0, close=4190.0))

        bse_cfg = BotConfig(
            mode="live",
            access_token="dummy",
            symbol="BSE",
            capital_inr=10_000.0,  # ignored when live wallet returns 3000
            leverage=5.0,
            orb_minutes=60,
            initial_sl_mode="or_midpoint",
            entry_cutoff_time="13:30",
            min_or_pct=0.5,
            max_or_pct=3.0,
            log_dir=self.log_dir,
        )
        # Live wallet has 3,000 INR -> 3,000 * 5 = 15,000 -> 15,000 // 4,220 = 3 shares
        strat = ORBSupertrendStrategy(
            bse_cfg,
            self.instrument,
            self.broker,
            balance_fetcher=lambda: 3_000.0,
        )
        candles.append(Candle(ts=int(session.timestamp()), open=4205.0, high=4230.0, low=4200.0, close=4220.0))
        strat.on_candles(candles, now_ist=session + timedelta(minutes=6))
        self.assertIsNotNone(strat.position)
        assert strat.position is not None
        self.assertEqual(strat.position.qty, 3)

        # If wallet only has 500 INR (500*5 = 2500 < 4220), skip safely
        strat_low = ORBSupertrendStrategy(
            bse_cfg,
            self.instrument,
            self.broker,
            balance_fetcher=lambda: 500.0,
        )
        strat_low.on_candles(candles, now_ist=session + timedelta(minutes=6))
        self.assertIsNone(strat_low.position)

    def test_nse_60m_orb_fixed_1_to_2_rr_and_2pct_risk_cap(self) -> None:
        session = datetime(2026, 12, 24, 10, 15, tzinfo=IST)
        candles = _make_session_candles(session)[:20]
        today_open = session.replace(hour=9, minute=15, second=0, microsecond=0)
        # 60m ORB: Open_09:15 = 100.0, OR_LOW = 99.0, OR_HIGH = 101.0 -> OR_PCT = 2.0%
        for i in range(12):
            ts = int((today_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=100.0, high=101.0, low=99.0, close=100.5))

        cfg = BotConfig(
            mode="paper",
            access_token="dummy",
            symbol="HINDPETRO",
            capital_inr=10_000.0,
            leverage=5.0,
            orb_minutes=60,
            initial_sl_mode="or_boundary",
            rr_target=2.0,
            max_risk_pct=2.0,
            entry_cutoff_time="13:30",
            min_or_pct=0.5,
            max_or_pct=3.0,
            max_trades_per_day=1,
            log_dir=self.log_dir,
        )
        strat = ORBSupertrendStrategy(cfg, self.instrument, self.broker)

        # 10:15 breakout at 102.0 -> SL=99.0, Risk=3.0, TP = 102 + 2*3 = 108.0
        # 5x afford = 50000 // 102 = 490; 2% risk cap = 200 // 3 = 66 -> qty = 66
        t_1015 = int(session.timestamp())
        candles.append(Candle(ts=t_1015, open=100.8, high=102.2, low=100.5, close=102.0))
        strat.on_candles(candles, now_ist=session + timedelta(minutes=6))

        self.assertIsNotNone(strat.position)
        assert strat.position is not None
        self.assertEqual(strat.position.qty, 66)
        self.assertEqual(strat.position.trailing_sl, 99.0)
        self.assertEqual(strat.position.target_price, 108.0)
        self.assertAlmostEqual(strat.orb_levels.range_pct, 2.0, places=2)  # type: ignore[union-attr]

        # 10:20 bar hits TP 108.0 intrabar (even if close is lower at 106.5)
        t_1020 = int((session + timedelta(minutes=5)).timestamp())
        candles.append(Candle(ts=t_1020, open=102.0, high=108.5, low=101.8, close=106.5))
        strat.on_candles(candles, now_ist=session + timedelta(minutes=11))
        self.assertIsNone(strat.position)
        self.assertGreater(strat.realized_pnl, 0.0)


if __name__ == "__main__":
    unittest.main()
