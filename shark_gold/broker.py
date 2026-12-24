"""Execution adapters and JSON ledger for Shark Exchange XAUUSDT bot."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from shark_gold.shark_api import SharkClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GoldTradeRecord:
    """Completed XAUUSDT trade stored in JSON."""

    trade_id: str
    mode: str
    symbol: str
    side: str
    qty: float
    entry_price: float
    entry_time_utc: str
    initial_sl: float
    exit_price: float
    exit_time_utc: str
    pnl_usdt: float
    r_multiple: float
    exit_reason: str


class GoldLedger:
    """Persists XAUUSDT equity, open position, and trades to logs/<mode>_xauusdt_trades.json."""

    def __init__(self, log_dir: Path, mode: str, starting_equity_usdt: float = 1000.0) -> None:
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.mode = mode.upper()
        self.json_path = self.log_dir / f"{mode.lower()}_xauusdt_trades.json"
        self.starting_equity_usdt = float(starting_equity_usdt)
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
                self.starting_equity_usdt = float(
                    data.get("starting_equity_usdt", self.starting_equity_usdt)
                )
                if isinstance(data.get("trades"), list):
                    self.trades = data["trades"]
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    @property
    def total_pnl_usdt(self) -> float:
        return round(sum(float(t.get("pnl_usdt", 0.0)) for t in self.trades), 4)

    @property
    def current_equity_usdt(self) -> float:
        return round(self.starting_equity_usdt + self.total_pnl_usdt, 4)

    def set_open_position(self, snapshot: dict[str, Any] | None) -> None:
        self.open_position = snapshot
        self._save()

    def record_trade(self, trade: GoldTradeRecord) -> None:
        self.trades.append(asdict(trade))
        self.open_position = None
        self._save()

    def _save(self) -> None:
        wins = sum(1 for t in self.trades if float(t.get("pnl_usdt", 0.0)) > 0)
        losses = sum(1 for t in self.trades if float(t.get("pnl_usdt", 0.0)) < 0)
        payload = {
            "mode": self.mode,
            "symbol": "XAUUSDT",
            "starting_equity_usdt": round(self.starting_equity_usdt, 4),
            "current_equity_usdt": self.current_equity_usdt,
            "total_pnl_usdt": self.total_pnl_usdt,
            "total_trades": len(self.trades),
            "winning_trades": wins,
            "losing_trades": losses,
            "last_updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "open_position": self.open_position,
            "trades": self.trades,
        }
        self.json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class GoldBroker(Protocol):
    """Unified interface for Paper and Live Shark Exchange execution."""

    def open_position(
        self,
        *,
        pair: str,
        side: str,
        qty: float,
        ref_price: float,
        stop_loss: float,
    ) -> tuple[float, str | None]:
        """Return (fill_price, sl_order_id)."""
        ...

    def update_stop_loss(
        self,
        *,
        pair: str,
        position_side: str,
        qty: float,
        old_sl_order_id: str | None,
        new_sl: float,
    ) -> str | None:
        """Replace broker SL order and return new sl_order_id."""
        ...


class PaperGoldBroker:
    """Simulated execution on live Shark Exchange XAUUSDT market data."""

    def open_position(
        self,
        *,
        pair: str,
        side: str,
        qty: float,
        ref_price: float,
        stop_loss: float,
    ) -> tuple[float, str | None]:
        sl_id = f"PAPER-SL-{uuid.uuid4().hex[:8].upper()}"
        logger.info(
            "[PAPER] Market %s %s qty=%.4f @ %.2f | Initial SL=%.2f (%s)",
            side,
            pair,
            qty,
            ref_price,
            stop_loss,
            sl_id,
        )
        return ref_price, sl_id

    def update_stop_loss(
        self,
        *,
        pair: str,
        position_side: str,
        qty: float,
        old_sl_order_id: str | None,
        new_sl: float,
    ) -> str | None:
        sl_id = f"PAPER-SL-{uuid.uuid4().hex[:8].upper()}"
        logger.info(
            "[PAPER] Tightened %s %s SL -> %.2f (replaced %s -> %s)",
            position_side,
            pair,
            new_sl,
            old_sl_order_id,
            sl_id,
        )
        return sl_id


class LiveGoldBroker:
    """Live Shark Exchange execution with STOP_MARKET trailing SL orders."""

    def __init__(self, client: SharkClient, margin_asset: str = "USDT") -> None:
        self.client = client
        self.margin_asset = margin_asset

    @staticmethod
    def _extract_order_id(resp: Any) -> str | None:
        if isinstance(resp, dict):
            data = resp.get("data", resp)
            if isinstance(data, dict):
                for key in ("orderId", "order_id", "id"):
                    if data.get(key) is not None:
                        return str(data[key])
        return None

    def open_position(
        self,
        *,
        pair: str,
        side: str,
        qty: float,
        ref_price: float,
        stop_loss: float,
    ) -> tuple[float, str | None]:
        entry_txn = "BUY" if side == "LONG" else "SELL"
        sl_txn = "SELL" if side == "LONG" else "BUY"

        entry_resp = self.client.place_market_order(
            pair=pair,
            side=entry_txn,
            quantity=qty,
            margin_asset=self.margin_asset,
        )
        logger.info("[LIVE] Market %s %s qty=%.4f resp=%s", entry_txn, pair, qty, entry_resp)

        sl_resp = self.client.place_stop_loss_order(
            pair=pair,
            side=sl_txn,
            quantity=qty,
            stop_price=stop_loss,
            margin_asset=self.margin_asset,
        )
        sl_id = self._extract_order_id(sl_resp)
        logger.info("[LIVE] Placed Initial STOP_MARKET SL=%.2f (orderId=%s)", stop_loss, sl_id)
        return ref_price, sl_id

    def update_stop_loss(
        self,
        *,
        pair: str,
        position_side: str,
        qty: float,
        old_sl_order_id: str | None,
        new_sl: float,
    ) -> str | None:
        if old_sl_order_id:
            try:
                self.client.cancel_order(pair=pair, order_id=old_sl_order_id)
            except Exception as exc:
                logger.warning("[LIVE] Failed to cancel old SL order %s: %s", old_sl_order_id, exc)

        sl_txn = "SELL" if position_side == "LONG" else "BUY"
        sl_resp = self.client.place_stop_loss_order(
            pair=pair,
            side=sl_txn,
            quantity=qty,
            stop_price=new_sl,
            margin_asset=self.margin_asset,
        )
        new_sl_id = self._extract_order_id(sl_resp)
        logger.info("[LIVE] Tightened STOP_MARKET SL -> %.2f (new orderId=%s)", new_sl, new_sl_id)
        return new_sl_id
