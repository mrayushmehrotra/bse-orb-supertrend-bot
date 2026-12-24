"""Unit tests for Shark Exchange US Stock Perps NY ORB 1:1 R strategy."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot.indicators import Candle
from shark_us.broker import PaperUSBroker, USStockLedger
from shark_us.strategy import NY_TZ, UTC_TZ, NYORBStockStrategy, USStockConfig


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

    def test_london_60m_orb_eth_short_1_to_1_tp(self) -> None:
        ldn_open = datetime(2026, 12, 24, 7, 0, 0, tzinfo=UTC_TZ)
        candles: list[Candle] = []
        # 12 candles in [07:00, 08:00) UTC bounded 3000.0..3020.0
        for i in range(12):
            ts = int((ldn_open + timedelta(minutes=5 * i)).timestamp())
            candles.append(Candle(ts=ts, open=3010.0, high=3020.0 if i == 2 else 3015.0, low=3000.0 if i == 7 else 3005.0, close=3008.0))

        # 08:00 UTC breakdown at 2990.0 -> SL=3020.0, 1R=30.0, TP=2960.0
        candles.append(Candle(ts=int((ldn_open + timedelta(minutes=60)).timestamp()), open=3001.0, high=3002.0, low=2988.0, close=2990.0))
        # 08:05 UTC hits TP 2960.0
        candles.append(Candle(ts=int((ldn_open + timedelta(minutes=65)).timestamp()), open=2990.0, high=2992.0, low=2958.0, close=2962.0))

        cfg = USStockConfig(mode="paper", margin_usdt_per_trade=2.0, leverage=10.0, log_dir=self.log_dir)
        strat = NYORBStockStrategy(
            "ETHUSDT",
            60,
            cfg,
            self.broker,
            self.ledger,
            session_tz=UTC_TZ,
            open_time="07:00",
            session_tag="LDN",
        )
        strat.on_candles(candles, now_ny=ldn_open + timedelta(minutes=71))

        self.assertIsNone(strat.position)
        self.assertEqual(strat.trades_today, 1)
        data = json.loads((self.log_dir / "paper_us_stocks_trades.json").read_text(encoding="utf-8"))
        self.assertEqual(data["total_trades"], 1)
        self.assertEqual(data["winning_trades"], 1)
        self.assertGreater(data["total_pnl_usdt"], 0.0)


if __name__ == "__main__":
    unittest.main()
