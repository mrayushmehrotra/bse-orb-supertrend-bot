"""Unit tests for Shark Exchange US Stock Perps NY ORB 1:1 R strategy."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from bot.indicators import Candle
from shark_us.broker import LiveUSBroker, PaperUSBroker, USStockLedger
from shark_us.shark_api import SharkAPIError, SharkClient
from shark_us.strategy import NY_TZ, NYORBStockStrategy, USStockConfig


class TestNYORBStockStrategy(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.log_dir = Path(self.tmpdir.name)
        self.broker = PaperUSBroker()
        self.ledger = USStockLedger(self.log_dir, mode="paper", starting_equity_usdt=100.0)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_ny_60m_orb_long_1_to_1_tp(self) -> None:
        ny_open = datetime(2026, 12, 24, 9, 30, 0, tzinfo=NY_TZ)
        candles: list[Candle] = []
        # 12 candles in [09:30, 10:30) EST bounded 140.0..142.0
        for i in range(12):
            ts = int((ny_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=141.0, high=142.0 if i == 3 else 141.5, low=140.0 if i == 5 else 140.5, close=141.0))

        # 10:30 breakout at 143.0 -> SL=140.0, 1R=3.0, TP=146.0
        candles.append(Candle(ts=int((ny_open + timedelta(minutes=60)).timestamp()), open=141.8, high=143.2, low=141.5, close=143.0))
        # 10:35 hits TP 146.0
        candles.append(Candle(ts=int((ny_open + timedelta(minutes=65)).timestamp()), open=143.0, high=146.5, low=142.8, close=146.0))

        cfg = USStockConfig(
            mode="paper",
            pairs=("NVDAUSDT",),
            ny_open_time="09:30",
            orb_minutes_list=(30, 60),
            margin_usdt_per_trade=1.18,
            leverage=10.0,
            log_dir=self.log_dir,
        )
        strat = NYORBStockStrategy("NVDAUSDT", 60, cfg, self.broker, self.ledger)
        strat.on_candles(candles, now_ny=ny_open + timedelta(minutes=71))

        self.assertIsNone(strat.position)
        self.assertEqual(strat.trades_today, 1)
        data = json.loads((self.log_dir / "paper_us_stocks_trades.json").read_text(encoding="utf-8"))
        self.assertEqual(data["total_trades"], 1)
        self.assertEqual(data["winning_trades"], 1)
        self.assertGreater(data["total_pnl_usdt"], 0.0)

    def test_live_broker_attaches_native_sl_tp_without_extra_limit_order(self) -> None:
        from unittest.mock import MagicMock

        client = SharkClient("k", "s")
        client._signed_request = MagicMock(return_value={"orderId": "SHK-1", "price": 200.0})
        broker = LiveUSBroker(client, margin_asset="INR")

        fill = broker.open_position(
            pair="AMZNUSDT",
            side="LONG",
            qty=0.10,
            ref_price=200.0,
            sl_price=195.0,
            tp_price=205.0,
        )
        self.assertEqual(fill, 200.0)
        # Only 1 API call (MARKET with stopLossPrice & takeProfitPrice), no extra LIMIT order!
        self.assertEqual(client._signed_request.call_count, 1)
        _method, path, payload = client._signed_request.call_args[0]
        self.assertEqual(path, "/v1/order/place-order")
        self.assertEqual(payload["type"], "MARKET")
        self.assertEqual(payload["stopLossPrice"], 195.0)
        self.assertEqual(payload["takeProfitPrice"], 205.0)

    def test_margin_error_stops_retry_and_respects_can_open_cap(self) -> None:
        ny_open = datetime(2026, 12, 24, 9, 30, 0, tzinfo=NY_TZ)
        candles: list[Candle] = []
        for i in range(6):
            ts = int((ny_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=141.0, high=142.0, low=140.0, close=141.0))
        candles.append(Candle(ts=int((ny_open + timedelta(minutes=30)).timestamp()), open=141.5, high=143.5, low=141.0, close=143.0))

        class MarginFailBroker:
            def __init__(self) -> None:
                self.calls = 0

            def open_position(self, **_kwargs) -> float:
                self.calls += 1
                raise SharkAPIError('Shark POST /v1/order/place-order failed (400): {"error":"3018","details":"Insufficient margin"}')

            def close_position(self, **_kwargs) -> float:
                return 0.0

        cfg = USStockConfig(mode="live", pairs=("AMZNUSDT",), orb_minutes_list=(30,), log_dir=self.log_dir)
        fail_broker = MarginFailBroker()
        strat = NYORBStockStrategy("AMZNUSDT", 30, cfg, fail_broker, self.ledger)
        strat.on_candles(candles, now_ny=ny_open + timedelta(minutes=40))
        self.assertEqual(fail_broker.calls, 1)
        self.assertEqual(strat.trades_today, 1)

        # Second pair blocked by can_open_fn (cap reached)
        strat_blocked = NYORBStockStrategy("TSLAUSDT", 30, cfg, self.broker, self.ledger, can_open_fn=lambda _p: False)
        strat_blocked.on_candles(candles, now_ny=ny_open + timedelta(minutes=40))
        self.assertIsNone(strat_blocked.position)
        self.assertEqual(strat_blocked.trades_today, 1)

    def test_restart_after_tp_does_not_reenter_and_blocks_stale_breakout(self) -> None:
        ny_open = datetime(2026, 12, 24, 9, 30, 0, tzinfo=NY_TZ)
        candles: list[Candle] = []
        for i in range(6):
            ts = int((ny_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=141.0, high=142.0, low=140.0, close=141.0))
        # 10:00 breakout -> closes at 10:05
        candles.append(Candle(ts=int((ny_open + timedelta(minutes=30)).timestamp()), open=141.5, high=143.5, low=141.0, close=143.0))
        # 10:05 TP hit
        candles.append(Candle(ts=int((ny_open + timedelta(minutes=35)).timestamp()), open=143.0, high=146.5, low=142.5, close=146.0))

        cfg = USStockConfig(mode="paper", pairs=("NVDAUSDT",), orb_minutes_list=(30,), log_dir=self.log_dir)
        strat1 = NYORBStockStrategy("NVDAUSDT", 30, cfg, self.broker, self.ledger)
        strat1.on_candles(candles, now_ny=ny_open + timedelta(minutes=41))
        self.assertEqual(len(self.ledger.trades), 1)

        # Simulate re-running the bot later the same day -> must NOT re-enter NVDAUSDT
        reloaded_ledger = USStockLedger(self.log_dir, mode="paper", starting_equity_usdt=100.0)
        strat2 = NYORBStockStrategy("NVDAUSDT", 30, cfg, self.broker, reloaded_ledger)
        strat2.on_candles(candles, now_ny=ny_open + timedelta(minutes=42))
        self.assertIsNone(strat2.position)
        self.assertEqual(len(reloaded_ledger.trades), 1)

        # Fresh stock AMDUSDT started 45 min AFTER breakout candle -> must NOT enter stale breakout
        strat_late = NYORBStockStrategy("AMDUSDT", 30, cfg, self.broker, reloaded_ledger)
        strat_late.on_candles(candles[:7], now_ny=ny_open + timedelta(minutes=80))
        self.assertIsNone(strat_late.position)


if __name__ == "__main__":
    unittest.main()
