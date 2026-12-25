"""USD/JPY 09:00 UTC (14:30 IST) 1H Opening Range Breakout + 1-Bar Candle Trail."""

from __future__ import annotations

import logging
import signal
import threading
from datetime import datetime, timezone
from typing import Sequence

from usdjpy_mt5.broker_adapter import (
    BrokerAdapter,
    OCOBracket,
    PaperMT5Broker,
    USDJPYTradeRecord,
)
from usdjpy_mt5.config import USDJPYConfig
from usdjpy_mt5.data_feed import Bar1H, DataFeed, TickQuote
from usdjpy_mt5.risk_manager import calculate_usdjpy_position_size
from usdjpy_mt5.state_store import BotState, StateStore

logger = logging.getLogger(__name__)


class USDJPYMorningORBStrategy:
    """Stateful USD/JPY 09:00 UTC 1H ORB + 1-Bar Candle Trail engine."""

    def __init__(
        self,
        config: USDJPYConfig,
        broker: BrokerAdapter,
        state_store: StateStore,
    ) -> None:
        self.config = config
        self.broker = broker
        self.state_store = state_store
        self.state: BotState = self.state_store.load()

    def _save(self) -> None:
        self.state_store.save(self.state)

    def _cancel_oco(self, bracket: OCOBracket) -> None:
        self.broker.cancel_order(bracket.buy_ticket)
        self.broker.cancel_order(bracket.sell_ticket)

    def _record_exit(self, exit_price: float, now_utc: datetime, reason: str) -> None:
        s = self.state
        assert s.position_side and s.entry_price and s.initial_sl and s.volume_lots
        units = s.volume_lots * self.config.contract_size
        pnl_jpy = (
            (exit_price - s.entry_price) * units
            if s.position_side == "LONG"
            else (s.entry_price - exit_price) * units
        )
        pnl_usd = pnl_jpy / exit_price if exit_price > 0 else 0.0
        one_r_jpy = abs(s.entry_price - s.initial_sl)
        r_mult = (
            ((exit_price - s.entry_price) / one_r_jpy)
            if s.position_side == "LONG"
            else ((s.entry_price - exit_price) / one_r_jpy)
        ) if one_r_jpy > 0 else 0.0

        rec = USDJPYTradeRecord(
            mode=self.config.mode,
            symbol=self.config.symbol,
            side=s.position_side,
            lots=s.volume_lots,
            entry_price=round(s.entry_price, 3),
            entry_time_utc=s.entry_time_utc or "",
            initial_sl=round(s.initial_sl, 3),
            exit_price=round(exit_price, 3),
            exit_time_utc=now_utc.strftime("%Y-%m-%d %H:%M:%S"),
            pnl_usd=round(pnl_usd, 2),
            r_multiple=round(r_mult, 2),
            exit_reason=reason,
        )
        self.broker.record_closed_trade(rec)
        logger.info(
            "CLOSED [%s] %s %s %.2f lots | Entry=%.3f -> Exit=%.3f | PnL=$%.2f (%.2fR) | %s",
            self.config.mode,
            s.position_side,
            self.config.symbol,
            s.volume_lots,
            s.entry_price,
            exit_price,
            pnl_usd,
            r_mult,
            reason,
        )
        s.status = "DONE"
        s.position_ticket = None
        self._save()

    def _handle_in_trade(self, closed_bars: Sequence[Bar1H], tick: TickQuote | None, now_utc: datetime) -> None:
        s = self.state
        assert s.position_ticket is not None and s.current_sl is not None and s.position_side is not None

        # Check if position closed by broker SL (or simulated SL in PAPER mode)
        if isinstance(self.broker, PaperMT5Broker):
            if tick is not None:
                if s.position_side == "LONG" and tick.bid <= s.current_sl:
                    self.broker.close_paper_position(s.position_ticket)
                    self._record_exit(s.current_sl, now_utc, "Trailing SL hit (tick)")
                    return
                if s.position_side == "SHORT" and tick.ask >= s.current_sl:
                    self.broker.close_paper_position(s.position_ticket)
                    self._record_exit(s.current_sl, now_utc, "Trailing SL hit (tick)")
                    return
        elif not self.broker.is_position_open(s.position_ticket):
            self._record_exit(s.current_sl, now_utc, "Closed by MT5 SL")
            return

        # 1-Bar Candle Trailing Stop on newly closed 1H candles
        for bar in closed_bars:
            if bar.ts <= s.last_processed_bar_ts:
                continue
            s.last_processed_bar_ts = bar.ts

            # In PAPER mode, check if closed bar itself hit SL before trailing
            if isinstance(self.broker, PaperMT5Broker):
                if s.position_side == "LONG" and bar.low <= s.current_sl:
                    self.broker.close_paper_position(s.position_ticket)
                    self._record_exit(s.current_sl, now_utc, "Trailing SL hit (1H bar)")
                    return
                if s.position_side == "SHORT" and bar.high >= s.current_sl:
                    self.broker.close_paper_position(s.position_ticket)
                    self._record_exit(s.current_sl, now_utc, "Trailing SL hit (1H bar)")
                    return

            if s.position_side == "LONG":
                candidate = round(min(bar.low, bar.close - self.config.tick_size), 3)
                if candidate > s.current_sl and abs(candidate - s.current_sl) >= self.config.tick_size:
                    if self.broker.modify_position_sl(
                        symbol=self.config.symbol,
                        position_ticket=s.position_ticket,
                        new_sl=candidate,
                    ):
                        s.current_sl = candidate
                        self._save()
            else:
                candidate = round(max(bar.high, bar.close + self.config.tick_size), 3)
                if candidate < s.current_sl and abs(candidate - s.current_sl) >= self.config.tick_size:
                    if self.broker.modify_position_sl(
                        symbol=self.config.symbol,
                        position_ticket=s.position_ticket,
                        new_sl=candidate,
                    ):
                        s.current_sl = candidate
                        self._save()
        self._save()

    def on_step(self, bars: Sequence[Bar1H], tick: TickQuote | None, now_utc: datetime) -> None:
        """Evaluate one polling cycle in UTC."""
        now_ts = int(now_utc.timestamp())
        closed_bars = [b for b in bars if (b.ts + 3600) <= now_ts]

        # 1. If an active trade is open (even from a previous UTC day), manage 1-bar trail
        if self.state.status == "IN_TRADE":
            self._handle_in_trade(closed_bars, tick, now_utc)
            return

        # 2. Weekday check (Mon-Fri only) & new UTC session reset
        if now_utc.weekday() >= 5:
            return

        today_str = now_utc.strftime("%Y-%m-%d")
        if self.state.session_date != today_str:
            self.state = BotState(session_date=today_str, status="IDLE")
            self._save()

        if self.state.status == "DONE":
            return

        # 3. 10:00 UTC: Wait for 09:00 UTC 1H range candle to close, then arm OCO
        range_bar_ts = int(
            datetime(now_utc.year, now_utc.month, now_utc.day, 9, 0, 0, tzinfo=timezone.utc).timestamp()
        )
        entry_cutoff_ts = int(
            datetime(now_utc.year, now_utc.month, now_utc.day, 11, 0, 0, tzinfo=timezone.utc).timestamp()
        )

        if self.state.status == "IDLE":
            if now_ts < range_bar_ts + 3600:
                return
            if now_ts >= entry_cutoff_ts:
                self.state.status = "DONE"
                self._save()
                return

            orb_bar = next((b for b in closed_bars if b.ts == range_bar_ts), None)
            if orb_bar is None:
                return

            orb_high = round(orb_bar.high, 3)
            orb_low = round(orb_bar.low, 3)
            range_jpy = orb_high - orb_low
            min_range_jpy = self.config.min_range_pips * self.config.pip_size

            self.state.orb_high = orb_high
            self.state.orb_low = orb_low

            if range_jpy < min_range_jpy:
                logger.info(
                    "Session %s skipped: 09:00 UTC range %.3f (%.1f pips) < min %.1f pips",
                    today_str,
                    range_jpy,
                    range_jpy / self.config.pip_size,
                    self.config.min_range_pips,
                )
                self.state.status = "DONE"
                self._save()
                return

            if tick is not None:
                spread_pips = tick.spread_pips(self.config.pip_size)
                if spread_pips > self.config.max_spread_pips:
                    logger.warning(
                        "Spread %.2f pips > max %.2f pips; waiting before arming OCO.",
                        spread_pips,
                        self.config.max_spread_pips,
                    )
                    return

            equity = self.broker.get_equity_usd()
            mid_entry = (orb_high + orb_low) / 2.0
            sizing = calculate_usdjpy_position_size(
                account_equity_usd=equity,
                expected_entry_price=mid_entry,
                stop_distance_jpy=range_jpy,
                config=self.config,
            )
            if sizing is None:
                self.state.status = "DONE"
                self._save()
                return

            bracket = self.broker.place_oco_stops(
                symbol=self.config.symbol,
                buy_price=orb_high,
                buy_sl=orb_low,
                sell_price=orb_low,
                sell_sl=orb_high,
                lots=sizing.lots,
                magic=self.config.magic_number,
            )
            self.state.buy_ticket = bracket.buy_ticket
            self.state.sell_ticket = bracket.sell_ticket
            self.state.volume_lots = sizing.lots
            self.state.status = "ARMED"
            self.state.last_processed_bar_ts = range_bar_ts
            self._save()
            logger.info(
                "09:00 UTC ORB Armed [%s] | High=%.3f Low=%.3f (%.1f pips) | Lots=%.2f (Risk=$%.2f, %.2f%%)",
                today_str,
                orb_high,
                orb_low,
                range_jpy / self.config.pip_size,
                sizing.lots,
                sizing.risk_usd,
                sizing.effective_risk_pct,
            )

        # 4. ARMED (10:00 - 11:00 UTC): Check OCO fill, both-sides safety, or 11:00 UTC expiry
        if self.state.status == "ARMED":
            assert (
                self.state.buy_ticket is not None
                and self.state.sell_ticket is not None
                and self.state.orb_high is not None
                and self.state.orb_low is not None
                and self.state.volume_lots is not None
            )
            bracket = OCOBracket(buy_ticket=self.state.buy_ticket, sell_ticket=self.state.sell_ticket)

            # Check latest 10:00 UTC bar or current tick for fill / both-sides touch
            bar_10 = next((b for b in bars if b.ts == range_bar_ts + 3600), None)
            fill_res = self.broker.check_oco_fill(
                symbol=self.config.symbol,
                bracket=bracket,
                buy_price=self.state.orb_high,
                buy_sl=self.state.orb_low,
                sell_price=self.state.orb_low,
                sell_sl=self.state.orb_high,
                lots=self.state.volume_lots,
                latest_bar=bar_10,
                tick=tick,
            )

            if fill_res == "BOTH_SIDES_TOUCHED":
                logger.warning("Both ORB_HIGH and ORB_LOW touched on same bar; cancelling OCO & skipping day.")
                self._cancel_oco(bracket)
                self.state.status = "DONE"
                self.state.buy_ticket = None
                self.state.sell_ticket = None
                self._save()
                return

            if fill_res is not None and not isinstance(fill_res, str):
                opp_ticket = bracket.sell_ticket if fill_res.side == "LONG" else bracket.buy_ticket
                self.broker.cancel_order(opp_ticket)
                self.state.status = "IN_TRADE"
                self.state.position_ticket = fill_res.position_ticket
                self.state.position_side = fill_res.side
                self.state.entry_price = fill_res.fill_price
                self.state.initial_sl = fill_res.sl_price
                self.state.current_sl = fill_res.sl_price
                self.state.entry_time_utc = now_utc.strftime("%Y-%m-%d %H:%M:%S")
                self.state.buy_ticket = None
                self.state.sell_ticket = None
                # Do not trail on the 10:00 UTC entry bar until it closes at 11:00 UTC
                self.state.last_processed_bar_ts = range_bar_ts
                self._save()
                logger.info(
                    "OCO Filled [%s] #%d @ %.3f | SL=%.3f | Cancelled #%d",
                    fill_res.side,
                    fill_res.position_ticket,
                    fill_res.fill_price,
                    fill_res.sl_price,
                    opp_ticket,
                )
                return

            if now_ts >= entry_cutoff_ts:
                logger.info("11:00 UTC cutoff reached with no fill; cancelling OCO orders.")
                self._cancel_oco(bracket)
                self.state.status = "DONE"
                self.state.buy_ticket = None
                self.state.sell_ticket = None
                self._save()


def run_usdjpy_loop(
    config: USDJPYConfig,
    feed: DataFeed,
    broker: BrokerAdapter,
    state_store: StateStore,
) -> None:
    """Main polling loop for USD/JPY 09:00 UTC 1H ORB bot."""
    strategy = USDJPYMorningORBStrategy(config=config, broker=broker, state_store=state_store)
    stop_event = threading.Event()

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, shutting down USD/JPY bot...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    logger.info(
        "USD/JPY 09:00 UTC 1H ORB Bot started | Mode=%s | Server=%s | Risk=%.2f%% | MaxSpread=%.1f pips",
        config.mode,
        config.mt5_server,
        config.risk_pct,
        config.max_spread_pips,
    )

    while not stop_event.is_set():
        try:
            bars = feed.get_h1_bars(config.symbol, count=50)
            tick = feed.get_tick(config.symbol)
            strategy.on_step(bars=bars, tick=tick, now_utc=datetime.now(timezone.utc))
        except Exception as exc:
            logger.error("USD/JPY loop error: %s", exc)
        stop_event.wait(config.poll_interval_sec)
