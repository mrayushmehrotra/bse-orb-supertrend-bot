"""Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10, 3) tighten-only trailing strategy."""

from __future__ import annotations

import logging
import math
import signal
import threading
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

from bot.indicators import Candle, compute_supertrend
from shark_gold.broker import GoldBroker, GoldLedger, GoldTradeRecord
from shark_gold.shark_api import SharkClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GoldConfig:
    """Configuration for Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10, 3)."""

    mode: str = "paper"  # "paper" or "live"
    pair: str = "XAUUSDT"
    api_key: str = ""
    api_secret: str = ""
    equity_usdt: float = 1000.0
    risk_per_trade_pct: float = 0.5
    lot_step: float = 0.001
    min_qty: float = 0.001
    tick_size: float = 0.01
    orb_minutes: int = 30
    min_or_range: float = 0.10
    entry_cutoff_hours: float = 6.0  # 00:00 + 6h = 06:30 UTC
    supertrend_period: int = 10
    supertrend_multiplier: float = 3.0
    poll_interval_sec: int = 5
    log_dir: Path = Path("logs")


@dataclass
class GoldPosition:
    """Active XAUUSDT position state."""

    trade_id: str
    side: str  # "LONG" or "SHORT"
    qty: float
    entry_price: float
    entry_time_utc: str
    initial_sl: float
    current_sl: float
    sl_order_id: str | None
    entry_ts: int


@dataclass(frozen=True)
class GoldORB:
    """30m Asia Open Range (00:00 - 00:30 UTC)."""

    session_date: date
    high: float
    low: float
    candle_count: int

    @property
    def width(self) -> float:
        return self.high - self.low


def compute_asia_orb(candles: Sequence[Candle], session_date: date, orb_minutes: int = 30) -> GoldORB | None:
    """Compute ORB High/Low from 5m candles in [00:00, 00:00 + orb_minutes) UTC."""
    orb_start = datetime(session_date.year, session_date.month, session_date.day, 0, 0, 0, tzinfo=timezone.utc)
    orb_end = orb_start + timedelta(minutes=orb_minutes)
    start_ts = int(orb_start.timestamp())
    end_ts = int(orb_end.timestamp())

    orb_candles = [c for c in candles if start_ts <= c.ts < end_ts]
    if not orb_candles:
        return None
    return GoldORB(
        session_date=session_date,
        high=max(c.high for c in orb_candles),
        low=min(c.low for c in orb_candles),
        candle_count=len(orb_candles),
    )


