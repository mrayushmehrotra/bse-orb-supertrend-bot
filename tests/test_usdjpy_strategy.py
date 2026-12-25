"""Unit tests for USD/JPY 09:00 UTC 1H ORB + 1-Bar Candle Trail (MT5 SharkFunded)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from usdjpy_mt5.broker_adapter import PaperMT5Broker
from usdjpy_mt5.config import USDJPYConfig
from usdjpy_mt5.data_feed import Bar1H, TickQuote
from usdjpy_mt5.risk_manager import calculate_usdjpy_position_size
from usdjpy_mt5.state_store import StateStore
from usdjpy_mt5.strategy import USDJPYMorningORBStrategy


def _ts(hour: int, day: int = 24) -> int:
    # 2026-12-24 is Thursday (weekday)
    return int(datetime(2026, 12, day, hour, 0, 0, tzinfo=timezone.utc).timestamp())


class TestUSDJPYMorningORB(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.config = USDJPYConfig(
            mode="PAPER",
            paper_equity_usd=10_000.0,
            state_file=self.tmp / "state.json",
            trades_file=self.tmp / "trades.json",
            log_dir=self.tmp,
        )
        self.store = StateStore(self.config.state_file)
        self.broker = PaperMT5Broker(trades_file=self.config.trades_file, starting_equity_usd=10_000.0)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_0_5_pct_usdjpy_sizing_and_min_lot_skip(self) -> None:
        # Equity=$10,000, 0.5% = $50, entry=150.000, stop=0.500 (50 pips)
        # units = (50 * 150) / 0.50 = 15,000 -> 0.15 lots
        res = calculate_usdjpy_position_size(
            account_equity_usd=10_000.0,
            expected_entry_price=150.0,
            stop_distance_jpy=0.50,
            config=self.config,
        )
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.lots, 0.15)
        self.assertEqual(res.units, 15_000.0)

        # Tiny equity ($500 -> $2.50 risk) with 100 pip stop -> 375 units = 0.00375 lots < 0.01 min_lot -> None
        too_small = calculate_usdjpy_position_size(
            account_equity_usd=500.0,
            expected_entry_price=150.0,
            stop_distance_jpy=1.00,
            config=self.config,
        )
        self.assertIsNone(too_small)

    def test_10_pip_min_range_filter_skips_day(self) -> None:
        strat = USDJPYMorningORBStrategy(self.config, self.broker, self.store)
        bars = [Bar1H(ts=_ts(9), open=150.00, high=150.05, low=149.98, close=150.02)]  # 0.07 < 0.10
        tick = TickQuote(bid=150.01, ask=150.02, ts=_ts(10))
        strat.on_step(bars, tick, datetime(2026, 12, 24, 10, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "DONE")
        self.assertIsNone(strat.state.buy_ticket)

    def test_spread_guard_blocks_arming(self) -> None:
        strat = USDJPYMorningORBStrategy(self.config, self.broker, self.store)
        bars = [Bar1H(ts=_ts(9), open=150.00, high=150.40, low=150.00, close=150.25)]
        wide_tick = TickQuote(bid=150.20, ask=150.23, ts=_ts(10))  # 3.0 pips > 2.0 max
        strat.on_step(bars, wide_tick, datetime(2026, 12, 24, 10, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "IDLE")

    def test_oco_fill_cancels_opposite_and_1_bar_tighten_only_trail(self) -> None:
        strat = USDJPYMorningORBStrategy(self.config, self.broker, self.store)
        spy_cancel = MagicMock(wraps=self.broker.cancel_order)
        self.broker.cancel_order = spy_cancel  # type: ignore[method-assign]
        spy_mod = MagicMock(wraps=self.broker.modify_position_sl)
        self.broker.modify_position_sl = spy_mod  # type: ignore[method-assign]

        # 1) 10:00 UTC: arm OCO on 09:00 UTC bar (150.000 .. 150.400 = 40 pips)
        bar9 = Bar1H(ts=_ts(9), open=150.10, high=150.40, low=150.00, close=150.25)
        tick_ok = TickQuote(bid=150.24, ask=150.25, ts=_ts(10))
        strat.on_step([bar9], tick_ok, datetime(2026, 12, 24, 10, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "ARMED")
        sell_ticket = strat.state.sell_ticket

        # 2) 10:15 UTC: Long breaks 150.40 -> fills LONG, cancels sell_ticket
        bar10_forming = Bar1H(ts=_ts(10), open=150.25, high=150.45, low=150.20, close=150.42)
        strat.on_step([bar9, bar10_forming], TickQuote(bid=150.41, ask=150.42, ts=_ts(10) + 900), datetime(2026, 12, 24, 10, 15, 0, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "IN_TRADE")
        self.assertEqual(strat.state.position_side, "LONG")
        self.assertEqual(strat.state.current_sl, 150.00)
        spy_cancel.assert_called_once_with(sell_ticket)

        # 3) 11:00 UTC: 10:00 bar closes higher (low=150.20, close=150.60) -> SL tightens to 150.20
        bar10_closed = Bar1H(ts=_ts(10), open=150.25, high=150.65, low=150.20, close=150.60)
        strat.on_step([bar9, bar10_closed], TickQuote(bid=150.60, ask=150.61, ts=_ts(11)), datetime(2026, 12, 24, 11, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat.state.current_sl, 150.20)
        self.assertEqual(spy_mod.call_count, 1)

        # 4) Restart persistence check: reload strategy from StateStore
        strat_reloaded = USDJPYMorningORBStrategy(self.config, self.broker, self.store)
        self.assertEqual(strat_reloaded.state.status, "IN_TRADE")
        self.assertEqual(strat_reloaded.state.current_sl, 150.20)

        # 5) 12:00 UTC: 11:00 bar has LOWER low (150.15) -> must NOT lower SL (tighten-only!)
        bar11_pullback = Bar1H(ts=_ts(11), open=150.60, high=150.70, low=150.22, close=150.35)
        bar11_lower = Bar1H(ts=_ts(11), open=150.60, high=150.70, low=150.15, close=150.25)
        # First test tighten-only when candidate < current_sl without hitting SL:
        strat_reloaded.state.current_sl = 150.30
        strat_reloaded.on_step([bar9, bar10_closed, bar11_pullback], TickQuote(bid=150.35, ask=150.36, ts=_ts(12)), datetime(2026, 12, 24, 12, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat_reloaded.state.current_sl, 150.30)  # never lowered to 150.22
        self.assertEqual(spy_mod.call_count, 1)  # idempotent: not called again

        # 6) Hit SL on tick -> closes and records trade
        strat_reloaded.on_step([bar9, bar10_closed, bar11_lower], TickQuote(bid=150.28, ask=150.29, ts=_ts(12) + 60), datetime(2026, 12, 24, 12, 1, 0, tzinfo=timezone.utc))
        self.assertEqual(strat_reloaded.state.status, "DONE")
        self.assertTrue(self.config.trades_file.exists())

    def test_11_00_utc_expiry_cancels_both(self) -> None:
        strat = USDJPYMorningORBStrategy(self.config, self.broker, self.store)
        spy_cancel = MagicMock(wraps=self.broker.cancel_order)
        self.broker.cancel_order = spy_cancel  # type: ignore[method-assign]

        bar9 = Bar1H(ts=_ts(9), open=150.10, high=150.50, low=150.00, close=150.25)
        strat.on_step([bar9], TickQuote(bid=150.24, ask=150.25, ts=_ts(10)), datetime(2026, 12, 24, 10, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "ARMED")

        # 11:00 UTC with price still inside range
        bar10 = Bar1H(ts=_ts(10), open=150.25, high=150.45, low=150.05, close=150.20)
        strat.on_step([bar9, bar10], TickQuote(bid=150.20, ask=150.21, ts=_ts(11)), datetime(2026, 12, 24, 11, 0, 5, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "DONE")
        self.assertEqual(spy_cancel.call_count, 2)

    def test_both_sides_touched_cancels_both(self) -> None:
        strat = USDJPYMorningORBStrategy(self.config, self.broker, self.store)
        spy_cancel = MagicMock(wraps=self.broker.cancel_order)
        self.broker.cancel_order = spy_cancel  # type: ignore[method-assign]

        bar9 = Bar1H(ts=_ts(9), open=150.10, high=150.40, low=150.00, close=150.25)
        strat.on_step([bar9], TickQuote(bid=150.24, ask=150.25, ts=_ts(10)), datetime(2026, 12, 24, 10, 0, 5, tzinfo=timezone.utc))

        # 10:00 bar touches BOTH 150.40 and 150.00
        bar10_whipsaw = Bar1H(ts=_ts(10), open=150.25, high=150.45, low=149.95, close=150.20)
        strat.on_step([bar9, bar10_whipsaw], TickQuote(bid=150.20, ask=150.21, ts=_ts(10) + 300), datetime(2026, 12, 24, 10, 5, 0, tzinfo=timezone.utc))
        self.assertEqual(strat.state.status, "DONE")
        self.assertEqual(spy_cancel.call_count, 2)


if __name__ == "__main__":
    unittest.main()
