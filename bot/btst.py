"""ADANIPOWER MTF 4x BTST-2 (Green Close + >20-SMA + Top-25% Close -> Next Open) engine."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Sequence

from bot.broker import Broker, CompletedTrade, TradeLedger
from bot.indstocks_api import Candle, IST, InstrumentInfo

logger = logging.getLogger(__name__)


@dataclass
class BtstConfig:
    """Runtime configuration for the ADANIPOWER MTF 4x BTST-2 bot."""

    mode: str = "paper"  # "paper" | "live"
    broker_provider: str = "kotak_neo"  # "kotak_neo" | "indmoney"
    access_token: str = ""
    kotak_mobile: str = ""
    kotak_ucc: str = ""
    kotak_mpin: str = ""
    kotak_totp: str = ""
    kotak_totp_secret: str = ""
    symbol: str = "NSE:ADANIPOWER"
    product: str = "MTF"
    leverage: float = 4.0
    capital_inr: float = 10_000.0
    capital_fraction: float = 1.0
    sma_period: int = 20
    min_ibs: float = 0.75
    entry_start: dtime = dtime(15, 20)
    entry_end: dtime = dtime(15, 28)
    exit_start: dtime = dtime(9, 15)
    exit_end: dtime = dtime(9, 30)
    poll_interval_sec: int = 10
    base_url: str = "https://api.indstocks.com"
    algo_id: str = "9999999999999999"
    log_dir: Path = Path("logs")


def evaluate_btst2_signal(
    daily_bars: Sequence[Candle],
    sma_period: int = 20,
    min_ibs: float = 0.75,
) -> tuple[bool, dict[str, float]]:
    """Return (triggered, metrics) for BTST-2 on the latest daily bar.

    Rules:
    1. Green Close: close > open
    2. Trend Filter: close > 20-day SMA of closes
    3. Strong Close (IBS): (close - low) / (high - low) >= 0.75 (top 25% of day's range)
    """
    if len(daily_bars) < sma_period:
        return False, {}

    latest = daily_bars[-1]
    closes = [b.close for b in daily_bars[-sma_period:]]
    sma = sum(closes) / float(sma_period)
    rng = latest.high - latest.low
    ibs = (latest.close - latest.low) / rng if rng > 0 else 0.0

    is_green = latest.close > latest.open
    above_sma = latest.close > sma
    strong_close = ibs >= min_ibs

    metrics = {
        "open": latest.open,
        "high": latest.high,
        "low": latest.low,
        "close": latest.close,
        "sma20": sma,
        "ibs": ibs,
    }
    return (is_green and above_sma and strong_close), metrics


def compute_btst_qty(available_funds: float, leverage: float, price: float) -> int:
    """Compute whole-share quantity using available wallet balance * MTF leverage."""
    if available_funds <= 0 or leverage <= 0 or price <= 0:
        return 0
    return int((available_funds * leverage) // price)


class BtstStateStore:
    """Persists overnight BTST position & daily guard flags across restarts."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.open_position: dict[str, Any] | None = None
        self.last_entry_date: str | None = None
        self.last_exit_date: str | None = None
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.open_position = data.get("open_position")
                self.last_entry_date = data.get("last_entry_date")
                self.last_exit_date = data.get("last_exit_date")
        except (OSError, json.JSONDecodeError):
            pass

    def save(self) -> None:
        payload = {
            "open_position": self.open_position,
            "last_entry_date": self.last_entry_date,
            "last_exit_date": self.last_exit_date,
        }
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _build_today_daily_bar(
    client: Any,
    instrument: InstrumentInfo,
    now_ist: datetime,
) -> Candle | None:
    """Construct today's live OHLC candle from 5m bars + LTP up to current time."""
    day_start = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
    bars_5m = client.get_historical_candles(
        instrument.scrip_code,
        "5minute",
        int(day_start.timestamp() * 1000),
        int(now_ist.timestamp() * 1000),
    )
    today_bars = [
        b for b in bars_5m
        if datetime.fromtimestamp(b.ts, IST).date() == now_ist.date()
    ]
    ltp: float | None = None
    try:
        ltp = client.get_ltp(instrument.scrip_code)
    except Exception:
        pass

    if not today_bars and ltp is None:
        return None

    if today_bars:
        o = today_bars[0].open
        h = max(b.high for b in today_bars)
        l = min(b.low for b in today_bars)
        c = ltp if ltp is not None else today_bars[-1].close
        if ltp is not None:
            h = max(h, ltp)
            l = min(l, ltp)
        v = sum(b.volume for b in today_bars)
    else:
        assert ltp is not None
        o = h = l = c = ltp
        v = 0.0

    return Candle(ts=int(day_start.timestamp()), open=o, high=h, low=l, close=c, volume=v)


def _fetch_daily_with_today(
    client: Any,
    instrument: InstrumentInfo,
    now_ist: datetime,
    lookback_days: int = 60,
) -> list[Candle]:
    """Fetch recent daily bars and replace/append today's live daily candle."""
    end_ms = int(now_ist.timestamp() * 1000)
    start_ms = int((now_ist - timedelta(days=lookback_days)).timestamp() * 1000)
    daily_bars = client.get_historical_candles(instrument.scrip_code, "1day", start_ms, end_ms)

    today_date = now_ist.date()
    filtered = [
        b for b in daily_bars
        if datetime.fromtimestamp(b.ts, IST).date() < today_date
    ]
    today_bar = _build_today_daily_bar(client, instrument, now_ist)
    if today_bar is not None:
        filtered.append(today_bar)
    filtered.sort(key=lambda b: b.ts)
    return filtered


def _resolve_wallet_funds(config: BtstConfig, client: Any, ledger: TradeLedger) -> float:
    """Fetch allocated funds: live wallet * capital_fraction in LIVE mode, or paper ledger equity."""
    if config.mode == "live":
        try:
            funds = client.get_available_funds()
            if funds is not None and funds > 0:
                return float(funds) * config.capital_fraction
        except Exception as exc:
            logger.warning("Failed to fetch live funds (%s); using configured capital %.2f", exc, config.capital_inr)
        return config.capital_inr * config.capital_fraction
    return max(0.0, ledger.current_capital_inr)


def step_btst_once(
    *,
    config: BtstConfig,
    client: Any,
    broker: Broker,
    instrument: InstrumentInfo,
    ledger: TradeLedger,
    state: BtstStateStore,
    now_ist: datetime | None = None,
) -> str:
    """Execute one poll cycle of the ADANIPOWER MTF 4x BTST-2 bot. Returns action tag."""
    now = now_ist or datetime.now(IST)
    today_str = now.strftime("%Y-%m-%d")
    cur_t = now.time()

    # 1. Morning Exit: Sell overnight MTF position at Next Session Open (>= 09:15 IST, including catch-up after restart)
    if state.open_position is not None:
        entry_date = str(state.open_position.get("entry_date", ""))
        if entry_date < today_str and cur_t >= config.exit_start:
            qty = int(state.open_position["qty"])
            entry_price = float(state.open_position["entry_price"])
            entry_time = str(state.open_position.get("entry_time_ist", entry_date))
            ref_price = entry_price
            try:
                ref_price = client.get_ltp(instrument.scrip_code)
            except Exception:
                pass

            res = broker.execute_order(
                instrument=instrument,
                txn_type="SELL",
                qty=qty,
                product=config.product,
                ref_price=ref_price,
                reason="BTST-2 Next Open Exit",
            )
            cap_used = round(entry_price * qty, 2)
            pnl_val = round((res.fill_price - entry_price) * qty, 2)
            pnl_pct = round((pnl_val / cap_used) * 100.0, 2) if cap_used > 0 else 0.0
            ledger.record_completed_trade(
                CompletedTrade(
                    trade_id=f"BTST-{uuid.uuid4().hex[:8].upper()}",
                    mode=config.mode.upper(),
                    symbol=instrument.trading_symbol,
                    exchange=instrument.exchange,
                    side="BUY",
                    qty=qty,
                    entry_price=entry_price,
                    entry_time_ist=entry_time,
                    exit_price=res.fill_price,
                    exit_time_ist=res.timestamp_ist,
                    capital_used=cap_used,
                    pnl=pnl_val,
                    pnl_pct=pnl_pct,
                    exit_reason="NEXT_OPEN_EXIT",
                )
            )
            state.open_position = None
            state.last_exit_date = today_str
            state.save()
            logger.info(
                "[BTST EXIT] Sold %d %s @ %.2f (Entry %.2f) | Wallet Equity=INR %.2f",
                qty,
                instrument.trading_symbol,
                res.fill_price,
                entry_price,
                ledger.current_capital_inr,
            )
            return "EXITED"
        return "HOLDING_OVERNIGHT"

    # 2. Afternoon Entry: Check BTST-2 conditions between 15:20 and 15:28 IST
    if config.entry_start <= cur_t <= config.entry_end and state.last_entry_date != today_str:
        daily_bars = _fetch_daily_with_today(client, instrument, now)
        triggered, metrics = evaluate_btst2_signal(
            daily_bars,
            sma_period=config.sma_period,
            min_ibs=config.min_ibs,
        )
        if not triggered:
            logger.info(
                "[BTST SCAN] %s no entry | Close=%.2f Open=%.2f SMA20=%.2f IBS=%.2f",
                instrument.trading_symbol,
                metrics.get("close", 0.0),
                metrics.get("open", 0.0),
                metrics.get("sma20", 0.0),
                metrics.get("ibs", 0.0),
            )
            state.last_entry_date = today_str
            state.save()
            return "NO_SIGNAL"

        funds = _resolve_wallet_funds(config, client, ledger)
        ref_price = metrics["close"]
        qty = compute_btst_qty(funds, config.leverage, ref_price)
        if qty < 1:
            logger.warning(
                "[BTST SKIP] Insufficient buying power: Funds=INR %.2f * %.1fx < Price %.2f",
                funds,
                config.leverage,
                ref_price,
            )
            state.last_entry_date = today_str
            state.save()
            return "INSUFFICIENT_FUNDS"

        res = broker.execute_order(
            instrument=instrument,
            txn_type="BUY",
            qty=qty,
            product=config.product,
            ref_price=ref_price,
            reason=f"BTST-2 MTF {config.leverage:.0f}x (Close>{config.sma_period}SMA, IBS={metrics['ibs']:.2f})",
        )
        state.open_position = {
            "symbol": instrument.trading_symbol,
            "exchange": instrument.exchange,
            "security_id": instrument.security_id,
            "qty": qty,
            "entry_price": res.fill_price,
            "entry_date": today_str,
            "entry_time_ist": res.timestamp_ist,
            "order_id": res.order_id,
            "product": config.product,
        }
        state.last_entry_date = today_str
        state.save()
        ledger.set_open_position(state.open_position)
        logger.info(
            "[BTST ENTRY] Bought %d %s (%s %.0fx) @ %.2f | SMA20=%.2f IBS=%.2f",
            qty,
            instrument.trading_symbol,
            config.product,
            config.leverage,
            res.fill_price,
            metrics["sma20"],
            metrics["ibs"],
        )
        return "ENTERED"

    return "IDLE"


def run_btst_loop(
    *,
    config: BtstConfig,
    client: Any,
    broker: Broker,
    stop_event: threading.Event | None = None,
    order_lock: threading.Lock | None = None,
) -> None:
    """Continuously poll and manage an MTF 4x BTST-2 position."""
    instrument = client.resolve_instrument(config.symbol)
    ledger = TradeLedger(
        log_dir=config.log_dir,
        mode=config.mode,
        symbol=f"{instrument.trading_symbol}_BTST",
        starting_capital_inr=config.capital_inr * config.capital_fraction,
    )
    safe_sym = "".join(ch for ch in instrument.trading_symbol.lower() if ch.isalnum() or ch in ("_", "-"))
    state_path = config.log_dir / f"{config.mode.lower()}_{safe_sym}_btst_state.json"
    state = BtstStateStore(state_path)

    logger.info(
        "Started %s BTST-2 Bot | Symbol=%s | Product=%s (%.1fx, %.0f%% wallet) | Entry=%s-%s | Exit=%s-%s",
        config.mode.upper(),
        instrument.scrip_code,
        config.product,
        config.leverage,
        config.capital_fraction * 100.0,
        config.entry_start.strftime("%H:%M"),
        config.entry_end.strftime("%H:%M"),
        config.exit_start.strftime("%H:%M"),
        config.exit_end.strftime("%H:%M"),
    )

    while not (stop_event and stop_event.is_set()):
        try:
            now = datetime.now(IST)
            if now.weekday() < 5:
                if order_lock is not None:
                    with order_lock:
                        step_btst_once(
                            config=config,
                            client=client,
                            broker=broker,
                            instrument=instrument,
                            ledger=ledger,
                            state=state,
                            now_ist=now,
                        )
                else:
                    step_btst_once(
                        config=config,
                        client=client,
                        broker=broker,
                        instrument=instrument,
                        ledger=ledger,
                        state=state,
                        now_ist=now,
                    )
        except Exception as exc:
            logger.exception("Error in BTST loop (%s): %s", config.symbol, exc)
        time.sleep(config.poll_interval_sec)


def step_btst_priority_once(
    *,
    primary_cfg: BtstConfig,
    fallback_cfg: BtstConfig,
    client: Any,
    broker: Broker,
    primary_inst: InstrumentInfo,
    fallback_inst: InstrumentInfo,
    ledger: TradeLedger,
    primary_state: BtstStateStore,
    fallback_state: BtstStateStore,
    now_ist: datetime | None = None,
) -> tuple[str, str]:
    """Run one priority BTST-2 cycle: ADANIPOWER 1st choice, BEL only if ADANIPOWER doesn't enter."""
    now = now_ist or datetime.now(IST)

    # 1. Handle any overnight exit on either symbol first
    act1 = "IDLE"
    act2 = "IDLE"
    if primary_state.open_position is not None:
        act1 = step_btst_once(
            config=primary_cfg,
            client=client,
            broker=broker,
            instrument=primary_inst,
            ledger=ledger,
            state=primary_state,
            now_ist=now,
        )
        return act1, "SKIPPED_PRIMARY_OPEN"

    if fallback_state.open_position is not None:
        act2 = step_btst_once(
            config=fallback_cfg,
            client=client,
            broker=broker,
            instrument=fallback_inst,
            ledger=ledger,
            state=fallback_state,
            now_ist=now,
        )
        return "SKIPPED_FALLBACK_OPEN", act2

    # 2. Both flat -> try primary (ADANIPOWER) first
    act1 = step_btst_once(
        config=primary_cfg,
        client=client,
        broker=broker,
        instrument=primary_inst,
        ledger=ledger,
        state=primary_state,
        now_ist=now,
    )
    if act1 == "ENTERED" or primary_state.open_position is not None:
        return act1, "SKIPPED_PRIMARY_WON"

    # 3. Primary did not enter -> try fallback (BEL)
    act2 = step_btst_once(
        config=fallback_cfg,
        client=client,
        broker=broker,
        instrument=fallback_inst,
        ledger=ledger,
        state=fallback_state,
        now_ist=now,
    )
    return act1, act2


def resume_open_positions(
    *,
    configs_and_states: list[tuple[BtstConfig, InstrumentInfo, BtstStateStore]],
    client: Any,
    ledger: TradeLedger,
    now_ist: datetime | None = None,
) -> None:
    """Resume persisted overnight trades on startup, or adopt open live MTF positions from broker."""
    now = now_ist or datetime.now(IST)
    today_str = now.strftime("%Y-%m-%d")
    yesterday_str = (now - timedelta(days=1)).strftime("%Y-%m-%d")

    for cfg, inst, state in configs_and_states:
        if state.open_position is not None:
            ledger.set_open_position(state.open_position)
            logger.info(
                "[RESUME] Continuing open %s trade: BUY %s %s @ %.2f (from %s)",
                cfg.mode.upper(),
                state.open_position.get("qty"),
                inst.trading_symbol,
                float(state.open_position.get("entry_price", 0.0)),
                state.open_position.get("entry_date"),
            )
            return

    if any(cfg.mode == "live" for cfg, _, _ in configs_and_states) and hasattr(client, "get_open_mtf_position"):
        for cfg, inst, state in configs_and_states:
            pos = client.get_open_mtf_position(inst.trading_symbol)
            if pos and int(pos.get("qty", 0)) > 0:
                entry_dt = yesterday_str if now.time() < cfg.entry_start else today_str
                state.open_position = {
                    "symbol": inst.trading_symbol,
                    "exchange": inst.exchange,
                    "security_id": inst.security_id,
                    "qty": int(pos["qty"]),
                    "entry_price": float(pos.get("entry_price", 0.0)),
                    "entry_date": entry_dt,
                    "entry_time_ist": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "order_id": "BROKER-SYNC",
                    "product": cfg.product,
                }
                state.save()
                ledger.set_open_position(state.open_position)
                logger.info(
                    "[RESUME-SYNC] Adopted open LIVE MTF position from broker: BUY %d %s @ %.2f",
                    state.open_position["qty"],
                    inst.trading_symbol,
                    state.open_position["entry_price"],
                )
                return


def run_btst_priority_loop(
    *,
    primary_cfg: BtstConfig,
    fallback_cfg: BtstConfig,
    client: Any,
    broker: Broker,
    stop_event: threading.Event | None = None,
) -> None:
    """Continuously run priority BTST-2: ADANIPOWER 1st choice (100%), BEL fallback (100%)."""
    primary_inst = client.resolve_instrument(primary_cfg.symbol)
    fallback_inst = client.resolve_instrument(fallback_cfg.symbol)
    ledger = TradeLedger(
        log_dir=primary_cfg.log_dir,
        mode=primary_cfg.mode,
        symbol="BTST_PRIORITY",
        starting_capital_inr=primary_cfg.capital_inr,
    )
    p_sym = "".join(ch for ch in primary_inst.trading_symbol.lower() if ch.isalnum() or ch in ("_", "-"))
    f_sym = "".join(ch for ch in fallback_inst.trading_symbol.lower() if ch.isalnum() or ch in ("_", "-"))
    primary_state = BtstStateStore(primary_cfg.log_dir / f"{primary_cfg.mode.lower()}_{p_sym}_btst_state.json")
    fallback_state = BtstStateStore(fallback_cfg.log_dir / f"{fallback_cfg.mode.lower()}_{f_sym}_btst_state.json")

    resume_open_positions(
        configs_and_states=[
            (primary_cfg, primary_inst, primary_state),
            (fallback_cfg, fallback_inst, fallback_state),
        ],
        client=client,
        ledger=ledger,
    )

    logger.info(
        "Started %s Priority BTST-2 Bot | 1st=%s, Fallback=%s | %s (%.1fx, 100%% wallet) | Entry=%s-%s | Exit=%s-%s",
        primary_cfg.mode.upper(),
        primary_inst.scrip_code,
        fallback_inst.scrip_code,
        primary_cfg.product,
        primary_cfg.leverage,
        primary_cfg.entry_start.strftime("%H:%M"),
        primary_cfg.entry_end.strftime("%H:%M"),
        primary_cfg.exit_start.strftime("%H:%M"),
        primary_cfg.exit_end.strftime("%H:%M"),
    )

    while not (stop_event and stop_event.is_set()):
        try:
            now = datetime.now(IST)
            if now.weekday() < 5:
                step_btst_priority_once(
                    primary_cfg=primary_cfg,
                    fallback_cfg=fallback_cfg,
                    client=client,
                    broker=broker,
                    primary_inst=primary_inst,
                    fallback_inst=fallback_inst,
                    ledger=ledger,
                    primary_state=primary_state,
                    fallback_state=fallback_state,
                    now_ist=now,
                )
        except Exception as exc:
            logger.exception("Error in Priority BTST loop: %s", exc)
        time.sleep(primary_cfg.poll_interval_sec)
