"""INDstocks REST API client for BSE market data and order execution."""

from __future__ import annotations

import csv
import io
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from bot.indicators import Candle

IST = timezone(timedelta(hours=5, minutes=30))
logger = logging.getLogger(__name__)


class INDstocksAPIError(RuntimeError):
    """Raised when INDstocks API returns an error or unexpected payload."""


@dataclass(frozen=True)
class InstrumentInfo:
    """Resolved BSE equity instrument details."""

    exchange: str
    security_id: str
    trading_symbol: str

    @property
    def scrip_code(self) -> str:
        """INDstocks scrip-codes format: BSE_<security_id>."""
        return f"{self.exchange}_{self.security_id}"


class INDstocksClient:
    """Lightweight REST client for api.indstocks.com."""

    def __init__(
        self,
        access_token: str,
        base_url: str = "https://api.indstocks.com",
        cache_dir: Path = Path("logs"),
        timeout: int = 15,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.session = requests.Session()
        self.session.headers.update(
            {
                "Authorization": access_token,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        retries: int = 3,
        expect_json: bool = True,
    ) -> Any:
        """Execute HTTP request with simple exponential backoff on transient failures."""
        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None

        for attempt in range(1, retries + 1):
            try:
                resp = self.session.request(
                    method=method,
                    url=url,
                    params=params,
                    json=json_body,
                    timeout=self.timeout,
                )
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    wait = 1.5 * attempt
                    logger.warning(
                        "HTTP %s from %s (attempt %d/%d), retrying in %.1fs",
                        resp.status_code,
                        path,
                        attempt,
                        retries,
                        wait,
                    )
                    time.sleep(wait)
                    continue

                if resp.status_code >= 400:
                    raise INDstocksAPIError(
                        f"INDstocks API {method} {path} failed ({resp.status_code}): {resp.text[:300]}"
                    )

                if not expect_json:
                    return resp.text

                payload = resp.json()
                if isinstance(payload, dict) and payload.get("status") == "error":
                    raise INDstocksAPIError(f"API error on {path}: {payload}")
                return payload

            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt < retries:
                    wait = 1.5 * attempt
                    logger.warning(
                        "Request error on %s (attempt %d/%d): %s; retrying in %.1fs",
                        path,
                        attempt,
                        retries,
                        exc,
                        wait,
                    )
                    time.sleep(wait)
                else:
                    raise INDstocksAPIError(f"Request failed for {path}: {exc}") from exc

        raise INDstocksAPIError(f"Request failed for {path}: {last_exc}")

    def fetch_instruments_csv(self, source: str = "equity", force_refresh: bool = False) -> str:
        """Fetch instruments CSV from /market/instruments?source=equity with daily local cache."""
        cache_file = self.cache_dir / f"instruments_{source}.csv"
        today_str = datetime.now(IST).strftime("%Y-%m-%d")

        if not force_refresh and cache_file.exists():
            mtime_date = datetime.fromtimestamp(cache_file.stat().st_mtime, tz=IST).strftime("%Y-%m-%d")
            if mtime_date == today_str:
                return cache_file.read_text(encoding="utf-8", errors="replace")

        csv_text = self._request(
            "GET",
            "/market/instruments",
            params={"source": source},
            expect_json=False,
        )
        cache_file.write_text(csv_text, encoding="utf-8")
        return csv_text

    def resolve_instrument(
        self,
        symbol_or_id: str,
        explicit_security_id: str | None = None,
        preferred_exchange: str | None = None,
    ) -> InstrumentInfo:
        """Resolve an equity symbol (e.g. BSE, RELIANCE) or security_id across NSE/BSE.

        Supports optional exchange prefix like 'NSE:BSE' or 'BSE:500325'.
        """
        raw = symbol_or_id.strip().upper()
        if ":" in raw:
            exch_prefix, target = raw.split(":", 1)
            preferred_exchange = exch_prefix.strip()
        else:
            target = raw

        if explicit_security_id:
            return InstrumentInfo(
                exchange=preferred_exchange or "BSE",
                security_id=explicit_security_id.strip(),
                trading_symbol=target,
            )

        matches: list[InstrumentInfo] = []
        try:
            csv_text = self.fetch_instruments_csv(source="equity")
            reader = csv.DictReader(io.StringIO(csv_text))
            for row in reader:
                norm = {k.strip().upper(): (v or "").strip() for k, v in row.items() if k}
                exch = (norm.get("EXCH") or norm.get("EXCHANGE") or "").upper()
                if exch not in ("NSE", "BSE"):
                    continue
                if preferred_exchange and exch != preferred_exchange:
                    continue

                sec_id = (
                    norm.get("SECURITY_ID")
                    or norm.get("SEM_SMST_SECURITY_ID")
                    or norm.get("TOKEN")
                    or ""
                )
                tsym = (
                    norm.get("TRADING_SYMBOL")
                    or norm.get("SEM_TRADING_SYMBOL")
                    or norm.get("SYMBOL")
                    or norm.get("CUSTOM_SYMBOL")
                    or ""
                ).upper()

                if target == sec_id or target == tsym or tsym.startswith(f"{target}-"):
                    matches.append(
                        InstrumentInfo(
                            exchange=exch,
                            security_id=sec_id,
                            trading_symbol=tsym or target,
                        )
                    )
        except Exception as exc:
            logger.warning("Instrument CSV lookup failed (%s); checking numeric fallback.", exc)

        if matches:
            # Prefer exact symbol match on NSE first (e.g. 'BSE' Ltd. is listed on NSE), then BSE
            for exch_pref in ([preferred_exchange] if preferred_exchange else ["NSE", "BSE"]):
                for m in matches:
                    if m.exchange == exch_pref and m.trading_symbol == target:
                        return m
            return matches[0]

        if target.isdigit():
            return InstrumentInfo(
                exchange=preferred_exchange or "BSE",
                security_id=target,
                trading_symbol=target,
            )

        raise INDstocksAPIError(
            f"Could not find equity instrument for '{symbol_or_id}'. "
            "Pass --security-id explicitly or prefix with NSE:/BSE: (e.g. NSE:BSE)."
        )

    def resolve_bse_instrument(
        self,
        symbol_or_id: str,
        explicit_security_id: str | None = None,
    ) -> InstrumentInfo:
        """Backward-compatible wrapper for resolve_instrument."""
        return self.resolve_instrument(symbol_or_id, explicit_security_id=explicit_security_id)

    def get_historical_candles(
        self,
        scrip_code: str,
        interval: str,
        start_ms: int,
        end_ms: int,
    ) -> list[Candle]:
        """Fetch historical OHLCV candles from /market/historical/{interval}."""
        payload = self._request(
            "GET",
            f"/market/historical/{interval}",
            params={
                "scrip-codes": scrip_code,
                "start_time": start_ms,
                "end_time": end_ms,
            },
        )
        raw_candles = self._extract_candle_list(payload, scrip_code)
        candles: list[Candle] = []
        for item in raw_candles:
            if isinstance(item, dict):
                ts = int(item.get("ts") or item.get("timestamp") or 0)
                if ts > 10_000_000_000:  # convert ms to sec if needed
                    ts //= 1000
                candles.append(
                    Candle(
                        ts=ts,
                        open=float(item.get("o") or item.get("open")),
                        high=float(item.get("h") or item.get("high")),
                        low=float(item.get("l") or item.get("low")),
                        close=float(item.get("c") or item.get("close")),
                        volume=float(item.get("v") or item.get("volume") or 0.0),
                    )
                )
            elif isinstance(item, (list, tuple)) and len(item) >= 5:
                ts = int(item[0])
                if ts > 10_000_000_000:
                    ts //= 1000
                candles.append(
                    Candle(
                        ts=ts,
                        open=float(item[1]),
                        high=float(item[2]),
                        low=float(item[3]),
                        close=float(item[4]),
                        volume=float(item[5]) if len(item) > 5 else 0.0,
                    )
                )

        candles.sort(key=lambda c: c.ts)
        return candles

    @staticmethod
    def _extract_candle_list(payload: Any, scrip_code: str) -> list[Any]:
        """Handle possible INDstocks historical response envelope shapes."""
        if isinstance(payload, list):
            return payload
        if not isinstance(payload, dict):
            return []

        data = payload.get("data", payload)
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            if "candles" in data and isinstance(data["candles"], list):
                return data["candles"]
            if scrip_code in data:
                inner = data[scrip_code]
                if isinstance(inner, list):
                    return inner
                if isinstance(inner, dict) and isinstance(inner.get("candles"), list):
                    return inner["candles"]
            for val in data.values():
                if isinstance(val, list):
                    return val
                if isinstance(val, dict) and isinstance(val.get("candles"), list):
                    return val["candles"]
        return []

    def get_ltp(self, scrip_code: str) -> float:
        """Fetch Last Traded Price via /market/quotes/ltp."""
        payload = self._request(
            "GET",
            "/market/quotes/ltp",
            params={"scrip-codes": scrip_code},
        )
        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict):
            if scrip_code in data and isinstance(data[scrip_code], dict):
                entry = data[scrip_code]
                for key in ("ltp", "last_price", "live_price", "price"):
                    if key in entry:
                        return float(entry[key])
            for key in ("ltp", "last_price", "live_price", "price"):
                if key in data:
                    return float(data[key])
            for val in data.values():
                if isinstance(val, dict):
                    for key in ("ltp", "last_price", "live_price", "price"):
                        if key in val:
                            return float(val[key])
        raise INDstocksAPIError(f"Could not parse LTP for {scrip_code} from: {payload}")

    def place_order(
        self,
        *,
        security_id: str,
        txn_type: str,
        qty: int,
        product: str,
        exchange: str = "BSE",
        order_type: str = "MARKET",
        limit_price: float | None = None,
        algo_id: str = "9999999999999999",
        trading_symbol: str | None = None,
    ) -> dict[str, Any]:
        """Place an equity order via POST /order."""
        body: dict[str, Any] = {
            "txn_type": txn_type,
            "exchange": exchange,
            "segment": "EQUITY",
            "product": product,
            "order_type": order_type,
            "validity": "DAY",
            "security_id": security_id,
            "qty": qty,
            "algo_id": algo_id,
        }
        if order_type == "LIMIT":
            if limit_price is None:
                raise ValueError("limit_price is required for LIMIT orders")
            body["limit_price"] = round(limit_price, 2)

        return self._request("POST", "/order", json_body=body)

    def get_order_book(self) -> Any:
        """Fetch today's order book via GET /order-book."""
        return self._request("GET", "/order-book")

    def get_available_funds(self) -> float | None:
        """Fetch available cash/margin balance via GET /funds. Returns None on parse failure."""
        try:
            payload = self._request("GET", "/funds")
        except Exception as exc:
            logger.warning("Could not fetch wallet funds from /funds: %s", exc)
            return None

        data = payload.get("data", payload) if isinstance(payload, dict) else {}
        if isinstance(data, dict):
            for key in (
                "available_balance",
                "available_cash",
                "available_margin",
                "net_cash",
                "cash",
                "sod_balance",
                "balance",
            ):
                if key in data and data[key] is not None:
                    try:
                        return float(data[key])
                    except (TypeError, ValueError):
                        pass
            for val in data.values():
                if isinstance(val, dict):
                    for key in ("available_balance", "available_cash", "available_margin", "cash", "balance"):
                        if key in val and val[key] is not None:
                            try:
                                return float(val[key])
                            except (TypeError, ValueError):
                                pass
        return None
