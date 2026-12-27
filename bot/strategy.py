"""ORB (5m timeframe) + Supertrend(10, 3) trailing stop strategy with cutoff & OR% filters."""

from __future__ import annotations

import logging
import signal
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Sequence

from bot.broker import Broker, CompletedTrade, TradeLedger
from bot.config import BotConfig
from bot.indicators import Candle, SupertrendPoint, compute_supertrend
from bot.indstocks_api import IST, InstrumentInfo

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """Active open position state."""

    trade_id: str
    side: str  # "LONG" or "SHORT"
    qty: int
    entry_price: float
    entry_time_ist: str
    trailing_sl: float
    entry_ts: int
    target_price: float | None = None


@dataclass(frozen=True)
class ORBLevels:
    """Opening Range Breakout levels."""

    high: float
    low: float
    open_price: float
    candle_count: int

    @property
    def range_pct(self) -> float:
        """OR_PCT = (OR_HIGH - OR_LOW) / Open_09:15 * 100."""
        denom = self.open_price if self.open_price > 0 else self.low
        return ((self.high - self.low) / denom) * 100.0 if denom > 0 else 0.0


def compute_orb_levels(
    candles: Sequence[Candle],
    session_date: datetime,
    orb_minutes: int = 60,
) -> ORBLevels | None:
    """Compute ORB High/Low from 5m candles in [09:15, 09:15 + orb_minutes) IST."""
    orb_start = session_date.replace(hour=9, minute=15, second=0, microsecond=0)
    orb_end = orb_start + timedelta(minutes=orb_minutes)
    start_ts = int(orb_start.timestamp())
    end_ts = int(orb_end.timestamp())

    orb_candles = [c for c in candles if start_ts <= c.ts < end_ts]
    if not orb_candles:
        return None

    return ORBLevels(
        high=max(c.high for c in orb_candles),
        low=min(c.low for c in orb_candles),
        open_price=orb_candles[0].open,
        candle_count=len(orb_candles),
    )


