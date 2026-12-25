"""Market data feed interfaces and MetaTrader 5 (SharkFunded) adapter."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Bar1H:
    """1-hour OHLC bar with open timestamp in UTC epoch seconds."""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class TickQuote:
    """Current bid/ask quote and spread in pips."""

    bid: float
    ask: float
    ts: int

    def spread_pips(self, pip_size: float = 0.01) -> float:
        return (self.ask - self.bid) / pip_size


class DataFeed(Protocol):
    """Abstract 1H bar and live tick provider."""

    def get_h1_bars(self, symbol: str, count: int = 50) -> list[Bar1H]: ...
    def get_tick(self, symbol: str) -> TickQuote: ...


class MT5DataFeed:
    """MetaTrader 5 live data feed with retry/backoff."""

    def __init__(self, login: int, password: str, server: str) -> None:
        try:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "MetaTrader5 Python package is required for LIVE mode (pip install MetaTrader5 on Windows/Wine MT5)."
            ) from exc

        self.mt5 = mt5
        self.login = login
        self.password = password
        self.server = server
        self._connect()

    def _connect(self) -> None:
        ok = self.mt5.initialize(
            login=self.login,
            password=self.password,
            server=self.server,
        )
        if not ok:
            err = self.mt5.last_error()
            raise RuntimeError(f"MT5 initialize failed for {self.login}@{self.server}: {err}")
        logger.info("Connected to MT5 account %d @ %s", self.login, self.server)

    def ensure_symbol(self, symbol: str) -> None:
        info = self.mt5.symbol_info(symbol)
        if info is None or not info.visible:
            if not self.mt5.symbol_select(symbol, True):
                raise RuntimeError(f"Failed to select MT5 symbol '{symbol}'")

    def get_h1_bars(self, symbol: str, count: int = 50) -> list[Bar1H]:
        self.ensure_symbol(symbol)
        for attempt in range(1, 4):
            rates: Any = self.mt5.copy_rates_from_pos(symbol, self.mt5.TIMEFRAME_H1, 0, count)
            if rates is not None and len(rates) > 0:
                bars = [
                    Bar1H(
                        ts=int(r["time"]),
                        open=float(r["open"]),
                        high=float(r["high"]),
                        low=float(r["low"]),
                        close=float(r["close"]),
                        volume=float(r["tick_volume"]),
                    )
                    for r in rates
                ]
                bars.sort(key=lambda b: b.ts)
                return bars
            time.sleep(1.0 * attempt)
        raise RuntimeError(f"MT5 copy_rates_from_pos failed for {symbol}: {self.mt5.last_error()}")

    def get_tick(self, symbol: str) -> TickQuote:
        self.ensure_symbol(symbol)
        for attempt in range(1, 4):
            tick = self.mt5.symbol_info_tick(symbol)
            if tick is not None:
                return TickQuote(bid=float(tick.bid), ask=float(tick.ask), ts=int(tick.time))
            time.sleep(0.5 * attempt)
        raise RuntimeError(f"MT5 symbol_info_tick failed for {symbol}: {self.mt5.last_error()}")
