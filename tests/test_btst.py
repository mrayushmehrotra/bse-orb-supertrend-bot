"""Unit tests for the ADANIPOWER MTF 4x BTST-2 engine."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

from bot.broker import PaperBroker, TradeLedger
from bot.btst import (
    BtstConfig,
    BtstStateStore,
    compute_btst_qty,
    evaluate_btst2_signal,
    step_btst_once,
)
from bot.indstocks_api import Candle, IST, InstrumentInfo
from bot.kotak_neo_api import KotakNeoClient


def _make_daily_bars(count: int, close_base: float = 500.0) -> list[Candle]:
    start = datetime(2026, 12, 1, 9, 15, tzinfo=IST)
    bars = []
    for i in range(count):
        dt = start + timedelta(days=i)
        c = close_base + i * 0.5
        bars.append(Candle(ts=int(dt.timestamp()), open=c - 2.0, high=c + 1.0, low=c - 4.0, close=c, volume=1000))
    return bars


def test_evaluate_btst2_signal_triggers_on_strong_green_above_sma20():
    bars = _make_daily_bars(19, 500.0)
    dt = datetime(2026, 12, 24, 9, 15, tzinfo=IST)
    bars.append(Candle(ts=int(dt.timestamp()), open=510.0, high=520.0, low=508.0, close=519.0, volume=1500))
    ok, metrics = evaluate_btst2_signal(bars, sma_period=20, min_ibs=0.75)
    assert ok is True
    assert metrics["ibs"] >= 0.75
    assert metrics["close"] > metrics["sma20"]


def test_evaluate_btst2_signal_rejects_weak_close_or_red_or_below_sma():
    base = _make_daily_bars(19, 500.0)
    dt = datetime(2026, 12, 24, 9, 15, tzinfo=IST)

    weak = base + [Candle(ts=int(dt.timestamp()), open=510.0, high=520.0, low=510.0, close=513.0, volume=1000)]
    ok, _ = evaluate_btst2_signal(weak)
    assert ok is False

    red = base + [Candle(ts=int(dt.timestamp()), open=519.0, high=520.0, low=510.0, close=518.0, volume=1000)]
    ok, _ = evaluate_btst2_signal(red)
    assert ok is False

    below = base + [Candle(ts=int(dt.timestamp()), open=490.0, high=495.0, low=488.0, close=494.0, volume=1000)]
    ok, _ = evaluate_btst2_signal(below)
    assert ok is False


def test_compute_btst_qty_4x_leverage():
    assert compute_btst_qty(10_000.0, 4.0, 500.0) == 80
    assert compute_btst_qty(3_000.0, 4.0, 500.0) == 24
    assert compute_btst_qty(100.0, 4.0, 500.0) == 0


def test_step_btst_once_overnight_buy_and_next_open_exit(tmp_path: Path):
    bars = _make_daily_bars(19, 500.0)
    day1 = datetime(2026, 12, 24, 15, 22, tzinfo=IST)
    day2 = datetime(2026, 12, 25, 9, 16, tzinfo=IST)

    class StubClient:
        def __init__(self) -> None:
            self.ltp = 520.0

        def get_ltp(self, _scrip: str) -> float:
            return self.ltp

        def get_available_funds(self) -> float:
            return 10_000.0

        def get_historical_candles(self, _scrip: str, interval: str, _s: int, _e: int) -> list[Candle]:
            if interval == "1day":
                return bars
            return [Candle(ts=int(day1.replace(hour=9, minute=15).timestamp()), open=510.0, high=521.0, low=508.0, close=520.0)]

    client = StubClient()
    inst = InstrumentInfo(exchange="NSE", security_id="17388", trading_symbol="ADANIPOWER")
    cfg = BtstConfig(mode="paper", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=tmp_path)
    broker = PaperBroker(client=client, log_dir=tmp_path)
    ledger = TradeLedger(log_dir=tmp_path, mode="paper", symbol="ADANIPOWER_BTST", starting_capital_inr=10_000.0)
    state = BtstStateStore(tmp_path / "state.json")

    action1 = step_btst_once(
        config=cfg, client=client, broker=broker, instrument=inst, ledger=ledger, state=state, now_ist=day1
    )
    assert action1 == "ENTERED"
    assert state.open_position is not None
    assert state.open_position["qty"] == int((10_000.0 * 4.0) // 520.0)

    client.ltp = 530.0
    action2 = step_btst_once(
        config=cfg, client=client, broker=broker, instrument=inst, ledger=ledger, state=state, now_ist=day2
    )
    assert action2 == "EXITED"
    assert state.open_position is None
    assert len(ledger.trades) == 1
    assert ledger.trades[0]["pnl"] == 76 * (530.0 - 520.0)


def test_kotak_neo_place_order_supports_mtf():
    client = KotakNeoClient.__new__(KotakNeoClient)
    client.base_url = "https://mock.kotak"
    client.trading_token = "tok"
    client.trading_sid = "sid"
    client.timeout = 15
    client.session = MagicMock()
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"stat": "Ok", "nOrdNo": "MTF123"}
    client.session.post.return_value = mock_resp

    res = client.place_order(
        security_id="17388",
        txn_type="BUY",
        qty=76,
        product="MTF",
        exchange="NSE",
        trading_symbol="ADANIPOWER-EQ",
    )
    assert res["order_id"] == "MTF123"
    posted_data = client.session.post.call_args.kwargs["data"]["jData"]
    assert '"pc": "MTF"' in posted_data


def test_bel_dual_capital_fraction_sizing(tmp_path: Path):
    bars = _make_daily_bars(19, 400.0)
    day1 = datetime(2026, 12, 24, 15, 22, tzinfo=IST)

    class StubBELClient:
        def get_ltp(self, _scrip: str) -> float:
            return 415.0

        def get_available_funds(self) -> float:
            return 10_000.0

        def get_historical_candles(self, _scrip: str, interval: str, _s: int, _e: int) -> list[Candle]:
            if interval == "1day":
                return bars
            return [Candle(ts=int(day1.replace(hour=9, minute=15).timestamp()), open=405.0, high=416.0, low=404.0, close=415.0)]

    client = StubBELClient()
    inst = InstrumentInfo(exchange="NSE", security_id="383", trading_symbol="BEL")
    cfg = BtstConfig(
        mode="paper",
        symbol="NSE:BEL",
        capital_inr=10_000.0,
        capital_fraction=0.5,
        leverage=4.0,
        product="MTF",
        log_dir=tmp_path,
    )
    broker = PaperBroker(client=client, log_dir=tmp_path)
    ledger = TradeLedger(log_dir=tmp_path, mode="paper", symbol="BEL_BTST", starting_capital_inr=5_000.0)
    state = BtstStateStore(tmp_path / "bel_state.json")

    action = step_btst_once(
        config=cfg, client=client, broker=broker, instrument=inst, ledger=ledger, state=state, now_ist=day1
    )
    assert action == "ENTERED"
    assert state.open_position is not None
    # 50% of 10k = 5,000 * 4x = 20,000 / 415 = 48 shares
    assert state.open_position["qty"] == int((5_000.0 * 4.0) // 415.0)
