"""Broker execution adapters and JSON/CSV trade ledger for Paper and Live modes."""

from __future__ import annotations

import csv
import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from bot.indstocks_api import IST, INDstocksClient, InstrumentInfo

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OrderResult:
    """Normalized order execution result."""

    order_id: str
    mode: str
    txn_type: str
    symbol: str
    exchange: str
    security_id: str
    qty: int
    fill_price: float
    product: str
    reason: str
    timestamp_ist: str


@dataclass(frozen=True)
class CompletedTrade:
    """Full round-trip trade record stored in JSON."""

    trade_id: str
    mode: str
    symbol: str
    exchange: str
    side: str
    qty: int
    entry_price: float
    entry_time_ist: str
    exit_price: float
    exit_time_ist: str
    capital_used: float
    pnl: float
    pnl_pct: float
    exit_reason: str


class TradeLedger:
    """Persists full trade history and PnL summary to logs/<mode>_<symbol>_trades.json."""

    def __init__(
        self,
        log_dir: Path,
        mode: str,
        symbol: str = "BSE",
        starting_capital_inr: float = 10_000.0,
    ) -> None:
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.mode = mode.upper()
        self.symbol = symbol.upper()
        safe_sym = "".join(ch for ch in self.symbol.lower() if ch.isalnum() or ch in ("_", "-"))
        self.json_path = self.log_dir / f"{mode.lower()}_{safe_sym}_trades.json"
        self.starting_capital_inr = float(starting_capital_inr)
        self.trades: list[dict[str, Any]] = []
        self.open_position: dict[str, Any] | None = None
        self._load()

    def _load(self) -> None:
        if not self.json_path.exists():
            self._save()
            return
        try:
            data = json.loads(self.json_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self.starting_capital_inr = float(
                    data.get("starting_capital_inr", self.starting_capital_inr)
                )
                if isinstance(data.get("trades"), list):
                    self.trades = data["trades"]
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    @property
    def total_realized_pnl(self) -> float:
        return round(sum(float(t.get("pnl", 0.0)) for t in self.trades), 2)

    @property
    def current_capital_inr(self) -> float:
        return round(self.starting_capital_inr + self.total_realized_pnl, 2)

    def set_open_position(self, position_snapshot: dict[str, Any] | None) -> None:
        self.open_position = position_snapshot
        self._save()

    def record_completed_trade(self, trade: CompletedTrade) -> None:
        self.trades.append(asdict(trade))
        self.open_position = None
        self._save()

    def _save(self) -> None:
        total_pnl = self.total_realized_pnl
        wins = sum(1 for t in self.trades if float(t.get("pnl", 0.0)) > 0)
        losses = sum(1 for t in self.trades if float(t.get("pnl", 0.0)) < 0)
        ret_pct = (
            round((total_pnl / self.starting_capital_inr) * 100.0, 2)
            if self.starting_capital_inr > 0
            else 0.0
        )
        payload = {
            "mode": self.mode,
            "starting_capital_inr": round(self.starting_capital_inr, 2),
            "current_capital_inr": self.current_capital_inr,
            "total_realized_pnl": total_pnl,
            "total_return_pct": ret_pct,
            "total_trades": len(self.trades),
            "winning_trades": wins,
            "losing_trades": losses,
            "last_updated_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
            "open_position": self.open_position,
            "trades": self.trades,
        }
        self.json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class Broker(Protocol):
    """Unified interface for Paper and Live order execution."""

    def execute_order(
        self,
        *,
        instrument: InstrumentInfo,
        txn_type: str,
        qty: int,
        product: str,
        ref_price: float,
        reason: str,
    ) -> OrderResult: ...


class _TradeJournalMixin:
    """Appends executed order legs to logs/trades.csv."""

    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.journal_path = self.log_dir / "trades.csv"
        if not self.journal_path.exists():
            with self.journal_path.open("w", newline="", encoding="utf-8") as fh:
                writer = csv.writer(fh)
                writer.writerow(
                    [
                        "timestamp_ist",
                        "mode",
                        "order_id",
                        "exchange",
                        "symbol",
                        "security_id",
                        "txn_type",
                        "qty",
                        "fill_price",
                        "product",
                        "reason",
                    ]
                )

    def record_trade(self, res: OrderResult) -> None:
        with self.journal_path.open("a", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    res.timestamp_ist,
                    res.mode,
                    res.order_id,
                    res.exchange,
                    res.symbol,
                    res.security_id,
                    res.txn_type,
                    res.qty,
                    f"{res.fill_price:.2f}",
                    res.product,
                    res.reason,
                ]
            )


class PaperBroker(_TradeJournalMixin):
    """Simulated order execution using INDstocks live feed."""

    def __init__(
        self,
        client: Any,
        log_dir: Path = Path("logs"),
    ) -> None:
        super().__init__(log_dir)
        self.client = client

    def execute_order(
        self,
        *,
        instrument: InstrumentInfo,
        txn_type: str,
        qty: int,
        product: str,
        ref_price: float,
        reason: str,
    ) -> OrderResult:
        fill_price = ref_price
        try:
            fill_price = self.client.get_ltp(instrument.scrip_code)
        except Exception as exc:
            logger.debug("Paper LTP fetch fallback to candle price %.2f (%s)", ref_price, exc)

        res = OrderResult(
            order_id=f"PAPER-{uuid.uuid4().hex[:8].upper()}",
            mode="PAPER",
            txn_type=txn_type,
            symbol=instrument.trading_symbol,
            exchange=instrument.exchange,
            security_id=instrument.security_id,
            qty=qty,
            fill_price=fill_price,
            product=product,
            reason=reason,
            timestamp_ist=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.record_trade(res)
        logger.info(
            "[PAPER] %s %d %s:%s @ %.2f | order_id=%s | %s",
            txn_type,
            qty,
            instrument.exchange,
            instrument.trading_symbol,
            fill_price,
            res.order_id,
            reason,
        )
        return res


class LiveBroker(_TradeJournalMixin):
    """Real equity order execution via INDstocks POST /order."""

    def __init__(
        self,
        client: Any,
        algo_id: str = "9999999999999999",
        log_dir: Path = Path("logs"),
    ) -> None:
        super().__init__(log_dir)
        self.client = client
        self.algo_id = algo_id

    def execute_order(
        self,
        *,
        instrument: InstrumentInfo,
        txn_type: str,
        qty: int,
        product: str,
        ref_price: float,
        reason: str,
    ) -> OrderResult:
        resp = self.client.place_order(
            security_id=instrument.security_id,
            txn_type=txn_type,
            qty=qty,
            product=product,
            exchange=instrument.exchange,
            order_type="MARKET",
            algo_id=self.algo_id,
            trading_symbol=instrument.trading_symbol,
        )
        order_id = str(
            resp.get("order_id")
            or resp.get("data", {}).get("order_id")
            or resp.get("id")
            or "UNKNOWN"
        )
        fill_price = ref_price
        try:
            fill_price = self.client.get_ltp(instrument.scrip_code)
        except Exception:
            pass

        res = OrderResult(
            order_id=order_id,
            mode="LIVE",
            txn_type=txn_type,
            symbol=instrument.trading_symbol,
            exchange=instrument.exchange,
            security_id=instrument.security_id,
            qty=qty,
            fill_price=fill_price,
            product=product,
            reason=reason,
            timestamp_ist=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.record_trade(res)
        logger.info(
            "[LIVE] %s %d %s:%s @ ~%.2f | order_id=%s | %s",
            txn_type,
            qty,
            instrument.exchange,
            instrument.trading_symbol,
            fill_price,
            order_id,
            reason,
        )
        return res
