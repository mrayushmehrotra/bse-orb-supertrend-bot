"""NY Opening Range Breakout (30m / 60m) + 1:1 R strategy for Shark Exchange US Stock Perps."""

from __future__ import annotations

import logging
import math
import signal
import threading
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Callable, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from bot.indicators import Candle
from shark_us.broker import USBroker, USStockLedger, USTradeRecord
from shark_us.shark_api import SharkClient


def _get_ny_tz() -> tzinfo:
    try:
        return ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=-5))


NY_TZ = _get_ny_tz()
logger = logging.getLogger(__name__)

DEFAULT_US_PAIRS = (
    "NVDAUSDT",
    "AMDUSDT",
    "GOOGLUSDT",
    "AMZNUSDT",
    "TSLAUSDT",
)


@dataclass(frozen=True)
class USStockConfig:
    """Configuration for NY ORB 1:1 R US Stock Perpetuals bot."""

    mode: str = "paper"  # "paper" or "live"
    pairs: tuple[str, ...] = DEFAULT_US_PAIRS
    api_key: str = ""
    api_secret: str = ""
    ny_open_time: str = "09:30"  # "09:30" EST = 20:00 IST (8:00 PM IST)
    orb_minutes_list: tuple[int, ...] = (30, 60)  # Trade BOTH 30m (8:00-8:30 PM IST) and 60m (8:00-9:00 PM IST)
    rr_ratio: float = 1.0  # 1:1 R
    margin_usdt_per_trade: float = 2.0  # ~200 INR per trade (for 1,000 INR wallet across 5 pairs)
    leverage: float = 10.0  # 10x leverage -> ~20 USDT (~2,000 INR) notional
    lot_step: float = 0.01  # Shark US stocks quantityPrecision=2
    min_qty: float = 0.01
    margin_asset: str = "INR"
    max_open_positions: int = 5
    entry_cutoff_hours: float = 6.0
    max_entry_lag_sec: int = 600  # Only enter within 10 min of breakout candle close (never 30m/1h late)
    poll_interval_sec: int = 5
    log_dir: Path = field(default_factory=lambda: Path("logs"))


@dataclass
class USPosition:
    """Active US stock perp position."""

    trade_id: str
    pair: str
    side: str
    qty: float
    entry_price: float
    entry_time_ny: str
    sl_price: float
    tp_price: float
    entry_ts: int


