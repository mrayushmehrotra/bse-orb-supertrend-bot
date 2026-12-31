"""Execution adapters and JSON ledger for Shark Exchange US Stock USDT Perpetuals."""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from shark_us.shark_api import SharkClient

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class USTradeRecord:
    """Completed US Stock Perpetual trade stored in JSON."""

    trade_id: str
    mode: str
    pair: str
    side: str
    qty: float
    entry_price: float
    entry_time_ny: str
    sl_price: float
    tp_price: float
    exit_price: float
    exit_time_ny: str
    pnl_usdt: float
    r_multiple: float
    exit_reason: str


class USStockLedger:
    """Persists US Stock Perpetuals PnL and trades to logs/<mode>_us_stocks_trades.json."""

    def __init__(self, log_dir: Path, mode: str, starting_equity_usdt: float = 100.0) -> None:
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.mode = mode.upper()
        self.json_path = self.log_dir / f"{mode.lower()}_us_stocks_trades.json"
        self.starting_equity_usdt = float(starting_equity_usdt)
        self.trades: list[dict[str, Any]] = []
        self.open_positions: dict[str, dict[str, Any]] = {}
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
                if isinstance(data.get("open_positions"), dict):
                    self.open_positions = data["open_positions"]
        except (OSError, json.JSONDecodeError, ValueError):
            pass

    def has_traded_on_date(self, pair: str, ny_date_str: str) -> bool:
        """Return True if pair already entered or completed a trade on ny_date_str (YYYY-MM-DD)."""
        for t in self.trades:
            if t.get("pair") == pair and str(t.get("entry_time_ny", "")).startswith(ny_date_str):
                return True
        for snap in self.open_positions.values():
            if isinstance(snap, dict) and snap.get("pair") == pair:
                return True
        return False

    @property
    def total_pnl_usdt(self) -> float:
        return round(sum(float(t.get("pnl_usdt", 0.0)) for t in self.trades), 4)

    @property
    def current_equity_usdt(self) -> float:
        return round(self.starting_equity_usdt + self.total_pnl_usdt, 4)

    def set_open_position(self, pair: str, snapshot: dict[str, Any] | None) -> None:
        if snapshot is None:
            self.open_positions.pop(pair, None)
        else:
            self.open_positions[pair] = snapshot
        self._save()

    def record_trade(self, trade: USTradeRecord) -> None:
        self.trades.append(asdict(trade))
        self.open_positions.pop(trade.pair, None)
        self._save()

    def _save(self) -> None:
        wins = sum(1 for t in self.trades if float(t.get("pnl_usdt", 0.0)) > 0)
        losses = sum(1 for t in self.trades if float(t.get("pnl_usdt", 0.0)) < 0)
        payload = {
            "mode": self.mode,
            "strategy": "NY ORB 1:1 R (US Stock USDT Perpetuals)",
            "starting_equity_usdt": round(self.starting_equity_usdt, 4),
            "current_equity_usdt": self.current_equity_usdt,
            "total_pnl_usdt": self.total_pnl_usdt,
            "total_trades": len(self.trades),
            "winning_trades": wins,
            "losing_trades": losses,
            "last_updated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "open_positions": self.open_positions,
            "trades": self.trades,
        }
        self.json_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class USBroker(Protocol):
    """Unified interface for Paper and Live Shark Exchange execution."""

    def open_position(
        self,
        *,
        pair: str,
        side: str,
        qty: float,
        ref_price: float,
        sl_price: float,
        tp_price: float,
    ) -> float: ...

    def close_position(
        self,
        *,
        pair: str,
        position_side: str,
        qty: float,
        ref_price: float,
        reason: str,
    ) -> float: ...


class PaperUSBroker:
    """Simulated execution using live Shark Exchange market data."""

    def open_position(
        self,
        *,
        pair: str,
        side: str,
        qty: float,
        ref_price: float,
        sl_price: float,
        tp_price: float,
    ) -> float:
        oid = f"PAPER-{uuid.uuid4().hex[:8].upper()}"
        logger.info(
            "[PAPER] %s %s qty=%.2f @ %.2f | SL=%.2f | TP=%.2f (1:1 R) | id=%s",
            side,
            pair,
            qty,
            ref_price,
            sl_price,
            tp_price,
            oid,
        )
        return ref_price

    def close_position(
        self,
        *,
        pair: str,
        position_side: str,
        qty: float,
        ref_price: float,
        reason: str,
    ) -> float:
        logger.info("[PAPER] Close %s %s qty=%.2f @ %.2f (%s)", position_side, pair, qty, ref_price, reason)
        return ref_price


class LiveUSBroker:
    """Live Shark Exchange execution with Market entry + 1:1 R TP/SL management."""

    def __init__(self, client: SharkClient, margin_asset: str = "INR") -> None:
        self.client = client
        self.margin_asset = margin_asset

    def open_position(
        self,
        *,
        pair: str,
        side: str,
        qty: float,
        ref_price: float,
        sl_price: float,
        tp_price: float,
    ) -> float:
        entry_txn = "BUY" if side == "LONG" else "SELL"

        resp = self.client.place_market_order(
            pair=pair,
            side=entry_txn,
            quantity=qty,
            reduce_only=False,
            margin_asset=self.margin_asset,
            stop_loss_price=sl_price,
            take_profit_price=tp_price,
        )
        logger.info(
            "[LIVE] Market %s %s qty=%.2f | SL=%.2f | TP=%.2f | resp=%s",
            entry_txn,
            pair,
            qty,
            sl_price,
            tp_price,
            resp,
        )
        return float(resp.get("price") or ref_price)

    def close_position(
        self,
        *,
        pair: str,
        position_side: str,
        qty: float,
        ref_price: float,
        reason: str,
    ) -> float:
        exit_txn = "SELL" if position_side == "LONG" else "BUY"
        resp = self.client.place_market_order(
            pair=pair,
            side=exit_txn,
            quantity=qty,
            reduce_only=True,
            margin_asset=self.margin_asset,
        )
        logger.info("[LIVE] Closed %s %s qty=%.2f (%s) resp=%s", position_side, pair, qty, reason, resp)
        return float(resp.get("price") or ref_price)
