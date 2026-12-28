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
    resume_open_positions,
    step_btst_once,
    step_btst_priority_once,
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


def test_priority_adanipower_first_then_bel_fallback(tmp_path: Path):
    bars_adani = _make_daily_bars(19, 500.0)
    bars_bel = _make_daily_bars(19, 400.0)
    day1 = datetime(2026, 12, 24, 15, 22, tzinfo=IST)

    adani_inst = InstrumentInfo(exchange="NSE", security_id="17388", trading_symbol="ADANIPOWER")
    bel_inst = InstrumentInfo(exchange="NSE", security_id="383", trading_symbol="BEL")

    class StubPriorityClient:
        def __init__(self, adani_bullish: bool) -> None:
            self.adani_bullish = adani_bullish

        def get_ltp(self, scrip: str) -> float:
            return 520.0 if "17388" in scrip else 415.0

        def get_historical_candles(self, scrip: str, interval: str, _s: int, _e: int) -> list[Candle]:
            if interval == "1day":
                return bars_adani if "17388" in scrip else bars_bel
            if "17388" in scrip:
                if self.adani_bullish:
                    return [Candle(ts=int(day1.replace(hour=9, minute=15).timestamp()), open=510.0, high=521.0, low=508.0, close=520.0)]
                return [Candle(ts=int(day1.replace(hour=9, minute=15).timestamp()), open=525.0, high=526.0, low=518.0, close=520.0)]
            return [Candle(ts=int(day1.replace(hour=9, minute=15).timestamp()), open=405.0, high=416.0, low=404.0, close=415.0)]

    # Case 1: ADANIPOWER qualifies -> only ADANIPOWER enters, BEL is skipped
    d1 = tmp_path / "case1"
    c1 = StubPriorityClient(adani_bullish=True)
    p_cfg = BtstConfig(mode="paper", symbol="NSE:ADANIPOWER", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=d1)
    f_cfg = BtstConfig(mode="paper", symbol="NSE:BEL", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=d1)
    p_state = BtstStateStore(d1 / "p.json")
    f_state = BtstStateStore(d1 / "f.json")
    act1, act2 = step_btst_priority_once(
        primary_cfg=p_cfg,
        fallback_cfg=f_cfg,
        client=c1,
        broker=PaperBroker(client=c1, log_dir=d1),
        primary_inst=adani_inst,
        fallback_inst=bel_inst,
        ledger=TradeLedger(log_dir=d1, mode="paper", symbol="BTST_PRIORITY", starting_capital_inr=10_000.0),
        primary_state=p_state,
        fallback_state=f_state,
        now_ist=day1,
    )
    assert act1 == "ENTERED"
    assert act2 == "SKIPPED_PRIMARY_WON"
    assert p_state.open_position is not None and p_state.open_position["qty"] == 76
    assert f_state.open_position is None

    # Case 2: ADANIPOWER fails (red candle) -> BEL enters with 100% funds
    d2 = tmp_path / "case2"
    c2 = StubPriorityClient(adani_bullish=False)
    p_cfg2 = BtstConfig(mode="paper", symbol="NSE:ADANIPOWER", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=d2)
    f_cfg2 = BtstConfig(mode="paper", symbol="NSE:BEL", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=d2)
    p_state2 = BtstStateStore(d2 / "p.json")
    f_state2 = BtstStateStore(d2 / "f.json")
    act1b, act2b = step_btst_priority_once(
        primary_cfg=p_cfg2,
        fallback_cfg=f_cfg2,
        client=c2,
        broker=PaperBroker(client=c2, log_dir=d2),
        primary_inst=adani_inst,
        fallback_inst=bel_inst,
        ledger=TradeLedger(log_dir=d2, mode="paper", symbol="BTST_PRIORITY", starting_capital_inr=10_000.0),
        primary_state=p_state2,
        fallback_state=f_state2,
        now_ist=day1,
    )
    assert act1b == "NO_SIGNAL"
    assert act2b == "ENTERED"
    assert p_state2.open_position is None
    assert f_state2.open_position is not None and f_state2.open_position["qty"] == int((10_000.0 * 4.0) // 415.0)


def test_resume_after_termux_close_and_late_morning_exit(tmp_path: Path):
    adani_inst = InstrumentInfo(exchange="NSE", security_id="17388", trading_symbol="ADANIPOWER")
    bel_inst = InstrumentInfo(exchange="NSE", security_id="383", trading_symbol="BEL")

    class StubLiveClient:
        def get_ltp(self, _s: str) -> float:
            return 530.0

        def get_open_mtf_position(self, sym: str):
            if sym == "ADANIPOWER":
                return {"qty": 76, "entry_price": 520.0}
            return None

    client = StubLiveClient()
    p_cfg = BtstConfig(mode="live", symbol="NSE:ADANIPOWER", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=tmp_path)
    f_cfg = BtstConfig(mode="live", symbol="NSE:BEL", capital_inr=10_000.0, leverage=4.0, product="MTF", log_dir=tmp_path)
    p_state = BtstStateStore(tmp_path / "p_live.json")
    f_state = BtstStateStore(tmp_path / "f_live.json")
    ledger = TradeLedger(log_dir=tmp_path, mode="live", symbol="BTST_PRIORITY", starting_capital_inr=10_000.0)

    # Simulate Termux reopened at 09:45 IST (after 09:30) with empty local state
    late_morning = datetime(2026, 12, 25, 9, 45, tzinfo=IST)
    resume_open_positions(
        configs_and_states=[(p_cfg, adani_inst, p_state), (f_cfg, bel_inst, f_state)],
        client=client,
        ledger=ledger,
        now_ist=late_morning,
    )
    assert p_state.open_position is not None
    assert p_state.open_position["qty"] == 76

    # Reload from disk (like a fresh process) and verify catch-up exit triggers at 09:45 IST
    reloaded_p_state = BtstStateStore(tmp_path / "p_live.json")
    broker = PaperBroker(client=client, log_dir=tmp_path)
    act1, _ = step_btst_priority_once(
        primary_cfg=p_cfg,
        fallback_cfg=f_cfg,
        client=client,
        broker=broker,
        primary_inst=adani_inst,
        fallback_inst=bel_inst,
        ledger=ledger,
        primary_state=reloaded_p_state,
        fallback_state=f_state,
        now_ist=late_morning,
    )
    assert act1 == "EXITED"
    assert reloaded_p_state.open_position is None
    assert len(ledger.trades) == 1
    assert ledger.trades[0]["pnl"] == 76 * (530.0 - 520.0)
