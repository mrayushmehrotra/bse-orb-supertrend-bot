"""Broker adapters for Paper (simulated) and Live (MetaTrader 5 SharkFunded) modes."""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from usdjpy_mt5.data_feed import Bar1H, MT5DataFeed, TickQuote

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OCOBracket:
    """Active pending OCO order tickets."""

    buy_ticket: int
    sell_ticket: int


@dataclass(frozen=True)
class FillEvent:
    """Detected fill from OCO pending orders."""

    side: str  # "LONG" or "SHORT"
    position_ticket: int
    fill_price: float
    sl_price: float
    volume_lots: float


@dataclass(frozen=True)
class USDJPYTradeRecord:
    """Completed USD/JPY trade persisted to JSON."""

    mode: str
    symbol: str
    side: str
    lots: float
    entry_price: float
    entry_time_utc: str
    initial_sl: float
    exit_price: float
    exit_time_utc: str
    pnl_usd: float
    r_multiple: float
    exit_reason: str


class BrokerAdapter(Protocol):
    """Unified interface for Paper and Live MT5 execution."""

    def get_equity_usd(self) -> float: ...

    def place_oco_stops(
        self,
        *,
        symbol: str,
        buy_price: float,
        buy_sl: float,
        sell_price: float,
        sell_sl: float,
        lots: float,
        magic: int,
    ) -> OCOBracket: ...

    def cancel_order(self, ticket: int) -> None: ...

    def check_oco_fill(
        self,
        *,
        symbol: str,
        bracket: OCOBracket,
        buy_price: float,
        buy_sl: float,
        sell_price: float,
        sell_sl: float,
        lots: float,
        latest_bar: Bar1H | None = None,
        tick: TickQuote | None = None,
    ) -> FillEvent | str | None:
        """Return FillEvent, 'BOTH_SIDES_TOUCHED', or None."""
        ...

    def modify_position_sl(self, *, symbol: str, position_ticket: int, new_sl: float) -> bool: ...

    def is_position_open(self, position_ticket: int) -> bool: ...

    def record_closed_trade(self, rec: USDJPYTradeRecord) -> None: ...


class _TradesJournalMixin:
    """Persists completed USD/JPY trades to logs/usdjpy_trades.json."""

    def __init__(self, trades_file: Path, mode: str, starting_equity_usd: float) -> None:
        self.trades_file = trades_file
        self.trades_file.parent.mkdir(parents=True, exist_ok=True)
        self.mode = mode.upper()
        self.starting_equity_usd = starting_equity_usd
        self.trades: list[dict[str, Any]] = []
        if self.trades_file.exists():
            try:
                data = json.loads(self.trades_file.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("trades"), list):
                    self.trades = data["trades"]
            except (OSError, json.JSONDecodeError):
                pass

    @property
    def total_pnl_usd(self) -> float:
        return round(sum(float(t.get("pnl_usd", 0.0)) for t in self.trades), 2)

    def record_closed_trade(self, rec: USDJPYTradeRecord) -> None:
        self.trades.append(asdict(rec))
        wins = sum(1 for t in self.trades if float(t.get("pnl_usd", 0.0)) > 0)
        payload = {
            "mode": self.mode,
            "symbol": rec.symbol,
            "starting_equity_usd": round(self.starting_equity_usd, 2),
            "current_equity_usd": round(self.starting_equity_usd + self.total_pnl_usd, 2),
            "total_pnl_usd": self.total_pnl_usd,
            "total_trades": len(self.trades),
            "winning_trades": wins,
            "losing_trades": len(self.trades) - wins,
            "last_updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "trades": self.trades,
        }
        self.trades_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class PaperMT5Broker(_TradesJournalMixin):
    """Simulated MT5 broker for PAPER mode and unit tests."""

    def __init__(self, trades_file: Path, starting_equity_usd: float = 10_000.0) -> None:
        super().__init__(trades_file=trades_file, mode="PAPER", starting_equity_usd=starting_equity_usd)
        self._next_ticket = 1000
        self._active_sl: dict[int, float] = {}

    def get_equity_usd(self) -> float:
        return round(self.starting_equity_usd + self.total_pnl_usd, 2)

    def place_oco_stops(
        self,
        *,
        symbol: str,
        buy_price: float,
        buy_sl: float,
        sell_price: float,
        sell_sl: float,
        lots: float,
        magic: int,
    ) -> OCOBracket:
        self._next_ticket += 1
        bt = self._next_ticket
        self._next_ticket += 1
        st = self._next_ticket
        logger.info(
            "[PAPER] Armed OCO %s | BuyStop=%.3f (SL=%.3f, #%d) | SellStop=%.3f (SL=%.3f, #%d) | %.2f lots",
            symbol,
            buy_price,
            buy_sl,
            bt,
            sell_price,
            sell_sl,
            st,
            lots,
        )
        return OCOBracket(buy_ticket=bt, sell_ticket=st)

    def cancel_order(self, ticket: int) -> None:
        logger.info("[PAPER] Cancelled pending order #%d", ticket)

    def check_oco_fill(
        self,
        *,
        symbol: str,
        bracket: OCOBracket,
        buy_price: float,
        buy_sl: float,
        sell_price: float,
        sell_sl: float,
        lots: float,
        latest_bar: Bar1H | None = None,
        tick: TickQuote | None = None,
    ) -> FillEvent | str | None:
        hit_buy = False
        hit_sell = False
        if latest_bar is not None:
            hit_buy = latest_bar.high >= buy_price
            hit_sell = latest_bar.low <= sell_price
        if tick is not None:
            hit_buy = hit_buy or (tick.ask >= buy_price)
            hit_sell = hit_sell or (tick.bid <= sell_price)

        if hit_buy and hit_sell:
            return "BOTH_SIDES_TOUCHED"
        if hit_buy:
            self._next_ticket += 1
            pos_t = self._next_ticket
            self._active_sl[pos_t] = buy_sl
            return FillEvent(
                side="LONG",
                position_ticket=pos_t,
                fill_price=buy_price,
                sl_price=buy_sl,
                volume_lots=lots,
            )
        if hit_sell:
            self._next_ticket += 1
            pos_t = self._next_ticket
            self._active_sl[pos_t] = sell_sl
            return FillEvent(
                side="SHORT",
                position_ticket=pos_t,
                fill_price=sell_price,
                sl_price=sell_sl,
                volume_lots=lots,
            )
        return None

    def modify_position_sl(self, *, symbol: str, position_ticket: int, new_sl: float) -> bool:
        self._active_sl[position_ticket] = new_sl
        logger.info("[PAPER] Updated %s #%d SL -> %.3f", symbol, position_ticket, new_sl)
        return True

    def is_position_open(self, position_ticket: int) -> bool:
        return position_ticket in self._active_sl

    def close_paper_position(self, position_ticket: int) -> None:
        self._active_sl.pop(position_ticket, None)


