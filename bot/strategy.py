"""BSE 60m ORB (5m timeframe) + Supertrend(10, 3) trailing stop strategy."""

from __future__ import annotations

import logging
import signal
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

from bot.broker import Broker
from bot.config import BotConfig
from bot.indicators import Candle, SupertrendPoint, compute_supertrend
from bot.indstocks_api import IST, INDstocksClient, InstrumentInfo

logger = logging.getLogger(__name__)


@dataclass
class Position:
    """Active open position state."""

    side: str  # "LONG" or "SHORT"
    qty: int
    entry_price: float
    trailing_sl: float
    entry_ts: int


@dataclass(frozen=True)
class ORBLevels:
    """60-minute Opening Range Breakout levels."""

    high: float
    low: float
    candle_count: int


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
        candle_count=len(orb_candles),
    )


class ORBSupertrendStrategy:
    """Stateful 60m ORB + 5m Supertrend(10, 3) trailing stop strategy."""

    def __init__(
        self,
        config: BotConfig,
        instrument: InstrumentInfo,
        broker: Broker,
    ) -> None:
        self.config = config
        self.instrument = instrument
        self.broker = broker

        self.position: Position | None = None
        self.orb_levels: ORBLevels | None = None
        self.last_processed_ts: int = 0
        self.trades_today: int = 0
        self.realized_pnl: float = 0.0
        self.squared_off_today: bool = False

    def _can_enter_long(self) -> bool:
        return self.config.direction in ("BOTH", "LONG_ONLY")

    def _can_enter_short(self) -> bool:
        return self.config.product == "INTRADAY" and self.config.direction in ("BOTH", "SHORT_ONLY")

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
        self.realized_pnl += pnl
        logger.info(
            "Closed %s %s | Entry=%.2f Exit=%.2f | TradePnL=%.2f | DayPnL=%.2f | %s",
            pos.side,
            self.instrument.trading_symbol,
            pos.entry_price,
            res.fill_price,
            pnl,
            self.realized_pnl,
            reason,
        )
        self.position = None

    def _open_position(self, side: str, candle: Candle, st: SupertrendPoint) -> None:
        assert self.orb_levels is not None
        txn_type = "BUY" if side == "LONG" else "SELL"
        if side == "LONG":
            init_sl = st.supertrend if st.direction == 1 else self.orb_levels.low
        else:
            init_sl = st.supertrend if st.direction == -1 else self.orb_levels.high

        res = self.broker.execute_order(
            instrument=self.instrument,
            txn_type=txn_type,
            qty=self.config.qty,
            product=self.config.product,
            ref_price=candle.close,
            reason=f"60m ORB {side} breakout (close={candle.close:.2f})",
        )
        self.position = Position(
            side=side,
            qty=self.config.qty,
            entry_price=res.fill_price,
            trailing_sl=init_sl,
            entry_ts=candle.ts,
        )
        self.trades_today += 1
        logger.info(
            "Opened %s %s qty=%d @ %.2f | Initial Trailing SL=%.2f (ST(10,3)=%.2f dir=%d)",
            side,
            self.instrument.trading_symbol,
            self.config.qty,
            res.fill_price,
            init_sl,
            st.supertrend,
            st.direction,
        )

    def check_intrabar_sl(self, ltp: float) -> None:
        """Check live LTP against trailing SL between 5m candle closes."""
        if self.position is None:
            return
        if self.position.side == "LONG" and ltp <= self.position.trailing_sl:
            self._close_position(ltp, f"Intrabar Trailing SL hit (LTP={ltp:.2f} <= SL={self.position.trailing_sl:.2f})")
        elif self.position.side == "SHORT" and ltp >= self.position.trailing_sl:
            self._close_position(ltp, f"Intrabar Trailing SL hit (LTP={ltp:.2f} >= SL={self.position.trailing_sl:.2f})")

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
        """Process closed 5m candles, compute 60m ORB, and manage Supertrend trailing SL."""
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
            logger.info(
                "60m ORB Ready [%s] | High=%.2f | Low=%.2f | Candles=%d",
                self.instrument.trading_symbol,
                self.orb_levels.high,
                self.orb_levels.low,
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

            # 1. Manage open position & trail SL with Supertrend(10, 3)
            if self.position is not None:
                if self.position.side == "LONG":
                    if st.direction == 1 and st.supertrend > self.position.trailing_sl:
                        self.position.trailing_sl = st.supertrend
                        logger.info(
                            "Trailed LONG SL -> %.2f (5m close=%.2f, ST=%.2f)",
                            self.position.trailing_sl,
                            candle.close,
                            st.supertrend,
                        )
                    if st.direction == -1 or candle.close < self.position.trailing_sl:
                        self._close_position(
                            candle.close,
                            f"Supertrend(10,3) trailing exit (close={candle.close:.2f}, SL={self.position.trailing_sl:.2f}, ST_dir={st.direction})",
                        )
                else:  # SHORT
                    if st.direction == -1 and st.supertrend < self.position.trailing_sl:
                        self.position.trailing_sl = st.supertrend
                        logger.info(
                            "Trailed SHORT SL -> %.2f (5m close=%.2f, ST=%.2f)",
                            self.position.trailing_sl,
                            candle.close,
                            st.supertrend,
                        )
                    if st.direction == 1 or candle.close > self.position.trailing_sl:
                        self._close_position(
                            candle.close,
                            f"Supertrend(10,3) trailing exit (close={candle.close:.2f}, SL={self.position.trailing_sl:.2f}, ST_dir={st.direction})",
                        )

            # 2. Check for new 60m ORB breakout entry if flat
            if (
                self.position is None
                and not self.squared_off_today
                and self.trades_today < self.config.max_trades_per_day
            ):
                if candle.close > self.orb_levels.high and self._can_enter_long():
                    self._open_position("LONG", candle, st)
                elif candle.close < self.orb_levels.low and self._can_enter_short():
                    self._open_position("SHORT", candle, st)


def run_bot_loop(config: BotConfig, client: INDstocksClient, broker: Broker) -> None:
    """Main polling loop for Termux / VPS execution."""
    instrument = client.resolve_bse_instrument(
        config.symbol,
        explicit_security_id=config.security_id,
    )
    logger.info(
        "Resolved BSE Instrument: %s (security_id=%s, scrip_code=%s) | Mode=%s | Qty=%d | Product=%s",
        instrument.trading_symbol,
        instrument.security_id,
        instrument.scrip_code,
        config.mode.upper(),
        config.qty,
        config.product,
    )

    strategy = ORBSupertrendStrategy(config=config, instrument=instrument, broker=broker)
    running = True

    def _handle_stop(signum: int, _frame: object) -> None:
        nonlocal running
        logger.info("Received signal %d, shutting down gracefully...", signum)
        running = False

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info("Bot started. Waiting for BSE market data (09:15 - 15:30 IST)...")

    while running:
        now_ist = datetime.now(IST)
        market_open = now_ist.replace(hour=9, minute=15, second=0, microsecond=0)
        market_close = now_ist.replace(hour=15, minute=30, second=0, microsecond=0)

        if now_ist < market_open:
            wait_sec = min(60, max(1, int((market_open - now_ist).total_seconds())))
            logger.info("Pre-market (%s IST). Sleeping %ds until 09:15 IST...", now_ist.strftime("%H:%M:%S"), wait_sec)
            time.sleep(wait_sec)
            continue

        if now_ist > market_close:
            logger.info(
                "Market closed (%s IST). Trades=%d | Realized PnL=%.2f. Exiting.",
                now_ist.strftime("%H:%M:%S"),
                strategy.trades_today,
                strategy.realized_pnl,
            )
            break

        try:
            # Fetch 5 days of 5m candles for Supertrend(10, 3) warmup + today's ORB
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
            logger.error("Loop error: %s", exc)

        time.sleep(config.poll_interval_sec)

    if strategy.position is not None:
        logger.warning(
            "Bot exiting with OPEN %s position (qty=%d, entry=%.2f, trailing_sl=%.2f)!",
            strategy.position.side,
            strategy.position.qty,
            strategy.position.entry_price,
            strategy.position.trailing_sl,
        )
