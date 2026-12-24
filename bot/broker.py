"""Broker execution adapters for Paper (simulated) and Live (INDstocks) modes."""

from __future__ import annotations

import csv
import logging
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from bot.indstocks_api import IST, INDstocksClient, InstrumentInfo

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OrderResult:
    """Normalized order execution result."""

    order_id: str
    mode: str
    txn_type: str
    symbol: str
    security_id: str
    qty: int
    fill_price: float
    product: str
    reason: str
    timestamp_ist: str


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
    """Appends executed trades to logs/trades.csv."""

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

    def __init__(self, client: INDstocksClient, log_dir: Path = Path("logs")) -> None:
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
            security_id=instrument.security_id,
            qty=qty,
            fill_price=fill_price,
            product=product,
            reason=reason,
            timestamp_ist=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.record_trade(res)
        logger.info(
            "[PAPER] %s %d %s @ %.2f | order_id=%s | %s",
            txn_type,
            qty,
            instrument.trading_symbol,
            fill_price,
            res.order_id,
            reason,
        )
        return res


class LiveBroker(_TradeJournalMixin):
    """Real BSE order execution via INDstocks POST /order."""

    def __init__(
        self,
        client: INDstocksClient,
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
        resp = self.client.place_bse_order(
            security_id=instrument.security_id,
            txn_type=txn_type,
            qty=qty,
            product=product,
            order_type="MARKET",
            algo_id=self.algo_id,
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
            security_id=instrument.security_id,
            qty=qty,
            fill_price=fill_price,
            product=product,
            reason=reason,
            timestamp_ist=datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"),
        )
        self.record_trade(res)
        logger.info(
            "[LIVE] %s %d %s @ ~%.2f | order_id=%s | %s",
            txn_type,
            qty,
            instrument.trading_symbol,
            fill_price,
            order_id,
            reason,
        )
        return res