class LiveMT5Broker(_TradesJournalMixin):
    """Real MetaTrader 5 (SharkFunded-Live) execution adapter."""

    def __init__(self, feed: MT5DataFeed, trades_file: Path) -> None:
        self.feed = feed
        self.mt5 = feed.mt5
        acct = self.mt5.account_info()
        start_eq = float(acct.equity) if acct is not None else 0.0
        super().__init__(trades_file=trades_file, mode="LIVE", starting_equity_usd=start_eq)

    def get_equity_usd(self) -> float:
        acct = self.mt5.account_info()
        if acct is None:
            raise RuntimeError(f"MT5 account_info failed: {self.mt5.last_error()}")
        return float(acct.equity)

    def _send_pending(
        self,
        *,
        symbol: str,
        order_type: int,
        price: float,
        sl: float,
        lots: float,
        magic: int,
        comment: str,
    ) -> int:
        req = {
            "action": self.mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": lots,
            "type": order_type,
            "price": round(price, 3),
            "sl": round(sl, 3),
            "magic": magic,
            "comment": comment,
            "type_time": self.mt5.ORDER_TIME_GTC,
            "type_filling": self.mt5.ORDER_FILLING_RETURN,
        }
        res = self.mt5.order_send(req)
        if res is None or res.retcode != self.mt5.TRADE_RETCODE_DONE:
            raise RuntimeError(f"MT5 pending order failed ({symbol} @ {price}): {res}")
        return int(res.order)

    def place_oco_stops(
        self,
        *,
        symbol: str,
        buy_price: float,
        buy_sl: float,
        sell_price: float,
        sell_sl: float,
        lots: float,
        magic: int,
    ) -> OCOBracket:
        bt = self._send_pending(
            symbol=symbol,
            order_type=self.mt5.ORDER_TYPE_BUY_STOP,
            price=buy_price,
            sl=buy_sl,
            lots=lots,
            magic=magic,
            comment="USDJPY_ORB_BUY",
        )
        try:
            st = self._send_pending(
                symbol=symbol,
                order_type=self.mt5.ORDER_TYPE_SELL_STOP,
                price=sell_price,
                sl=sell_sl,
                lots=lots,
                magic=magic,
                comment="USDJPY_ORB_SELL",
            )
        except Exception:
            self.cancel_order(bt)
            raise
        logger.info("[LIVE] Armed OCO %s | BuyStop=#%d | SellStop=#%d | %.2f lots", symbol, bt, st, lots)
        return OCOBracket(buy_ticket=bt, sell_ticket=st)

    def cancel_order(self, ticket: int) -> None:
        res = self.mt5.order_send({"action": self.mt5.TRADE_ACTION_REMOVE, "order": ticket})
        if res is None or res.retcode not in (self.mt5.TRADE_RETCODE_DONE, self.mt5.TRADE_RETCODE_INVALID_ORDER):
            logger.warning("[LIVE] Cancel order #%d returned: %s", ticket, res)

    def check_oco_fill(
        self,
        *,
        symbol: str,
        bracket: OCOBracket,
        buy_price: float,
        buy_sl: float,
        sell_price: float,
        sell_sl: float,
        lots: float,
        latest_bar: Bar1H | None = None,
        tick: TickQuote | None = None,
    ) -> FillEvent | str | None:
        positions = self.mt5.positions_get(symbol=symbol) or []
        for pos in positions:
            if pos.ticket in (bracket.buy_ticket, bracket.sell_ticket) or "USDJPY_ORB" in (pos.comment or ""):
                side = "LONG" if pos.type == self.mt5.POSITION_TYPE_BUY else "SHORT"
                return FillEvent(
                    side=side,
                    position_ticket=int(pos.ticket),
                    fill_price=float(pos.price_open),
                    sl_price=float(pos.sl),
                    volume_lots=float(pos.volume),
                )
        return None

    def modify_position_sl(self, *, symbol: str, position_ticket: int, new_sl: float) -> bool:
        req = {
            "action": self.mt5.TRADE_ACTION_SLTP,
            "symbol": symbol,
            "position": position_ticket,
            "sl": round(new_sl, 3),
        }
        res = self.mt5.order_send(req)
        if res is None or res.retcode != self.mt5.TRADE_RETCODE_DONE:
            logger.warning("[LIVE] Modify SL #%d -> %.3f failed: %s", position_ticket, new_sl, res)
            return False
        logger.info("[LIVE] Updated %s #%d SL -> %.3f", symbol, position_ticket, new_sl)
        return True

    def is_position_open(self, position_ticket: int) -> bool:
        positions = self.mt5.positions_get(ticket=position_ticket)
        return bool(positions)