class NYORBStockStrategy:
    """Single-pair NY ORB (30m / 60m) + 1:1 R fixed TP/SL strategy."""

    def __init__(
        self,
        pair: str,
        orb_minutes: int,
        config: USStockConfig,
        broker: USBroker,
        ledger: USStockLedger,
        *,
        session_tz: tzinfo = NY_TZ,
        open_time: str | None = None,
        session_tag: str = "NY",
        can_open_fn: Callable[[str], bool] | None = None,
    ) -> None:
        self.pair = pair
        self.orb_minutes = orb_minutes
        self.session_tz = session_tz
        self.open_time = open_time or config.ny_open_time
        self.session_tag = session_tag
        self.can_open_fn = can_open_fn
        self.ledger_key = f"{pair}_{session_tag}_{orb_minutes}m"
        self.config = config
        self.broker = broker
        self.ledger = ledger

        self.session_date: date | None = None
        self.orb_high: float | None = None
        self.orb_low: float | None = None
        self.trades_today: int = 0
        self.position: USPosition | None = None
        self.last_processed_ts: int = 0

    def _calculate_qty(self, price: float) -> float:
        notional = self.config.margin_usdt_per_trade * self.config.leverage
        if price <= 0:
            return self.config.min_qty
        raw = notional / price
        step = self.config.lot_step
        rounded = math.floor(raw / step) * step
        return max(self.config.min_qty, round(rounded, 4))

    def _close_trade(self, exit_price: float, exit_dt: datetime, reason: str, r_mult: float) -> None:
        if self.position is None:
            return
        pos = self.position
        actual_exit = self.broker.close_position(
            pair=self.pair,
            position_side=pos.side,
            qty=pos.qty,
            ref_price=exit_price,
            reason=reason,
        )
        pnl = (
            (actual_exit - pos.entry_price) * pos.qty
            if pos.side == "LONG"
            else (pos.entry_price - actual_exit) * pos.qty
        )
        rec = USTradeRecord(
            trade_id=pos.trade_id,
            mode=self.config.mode.upper(),
            pair=self.pair,
            side=pos.side,
            qty=pos.qty,
            entry_price=round(pos.entry_price, 2),
            entry_time_ny=pos.entry_time_ny,
            sl_price=round(pos.sl_price, 2),
            tp_price=round(pos.tp_price, 2),
            exit_price=round(exit_price, 2),
            exit_time_ny=exit_dt.strftime("%Y-%m-%d %H:%M:%S"),
            pnl_usdt=round(pnl, 4),
            r_multiple=round(r_mult, 2),
            exit_reason=reason,
        )
        self.ledger.record_trade(rec)
        self.ledger.set_open_position(self.ledger_key, None)
        logger.info(
            "CLOSED [%s] %s %s qty=%.4f | %.2f -> %.2f | PnL=%.4f USDT (%.1fR) | %s",
            self.config.mode.upper(),
            pos.side,
            self.pair,
            pos.qty,
            pos.entry_price,
            exit_price,
            pnl,
            r_mult,
            reason,
        )
        self.position = None

    def on_candles(self, candles: Sequence[Candle], now_ny: datetime) -> None:
        """Process closed 5m candles in America/New_York time."""
        tf_sec = 300
        now_ts = int(now_ny.timestamp())
        closed = [c for c in candles if (c.ts + tf_sec) <= now_ts]
        if not closed:
            return

        today = now_ny.date()
        today_str = today.strftime("%Y-%m-%d")
        if self.session_date != today and self.position is None:
            self.session_date = today
            self.orb_high = None
            self.orb_low = None
            # Restore open position or daily lock from ledger so restarts never re-enter same stock
            saved = self.ledger.open_positions.get(self.ledger_key)
            if isinstance(saved, dict) and saved.get("pair") == self.pair:
                self.position = USPosition(
                    trade_id=str(saved.get("trade_id", "RESTORED")),
                    pair=self.pair,
                    side=str(saved["side"]),
                    qty=float(saved["qty"]),
                    entry_price=float(saved["entry_price"]),
                    entry_time_ny=str(saved.get("entry_time_ny", today_str)),
                    sl_price=float(saved["sl_price"]),
                    tp_price=float(saved["tp_price"]),
                    entry_ts=int(saved.get("entry_ts", 0)),
                )
                self.trades_today = 1
            elif self.ledger.has_traded_on_date(self.pair, today_str):
                self.trades_today = 1
            else:
                self.trades_today = 0

        hh, mm = (int(x) for x in self.open_time.split(":"))
        orb_start = datetime(today.year, today.month, today.day, hh, mm, 0, tzinfo=self.session_tz)
        orb_end = orb_start + timedelta(minutes=self.orb_minutes)
        cutoff = orb_end + timedelta(hours=self.config.entry_cutoff_hours)

        for c in closed:
            if c.ts <= self.last_processed_ts:
                continue
            self.last_processed_ts = c.ts
            close_dt = datetime.fromtimestamp(c.ts + tf_sec, tz=self.session_tz)

            if self.position is not None:
                pos = self.position
                if pos.side == "LONG":
                    if c.low <= pos.sl_price:
                        self._close_trade(pos.sl_price, close_dt, "SL hit", -1.0)
                        continue
                    if c.high >= pos.tp_price:
                        self._close_trade(pos.tp_price, close_dt, "TP 1:1R hit", self.config.rr_ratio)
                        continue
                else:
                    if c.high >= pos.sl_price:
                        self._close_trade(pos.sl_price, close_dt, "SL hit", -1.0)
                        continue
                    if c.low <= pos.tp_price:
                        self._close_trade(pos.tp_price, close_dt, "TP 1:1R hit", self.config.rr_ratio)
                        continue
                continue

            if close_dt < orb_end:
                continue

            if self.orb_high is None:
                s_ts, e_ts = int(orb_start.timestamp()), int(orb_end.timestamp())
                orb_c = [x for x in closed if s_ts <= x.ts < e_ts]
                if not orb_c:
                    continue
                self.orb_high = max(x.high for x in orb_c)
                self.orb_low = min(x.low for x in orb_c)
                if self.orb_high <= self.orb_low:
                    self.trades_today = 1  # skip flat range
                    continue
                logger.info(
                    "[%s %s %dm] %s ORB Ready | High=%.2f | Low=%.2f",
                    self.pair,
                    self.session_tag,
                    self.orb_minutes,
                    self.open_time,
                    self.orb_high,
                    self.orb_low,
                )

            assert self.orb_high is not None and self.orb_low is not None
            candle_age_sec = now_ts - (c.ts + tf_sec)
            if (
                self.trades_today == 0
                and c.ts >= int(orb_end.timestamp())
                and close_dt <= cutoff
                and candle_age_sec <= self.config.max_entry_lag_sec
            ):
                if c.close > self.orb_high:
                    self._enter("LONG", c, self.orb_low, close_dt)
                elif c.close < self.orb_low:
                    self._enter("SHORT", c, self.orb_high, close_dt)

    def _enter(self, side: str, candle: Candle, sl_price: float, entry_dt: datetime) -> None:
        if self.can_open_fn is not None and not self.can_open_fn(self.pair):
            logger.info("[%s %dm] Skipping %s entry: pair already has an open trade or max_open_positions=%d reached.", self.pair, self.orb_minutes, side, self.config.max_open_positions)
            self.trades_today += 1
            return

        entry = candle.close
        one_r = abs(entry - sl_price)
        if one_r <= 0:
            return
        tp_price = entry + self.config.rr_ratio * one_r if side == "LONG" else entry - self.config.rr_ratio * one_r
        qty = self._calculate_qty(entry)
        try:
            fill = self.broker.open_position(
                pair=self.pair,
                side=side,
                qty=qty,
                ref_price=entry,
                sl_price=sl_price,
                tp_price=tp_price,
            )
        except Exception as exc:
            msg = str(exc)
            if "3018" in msg or "Insufficient margin" in msg:
                logger.warning("[%s %dm] Insufficient margin (%s); skipping further retries today.", self.pair, self.orb_minutes, msg)
                self.trades_today += 1
                return
            raise
        tid = f"US-{uuid.uuid4().hex[:8].upper()}"
        self.position = USPosition(
            trade_id=tid,
            pair=self.pair,
            side=side,
            qty=qty,
            entry_price=fill,
            entry_time_ny=entry_dt.strftime("%Y-%m-%d %H:%M:%S"),
            sl_price=sl_price,
            tp_price=tp_price,
            entry_ts=candle.ts,
        )
        self.trades_today += 1
        self.ledger.set_open_position(
            self.ledger_key,
            {
                "trade_id": tid,
                "pair": self.pair,
                "orb_minutes": self.orb_minutes,
                "side": side,
                "qty": qty,
                "entry_price": round(fill, 2),
                "entry_time_ny": entry_dt.strftime("%Y-%m-%d %H:%M:%S"),
                "sl_price": round(sl_price, 2),
                "tp_price": round(tp_price, 2),
                "entry_ts": candle.ts,
            },
        )