class AsiaGoldORBStrategy:
    """Exact Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10, 3) tighten_only strategy."""

    def __init__(
        self,
        config: GoldConfig,
        broker: GoldBroker,
        ledger: GoldLedger | None = None,
    ) -> None:
        self.config = config
        self.broker = broker
        self.ledger = ledger or GoldLedger(
            log_dir=config.log_dir,
            mode=config.mode,
            starting_equity_usdt=config.equity_usdt,
        )

        self.current_session_date: date | None = None
        self.orb: GoldORB | None = None
        self.session_skipped: bool = False
        self.trades_this_session: int = 0
        self.position: GoldPosition | None = None
        self.last_processed_ts: int = 0

    def _reset_session(self, session_date: date) -> None:
        self.current_session_date = session_date
        self.orb = None
        self.session_skipped = False
        self.trades_this_session = 0
        logger.info("=== New UTC Session: %s (%s) ===", session_date.isoformat(), self.config.pair)

    def calculate_risk_qty(self, entry_price: float, initial_sl: float) -> float:
        """qty = (equity * risk_pct) / |entry_price - initial_sl|, rounded to lot_step."""
        one_r = abs(entry_price - initial_sl)
        if one_r <= 0:
            return self.config.min_qty
        risk_amount = self.ledger.current_equity_usdt * (self.config.risk_per_trade_pct / 100.0)
        raw_qty = risk_amount / one_r
        step = self.config.lot_step
        rounded = math.floor(raw_qty / step) * step
        precision = max(0, len(f"{step:.10f}".rstrip("0").split(".")[1]) if "." in f"{step:.10f}".rstrip("0") else 0)
        return max(self.config.min_qty, round(rounded, precision))

    def _close_paper_sl(self, exit_price: float, exit_dt: datetime, reason: str) -> None:
        if self.position is None:
            return
        pos = self.position
        one_r = abs(pos.entry_price - pos.initial_sl)
        pnl_per_unit = (
            (exit_price - pos.entry_price)
            if pos.side == "LONG"
            else (pos.entry_price - exit_price)
        )
        pnl_usdt = pnl_per_unit * pos.qty
        r_mult = (pnl_per_unit / one_r) if one_r > 0 else 0.0

        rec = GoldTradeRecord(
            trade_id=pos.trade_id,
            mode=self.config.mode.upper(),
            symbol=self.config.pair,
            side=pos.side,
            qty=pos.qty,
            entry_price=round(pos.entry_price, 2),
            entry_time_utc=pos.entry_time_utc,
            initial_sl=round(pos.initial_sl, 2),
            exit_price=round(exit_price, 2),
            exit_time_utc=exit_dt.strftime("%Y-%m-%d %H:%M:%S"),
            pnl_usdt=round(pnl_usdt, 4),
            r_multiple=round(r_mult, 2),
            exit_reason=reason,
        )
        self.ledger.record_trade(rec)
        logger.info(
            "TRADE CLOSED [%s] %s %s qty=%.4f | Entry=%.2f Exit=%.2f | PnL=%.2f USDT (%.2fR) | Equity=%.2f USDT | %s",
            self.config.mode.upper(),
            pos.side,
            self.config.pair,
            pos.qty,
            pos.entry_price,
            exit_price,
            pnl_usdt,
            r_mult,
            self.ledger.current_equity_usdt,
            reason,
        )
        self.position = None

    def _sync_open_ledger(self, mark_price: float) -> None:
        if self.position is None:
            self.ledger.set_open_position(None)
            return
        pos = self.position
        unrealized = (
            (mark_price - pos.entry_price) * pos.qty
            if pos.side == "LONG"
            else (pos.entry_price - mark_price) * pos.qty
        )
        self.ledger.set_open_position(
            {
                "trade_id": pos.trade_id,
                "side": pos.side,
                "qty": pos.qty,
                "entry_price": round(pos.entry_price, 2),
                "initial_sl": round(pos.initial_sl, 2),
                "current_sl": round(pos.current_sl, 2),
                "sl_order_id": pos.sl_order_id,
                "last_price": round(mark_price, 2),
                "unrealized_pnl_usdt": round(unrealized, 4),
            }
        )

    def _open_trade(self, side: str, candle: Candle) -> None:
        assert self.orb is not None
        initial_sl = self.orb.low if side == "LONG" else self.orb.high
        qty = self.calculate_risk_qty(candle.close, initial_sl)
        fill_price, sl_order_id = self.broker.open_position(
            pair=self.config.pair,
            side=side,
            qty=qty,
            ref_price=candle.close,
            stop_loss=initial_sl,
        )
        trade_id = f"XAU-{uuid.uuid4().hex[:8].upper()}"
        entry_time_utc = datetime.fromtimestamp(candle.ts + 300, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        self.position = GoldPosition(
            trade_id=trade_id,
            side=side,
            qty=qty,
            entry_price=fill_price,
            entry_time_utc=entry_time_utc,
            initial_sl=initial_sl,
            current_sl=initial_sl,
            sl_order_id=sl_order_id,
            entry_ts=candle.ts,
        )
        self.trades_this_session += 1
        self._sync_open_ledger(fill_price)

    def on_candles(self, candles: Sequence[Candle], now_utc: datetime) -> None:
        """Process closed 5m candles in UTC."""
        tf_sec = 300
        now_ts = int(now_utc.timestamp())
        closed_candles = [c for c in candles if (c.ts + tf_sec) <= now_ts]
        if not closed_candles:
            return

        session_date = now_utc.date()
        if self.current_session_date != session_date and self.position is None:
            self._reset_session(session_date)

        st_points = compute_supertrend(
            closed_candles,
            period=self.config.supertrend_period,
            multiplier=self.config.supertrend_multiplier,
        )

        # Evaluate newly closed 5m candles in chronological order
        for idx, candle in enumerate(closed_candles):
            if candle.ts <= self.last_processed_ts:
                continue
            self.last_processed_ts = candle.ts
            st = st_points[idx]
            candle_close_dt = datetime.fromtimestamp(candle.ts + tf_sec, tz=timezone.utc)

            # 1. If in an open trade, check SL hit (simulated in paper mode) and tighten_only Supertrend SL
            if self.position is not None:
                if self.config.mode == "paper":
                    if self.position.side == "LONG" and candle.low <= self.position.current_sl:
                        self._close_paper_sl(
                            self.position.current_sl,
                            candle_close_dt,
                            f"Paper SL hit (low={candle.low:.2f} <= SL={self.position.current_sl:.2f})",
                        )
                        continue
                    if self.position.side == "SHORT" and candle.high >= self.position.current_sl:
                        self._close_paper_sl(
                            self.position.current_sl,
                            candle_close_dt,
                            f"Paper SL hit (high={candle.high:.2f} >= SL={self.position.current_sl:.2f})",
                        )
                        continue

                # tighten_only Supertrend(10, 3) SL update — NEVER market-close on ST flip
                if st is not None:
                    if self.position.side == "LONG" and st.direction == 1:
                        candidate_sl = round(min(st.supertrend, candle.close - self.config.tick_size), 2)
                        if candidate_sl > self.position.current_sl:
                            self.position.sl_order_id = self.broker.update_stop_loss(
                                pair=self.config.pair,
                                position_side="LONG",
                                qty=self.position.qty,
                                old_sl_order_id=self.position.sl_order_id,
                                new_sl=candidate_sl,
                            )
                            self.position.current_sl = candidate_sl
                    elif self.position.side == "SHORT" and st.direction == -1:
                        candidate_sl = round(max(st.supertrend, candle.close + self.config.tick_size), 2)
                        if candidate_sl < self.position.current_sl:
                            self.position.sl_order_id = self.broker.update_stop_loss(
                                pair=self.config.pair,
                                position_side="SHORT",
                                qty=self.position.qty,
                                old_sl_order_id=self.position.sl_order_id,
                                new_sl=candidate_sl,
                            )
                            self.position.current_sl = candidate_sl

                self._sync_open_ledger(candle.close)
                continue

            # 2. Ensure 30m ORB (00:00 - 00:30 UTC) is computed once 00:30 UTC has passed
            orb_start_dt = datetime(
                session_date.year, session_date.month, session_date.day, 0, 0, 0, tzinfo=timezone.utc
            )
            orb_end_dt = orb_start_dt + timedelta(minutes=self.config.orb_minutes)
            cutoff_dt = orb_end_dt + timedelta(hours=self.config.entry_cutoff_hours)

            if candle_close_dt < orb_end_dt:
                continue

            if self.orb is None:
                self.orb = compute_asia_orb(closed_candles, session_date=session_date, orb_minutes=self.config.orb_minutes)
                if self.orb is None:
                    continue
                if self.orb.width < self.config.min_or_range:
                    self.session_skipped = True
                    logger.info(
                        "Session %s skipped: OR range %.2f < min %.2f",
                        session_date,
                        self.orb.width,
                        self.config.min_or_range,
                    )
                else:
                    logger.info(
                        "30m Asia ORB Ready [%s] | High=%.2f | Low=%.2f | Width=%.2f | Cutoff=%s UTC",
                        self.config.pair,
                        self.orb.high,
                        self.orb.low,
                        self.orb.width,
                        cutoff_dt.strftime("%H:%M"),
                    )

            # 3. Check entry signal on closed 5m candle within [00:30, cutoff) UTC
            if (
                not self.session_skipped
                and self.trades_this_session == 0
                and candle.ts >= int(orb_end_dt.timestamp())
                and candle_close_dt <= cutoff_dt
            ):
                if candle.close > self.orb.high:
                    self._open_trade("LONG", candle)
                elif candle.close < self.orb.low:
                    self._open_trade("SHORT", candle)


def run_gold_bot(config: GoldConfig, client: SharkClient, broker: GoldBroker) -> None:
    """Main UTC polling loop for XAUUSDT Asia Gold ORB bot."""
    strategy = AsiaGoldORBStrategy(config=config, broker=broker)
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, shutting down XAUUSDT bot...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info(
        "XAUUSDT Bot started | Mode=%s | Equity=%.2f USDT | Risk=%.2f%% | 30m ORB (00:00-00:30 UTC) + 5m ST(10,3) tighten_only",
        config.mode.upper(),
        strategy.ledger.current_equity_usdt,
        config.risk_per_trade_pct,
    )

    while not stop_event.is_set():
        try:
            candles = client.get_klines(pair=config.pair, interval="5m", limit=250)
            if candles:
                strategy.on_candles(candles, datetime.now(timezone.utc))
        except Exception as exc:
            logger.error("XAUUSDT loop error: %s", exc)
        stop_event.wait(config.poll_interval_sec)