class ORBSupertrendStrategy:
    """Stateful ORB + 5m Supertrend(10, 3) trailing stop strategy."""

    def __init__(
        self,
        config: BotConfig,
        instrument: InstrumentInfo,
        broker: Broker,
        ledger: TradeLedger | None = None,
        balance_fetcher: Callable[[], float | None] | None = None,
    ) -> None:
        self.config = config
        self.instrument = instrument
        self.broker = broker
        self.balance_fetcher = balance_fetcher
        self.ledger = ledger or TradeLedger(
            log_dir=config.log_dir,
            mode=config.mode,
            symbol=config.symbol,
            starting_capital_inr=config.capital_inr,
        )

        self.position: Position | None = None
        self.orb_levels: ORBLevels | None = None
        self.orb_filtered_out: bool = False
        self.last_processed_ts: int = 0
        self.trades_today: int = 0
        self.realized_pnl: float = 0.0
        self.squared_off_today: bool = False

    def _can_enter_long(self) -> bool:
        return self.config.direction in ("BOTH", "LONG_ONLY")

    def _can_enter_short(self) -> bool:
        return self.config.product == "INTRADAY" and self.config.direction in ("BOTH", "SHORT_ONLY")

    def _is_before_entry_cutoff(self, candle_ts: int, session_date: datetime) -> bool:
        if not self.config.entry_cutoff_time:
            return True
        hh, mm = (int(x) for x in self.config.entry_cutoff_time.split(":"))
        cutoff_dt = session_date.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return candle_ts < int(cutoff_dt.timestamp())

    def _calculate_order_qty(self, ref_price: float, initial_sl: float | None = None) -> int:
        if self.config.qty is not None and self.config.qty > 0:
            return self.config.qty
        available_capital = max(0.0, self.ledger.current_capital_inr)
        if self.balance_fetcher is not None:
            try:
                live_funds = self.balance_fetcher()
                if live_funds is not None and live_funds >= 0:
                    available_capital = live_funds
            except Exception as exc:
                logger.debug("[%s] Balance fetch fallback to ledger capital: %s", self.instrument.trading_symbol, exc)

        buying_power = available_capital * max(1.0, self.config.leverage)
        if ref_price <= 0:
            return 0
        max_afford_qty = int(buying_power // ref_price)
        if max_afford_qty < 1:
            logger.warning(
                "[%s] Insufficient buying power INR %.2f (Wallet INR %.2f x %gx) for 1 share @ %.2f; skipping trade.",
                self.instrument.trading_symbol,
                buying_power,
                available_capital,
                self.config.leverage,
                ref_price,
            )
            return 0

        if self.config.max_risk_pct is not None and initial_sl is not None:
            risk_per_share = abs(ref_price - initial_sl)
            if risk_per_share > 0:
                risk_cap_qty = max(1, int((available_capital * (self.config.max_risk_pct / 100.0)) // risk_per_share))
                return min(max_afford_qty, risk_cap_qty)

        return max_afford_qty

    def _sync_open_position_ledger(self, ltp: float | None = None) -> None:
        if self.position is None:
            self.ledger.set_open_position(None)
            return
        pos = self.position
        mark_price = ltp if ltp is not None else pos.entry_price
        unrealized = (
            (mark_price - pos.entry_price) * pos.qty
            if pos.side == "LONG"
            else (pos.entry_price - mark_price) * pos.qty
        )
        self.ledger.set_open_position(
            {
                "trade_id": pos.trade_id,
                "symbol": self.instrument.trading_symbol,
                "exchange": self.instrument.exchange,
                "side": pos.side,
                "qty": pos.qty,
                "entry_price": round(pos.entry_price, 2),
                "entry_time_ist": pos.entry_time_ist,
                "trailing_sl": round(pos.trailing_sl, 2),
                "last_price": round(mark_price, 2),
                "unrealized_pnl": round(unrealized, 2),
            }
        )

    def _close_position(self, price: float, reason: str) -> None:
        if self.position is None:
            return
        pos = self.position
        exit_txn = "SELL" if pos.side == "LONG" else "BUY"
        res = self.broker.execute_order(
            instrument=self.instrument,
            txn_type=exit_txn,
            qty=pos.qty,
            product=self.config.product,
            ref_price=price,
            reason=reason,
        )
        pnl = (
            (res.fill_price - pos.entry_price) * pos.qty
            if pos.side == "LONG"
            else (pos.entry_price - res.fill_price) * pos.qty
        )
        capital_used = (pos.entry_price * pos.qty) / max(1.0, self.config.leverage)
        pnl_pct = (pnl / capital_used) * 100.0 if capital_used > 0 else 0.0
        self.realized_pnl += pnl

        completed = CompletedTrade(
            trade_id=pos.trade_id,
            mode=self.config.mode.upper(),
            symbol=self.instrument.trading_symbol,
            exchange=self.instrument.exchange,
            side=pos.side,
            qty=pos.qty,
            entry_price=round(pos.entry_price, 2),
            entry_time_ist=pos.entry_time_ist,
            exit_price=round(res.fill_price, 2),
            exit_time_ist=res.timestamp_ist,
            capital_used=round(capital_used, 2),
            pnl=round(pnl, 2),
            pnl_pct=round(pnl_pct, 2),
            exit_reason=reason,
        )
        self.ledger.record_completed_trade(completed)
        logger.info(
            "TRADE COMPLETED [%s] | %s %s qty=%d | Entry=%.2f -> Exit=%.2f | "
            "TradePnL=INR %.2f (%.2f%% on margin) | Account Capital=INR %.2f | Saved to %s",
            self.config.mode.upper(),
            pos.side,
            self.instrument.trading_symbol,
            pos.qty,
            pos.entry_price,
            res.fill_price,
            pnl,
            pnl_pct,
            self.ledger.current_capital_inr,
            self.ledger.json_path,
        )
        self.position = None

    def _open_position(self, side: str, candle: Candle, st: SupertrendPoint) -> None:
        assert self.orb_levels is not None
        txn_type = "BUY" if side == "LONG" else "SELL"
        orb_mid = (self.orb_levels.high + self.orb_levels.low) / 2.0
        if self.config.initial_sl_mode == "or_boundary":
            init_sl = self.orb_levels.low if side == "LONG" else self.orb_levels.high
        elif self.config.initial_sl_mode == "or_midpoint":
            init_sl = orb_mid
        elif side == "LONG":
            init_sl = st.supertrend if st.direction == 1 else self.orb_levels.low
        else:
            init_sl = st.supertrend if st.direction == -1 else self.orb_levels.high

        qty = self._calculate_order_qty(candle.close, init_sl)
        if qty < 1:
            return

        res = self.broker.execute_order(
            instrument=self.instrument,
            txn_type=txn_type,
            qty=qty,
            product=self.config.product,
            ref_price=candle.close,
            reason=f"{self.config.orb_minutes}m ORB {side} breakout (close={candle.close:.2f})",
        )
        risk = abs(res.fill_price - init_sl)
        target_price: float | None = None
        if self.config.rr_target is not None and risk > 0:
            target_price = (
                res.fill_price + self.config.rr_target * risk
                if side == "LONG"
                else res.fill_price - self.config.rr_target * risk
            )

        trade_id = f"TRD-{uuid.uuid4().hex[:8].upper()}"
        self.position = Position(
            trade_id=trade_id,
            side=side,
            qty=qty,
            entry_price=res.fill_price,
            entry_time_ist=res.timestamp_ist,
            trailing_sl=init_sl,
            entry_ts=candle.ts,
            target_price=target_price,
        )
        self.trades_today += 1
        self._sync_open_position_ledger(res.fill_price)
        margin_used = (res.fill_price * qty) / max(1.0, self.config.leverage)
        logger.info(
            "Opened %s %s:%s qty=%d (Margin=INR %.2f, %gx) @ %.2f | SL=%.2f | TP=%s",
            side,
            self.instrument.exchange,
            self.instrument.trading_symbol,
            qty,
            margin_used,
            self.config.leverage,
            res.fill_price,
            init_sl,
            f"{target_price:.2f}" if target_price is not None else "Supertrend Trail",
        )

    def check_intrabar_sl(self, ltp: float) -> None:
        """Check live LTP against SL and fixed R:R Target between 5m candle closes."""
        if self.position is None:
            return
        pos = self.position
        if pos.side == "LONG":
            if ltp <= pos.trailing_sl:
                self._close_position(ltp, f"Intrabar SL hit (LTP={ltp:.2f} <= SL={pos.trailing_sl:.2f})")
            elif pos.target_price is not None and ltp >= pos.target_price:
                self._close_position(ltp, f"Intrabar 1:{self.config.rr_target:g} TP hit (LTP={ltp:.2f} >= TP={pos.target_price:.2f})")
            else:
                self._sync_open_position_ledger(ltp)
        else:
            if ltp >= pos.trailing_sl:
                self._close_position(ltp, f"Intrabar SL hit (LTP={ltp:.2f} >= SL={pos.trailing_sl:.2f})")
            elif pos.target_price is not None and ltp <= pos.target_price:
                self._close_position(ltp, f"Intrabar 1:{self.config.rr_target:g} TP hit (LTP={ltp:.2f} <= TP={pos.target_price:.2f})")
            else:
                self._sync_open_position_ledger(ltp)

    def check_square_off(self, now_ist: datetime, ref_price: float) -> bool:
        """Square off open intraday position at configured square_off_time."""
        if self.squared_off_today:
            return True
        hh, mm = (int(x) for x in self.config.square_off_time.split(":"))
        sq_dt = now_ist.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if now_ist >= sq_dt:
            if self.position is not None:
                self._close_position(ref_price, f"Intraday square-off ({self.config.square_off_time} IST)")
            self.squared_off_today = True
            return True
        return False

    def on_candles(self, candles: Sequence[Candle], now_ist: datetime) -> None:
        """Process closed 5m candles, compute ORB, apply OR%/cutoff filters, and trail Supertrend."""
        tf_sec = self.config.timeframe_minutes * 60
        now_ts = int(now_ist.timestamp())
        closed_candles = [c for c in candles if (c.ts + tf_sec) <= now_ts]
        if not closed_candles:
            return

        orb_end_dt = now_ist.replace(hour=9, minute=15, second=0, microsecond=0) + timedelta(
            minutes=self.config.orb_minutes
        )
        if now_ist < orb_end_dt:
            return

        if self.orb_levels is None:
            self.orb_levels = compute_orb_levels(
                closed_candles,
                session_date=now_ist,
                orb_minutes=self.config.orb_minutes,
            )
            if self.orb_levels is None:
                return

            or_pct = self.orb_levels.range_pct
            if or_pct < self.config.min_or_pct or (
                self.config.max_or_pct is not None and or_pct > self.config.max_or_pct
            ):
                self.orb_filtered_out = True
                logger.info(
                    "%dm ORB Filtered Out [%s:%s] | High=%.2f Low=%.2f (OR%%=%.2f%% outside [%.2f%%, %s])",
                    self.config.orb_minutes,
                    self.instrument.exchange,
                    self.instrument.trading_symbol,
                    self.orb_levels.high,
                    self.orb_levels.low,
                    or_pct,
                    self.config.min_or_pct,
                    f"{self.config.max_or_pct:.2f}%" if self.config.max_or_pct is not None else "inf",
                )
            else:
                logger.info(
                    "%dm ORB Ready [%s:%s] | High=%.2f | Low=%.2f | OR%%=%.2f%% | Candles=%d",
                    self.config.orb_minutes,
                    self.instrument.exchange,
                    self.instrument.trading_symbol,
                    self.orb_levels.high,
                    self.orb_levels.low,
                    or_pct,
                    self.orb_levels.candle_count,
                )

        st_points = compute_supertrend(
            closed_candles,
            period=self.config.supertrend_period,
            multiplier=self.config.supertrend_multiplier,
        )

        orb_end_ts = int(orb_end_dt.timestamp())
        for idx, candle in enumerate(closed_candles):
            if candle.ts < orb_end_ts or candle.ts <= self.last_processed_ts:
                continue

            self.last_processed_ts = candle.ts
            st = st_points[idx]
            if st is None:
                continue

            # 1. Manage open position (Fixed R:R intrabar SL/TP OR Supertrend trail)
            if self.position is not None:
                if self.config.rr_target is not None and self.position.target_price is not None:
                    if self.position.side == "LONG":
                        if candle.low <= self.position.trailing_sl:
                            self._close_position(self.position.trailing_sl, "SL hit (intrabar low)")
                        elif candle.high >= self.position.target_price:
                            self._close_position(self.position.target_price, f"Fixed 1:{self.config.rr_target:g} TP hit (intrabar high)")
                    else:
                        if candle.high >= self.position.trailing_sl:
                            self._close_position(self.position.trailing_sl, "SL hit (intrabar high)")
                        elif candle.low <= self.position.target_price:
                            self._close_position(self.position.target_price, f"Fixed 1:{self.config.rr_target:g} TP hit (intrabar low)")
                elif self.position.side == "LONG":
                    if st.direction == 1 and st.supertrend > self.position.trailing_sl:
                        self.position.trailing_sl = st.supertrend
                        self._sync_open_position_ledger(candle.close)
                        logger.info(
                            "[%s] Trailed LONG SL -> %.2f (5m close=%.2f, ST=%.2f)",
                            self.instrument.trading_symbol,
                            self.position.trailing_sl,
                            candle.close,
                            st.supertrend,
                        )
                    st_flip_exit = (
                        st.direction == -1
                        if self.config.initial_sl_mode != "or_midpoint"
                        else (st.direction == -1 and st.supertrend >= self.position.trailing_sl)
                    )
                    if st_flip_exit or candle.close < self.position.trailing_sl:
                        self._close_position(
                            candle.close,
                            f"Supertrend(10,3) trailing exit (close={candle.close:.2f}, SL={self.position.trailing_sl:.2f}, ST_dir={st.direction})",
                        )
                else:  # SHORT
                    if st.direction == -1 and st.supertrend < self.position.trailing_sl:
                        self.position.trailing_sl = st.supertrend
                        self._sync_open_position_ledger(candle.close)
                        logger.info(
                            "[%s] Trailed SHORT SL -> %.2f (5m close=%.2f, ST=%.2f)",
                            self.instrument.trading_symbol,
                            self.position.trailing_sl,
                            candle.close,
                            st.supertrend,
                        )
                    st_flip_exit = (
                        st.direction == 1
                        if self.config.initial_sl_mode != "or_midpoint"
                        else (st.direction == 1 and st.supertrend <= self.position.trailing_sl)
                    )
                    if st_flip_exit or candle.close > self.position.trailing_sl:
                        self._close_position(
                            candle.close,
                            f"Supertrend(10,3) trailing exit (close={candle.close:.2f}, SL={self.position.trailing_sl:.2f}, ST_dir={st.direction})",
                        )

            # 2. Check for new ORB breakout entry if flat and filters pass
            if (
                self.position is None
                and not self.orb_filtered_out
                and not self.squared_off_today
                and self.trades_today < self.config.max_trades_per_day
                and self._is_before_entry_cutoff(candle.ts, now_ist)
            ):
                if candle.close > self.orb_levels.high and self._can_enter_long():
                    self._open_position("LONG", candle, st)
                elif candle.close < self.orb_levels.low and self._can_enter_short():
                    self._open_position("SHORT", candle, st)


def run_bot_loop(
    config: BotConfig,
    client: Any,
    broker: Broker,
    stop_event: threading.Event | None = None,
) -> None:
    """Main polling loop for Termux / VPS execution (thread-safe via stop_event)."""
    instrument = client.resolve_instrument(
        config.symbol,
        explicit_security_id=config.security_id,
    )
    live_funds = None
    if hasattr(client, "get_available_funds"):
        try:
            live_funds = client.get_available_funds()
        except Exception:
            live_funds = None

    ledger = TradeLedger(
        log_dir=config.log_dir,
        mode=config.mode,
        symbol=config.symbol,
        starting_capital_inr=live_funds if (live_funds is not None and live_funds > 0) else config.capital_inr,
    )
    logger.info(
        "[%s:%s] Mode=%s | %dm ORB | Cutoff=%s | MaxOR%%=%s | Wallet=INR %.2f (%gx) | Product=%s",
        instrument.exchange,
        instrument.trading_symbol,
        config.mode.upper(),
        config.orb_minutes,
        config.entry_cutoff_time or "None",
        f"{config.max_or_pct:.2f}%" if config.max_or_pct is not None else "None",
        live_funds if live_funds is not None else ledger.current_capital_inr,
        config.leverage,
        config.product,
    )

    strategy = ORBSupertrendStrategy(
        config=config,
        instrument=instrument,
        broker=broker,
        ledger=ledger,
        balance_fetcher=getattr(client, "get_available_funds", None),
    )

    if stop_event is None:
        stop_event = threading.Event()
        if threading.current_thread() is threading.main_thread():
            def _handle_stop(signum: int, _frame: object) -> None:
                logger.info("Received signal %d, shutting down gracefully...", signum)
                stop_event.set()

            signal.signal(signal.SIGINT, _handle_stop)
            signal.signal(signal.SIGTERM, _handle_stop)

    logger.info("[%s] Bot started. Waiting for market data (09:15 - 15:30 IST)...", instrument.trading_symbol)

    while not stop_event.is_set():
        now_ist = datetime.now(IST)
        market_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        market_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)

        if now_ist < market_open:
            wait_sec = min(60, max(1, int((market_open - now_ist).total_seconds())))
            logger.info(
                "[%s] Pre-market (%s IST). Sleeping %ds until 09:15 IST...",
                instrument.trading_symbol,
                now_ist.strftime("%H:%M:%S"),
                wait_sec,
            )
            stop_event.wait(wait_sec)
            continue

        if now_ist > market_close:
            logger.info(
                "[%s] Market closed (%s IST). Session Trades=%d | Session PnL=INR %.2f | Ledger=%s",
                instrument.trading_symbol,
                now_ist.strftime("%H:%M:%S"),
                strategy.trades_today,
                strategy.realized_pnl,
                ledger.json_path,
            )
            break

        try:
            start_dt = (now_ist - timedelta(days=5)).replace(hour=9, minute=0, second=0, microsecond=0)
            candles = client.get_historical_candles(
                scrip_code=instrument.scrip_code,
                interval=f"{config.timeframe_minutes}minute",
                start_ms=int(start_dt.timestamp() * 1000),
                end_ms=int((now_ist + timedelta(minutes=1)).timestamp() * 1000),
            )

            if candles:
                latest_price = candles[-1].close
                try:
                    latest_price = client.get_ltp(instrument.scrip_code)
                except Exception:
                    pass

                if strategy.position is not None:
                    strategy.check_intrabar_sl(latest_price)

                if not strategy.check_square_off(now_ist, latest_price):
                    strategy.on_candles(candles, now_ist)

        except Exception as exc:
            logger.error("[%s] Loop error: %s", instrument.trading_symbol, exc)

        stop_event.wait(config.poll_interval_sec)

    if strategy.position is not None:
        logger.warning(
            "[%s] Bot exiting with OPEN %s position (qty=%d, entry=%.2f, trailing_sl=%.2f)!",
            instrument.trading_symbol,
            strategy.position.side,
            strategy.position.qty,
            strategy.position.entry_price,
            strategy.position.trailing_sl,
        )