def run_us_stocks_bot(config: USStockConfig, client: SharkClient, broker: USBroker) -> None:
    """Poll Shark Exchange for NY US stock perpetuals (30m + 60m ORB)."""
    if config.mode == "live":
        for pair in config.pairs:
            try:
                client.set_leverage(pair, int(config.leverage))
            except Exception as exc:
                logger.warning("[%s] Could not set leverage to %gx: %s", pair, config.leverage, exc)

    ledger = USStockLedger(
        log_dir=config.log_dir,
        mode=config.mode,
        starting_equity_usdt=100.0,
    )
    strategies: dict[str, list[NYORBStockStrategy]] = {}

    def _can_open(pair_name: str) -> bool:
        pair_strats = strategies.get(pair_name, [])
        if any(s.position is not None for s in pair_strats):
            return False
        total_open = sum(1 for slist in strategies.values() for s in slist if s.position is not None)
        return total_open < config.max_open_positions

    for pair in config.pairs:
        strategies[pair] = [
            NYORBStockStrategy(
                pair=pair,
                orb_minutes=om,
                config=config,
                broker=broker,
                ledger=ledger,
                session_tz=NY_TZ,
                open_time=config.ny_open_time,
                session_tag="NY",
                can_open_fn=_can_open,
            )
            for om in config.orb_minutes_list
        ]
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, stopping US stocks bot...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info(
        "US Stock Perps Bot started | Mode=%s | NY %s EST (8:00 PM IST) | ORBs=%s min 1:1R | Margin=%.2f USDT x%g | Pairs=%s",
        config.mode.upper(),
        config.ny_open_time,
        "+".join(str(m) for m in config.orb_minutes_list),
        config.margin_usdt_per_trade,
        config.leverage,
        ",".join(config.pairs),
    )

    while not stop_event.is_set():
        now_ny = datetime.now(NY_TZ)
        for pair, strat_list in strategies.items():
            if stop_event.is_set():
                break
            try:
                candles = client.get_klines(pair=pair, interval="5m", limit=250)
                if candles:
                    for strat in strat_list:
                        strat.on_candles(candles, now_ny)
            except Exception as exc:
                logger.error("[%s] Poll error: %s", pair, exc)
        stop_event.wait(config.poll_interval_sec)
