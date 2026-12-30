"""Shark Exchange REST API client for US Stock USDT perpetuals."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from typing import Any

import requests

from bot.indicators import Candle

logger = logging.getLogger(__name__)


class SharkAPIError(RuntimeError):
    """Raised when Shark Exchange API returns an error."""


class SharkClient:
    """REST client for https://api.sharkexchange.in."""

    def __init__(
        self,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = "https://api.sharkexchange.in",
        timeout: int = 15,
    ) -> None:
        self.api_key = api_key.strip()
        self.api_secret = api_secret.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({"Content-Type": "application/json"})

    def _sign(self, payload_str: str) -> str:
        if not self.api_secret:
            raise SharkAPIError("Shark Exchange API Secret is required for authenticated requests.")
        return hmac.new(
            self.api_secret.encode("utf-8"),
            payload_str.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

    def _post_public(self, path: str, body: dict[str, Any], retries: int = 3) -> Any:
        url = f"{self.base_url}{path}"
        last_exc: Exception | None = None
        for attempt in range(1, retries + 1):
            try:
                resp = self.session.post(url, json=body, timeout=self.timeout)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(1.5 * attempt)
                    continue
                if resp.status_code >= 400:
                    raise SharkAPIError(f"Shark POST {path} failed ({resp.status_code}): {resp.text[:300]}")
                return resp.json()
            except (requests.RequestException, ValueError) as exc:
                last_exc = exc
                if attempt < retries:
                    time.sleep(1.5 * attempt)
                else:
                    raise SharkAPIError(f"Shark POST {path} error: {exc}") from exc
        raise SharkAPIError(f"Shark POST {path} error: {last_exc}")

    def _signed_request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any],
        retries: int = 3,
    ) -> Any:
        if not self.api_key or not self.api_secret:
            raise SharkAPIError("Shark Exchange API Key and Secret are required.")

        for attempt in range(1, retries + 1):
            body = dict(payload)
            body["timestamp"] = int(time.time() * 1000)
            url = f"{self.base_url}{path}"

            if method.upper() == "GET":
                qs = "&".join(f"{k}={v}" for k, v in sorted(body.items()))
                sig = self._sign(qs)
                headers = {"api-key": self.api_key, "signature": sig}
                req_kwargs: dict[str, Any] = {"url": f"{url}?{qs}", "headers": headers}
            else:
                payload_str = json.dumps(body, separators=(",", ":"), sort_keys=True)
                sig = self._sign(payload_str)
                headers = {
                    "api-key": self.api_key,
                    "signature": sig,
                    "Content-Type": "application/json",
                }
                req_kwargs = {"url": url, "data": payload_str, "headers": headers}

            try:
                resp = self.session.request(method.upper(), timeout=self.timeout, **req_kwargs)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries:
                    time.sleep(1.5 * attempt)
                    continue
                if resp.status_code >= 400:
                    raise SharkAPIError(f"Shark {method} {path} failed ({resp.status_code}): {resp.text[:300]}")
                return resp.json()
            except (requests.RequestException, ValueError) as exc:
                if attempt < retries:
                    time.sleep(1.5 * attempt)
                else:
                    raise SharkAPIError(f"Shark {method} {path} error: {exc}") from exc
        raise SharkAPIError(f"Shark {method} {path} failed after retries")

    def get_klines(
        self,
        pair: str,
        interval: str = "5m",
        limit: int = 250,
    ) -> list[Candle]:
        """Fetch OHLCV candles from POST /v1/market/klines."""
        raw = self._post_public(
            "/v1/market/klines",
            {"pair": pair, "interval": interval, "limit": limit},
        )
        items = raw.get("data", raw) if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            raise SharkAPIError(f"Unexpected klines response: {raw}")

        candles: list[Candle] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            ts = int(item.get("startTime") or item.get("ts") or 0)
            if ts > 10_000_000_000:
                ts //= 1000
            candles.append(
                Candle(
                    ts=ts,
                    open=float(item["open"]),
                    high=float(item["high"]),
                    low=float(item["low"]),
                    close=float(item["close"]),
                    volume=float(item.get("volume", 0.0)),
                )
            )
        candles.sort(key=lambda c: c.ts)
        return candles

    def set_leverage(self, pair: str, leverage: int) -> dict[str, Any]:
        """Set contract leverage via POST /v1/exchange/update/leverage."""
        return self._signed_request(
            "POST",
            "/v1/exchange/update/leverage",
            {"contractName": pair, "leverage": int(leverage)},
        )

    def place_market_order(
        self,
        *,
        pair: str,
        side: str,
        quantity: float,
        reduce_only: bool = False,
        margin_asset: str = "USDT",
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        """Place a MARKET futures order (with optional native SL/TP) via POST /v1/order/place-order."""
        body: dict[str, Any] = {
            "symbol": pair,
            "side": side,
            "type": "MARKET",
            "quantity": quantity,
            "reduceOnly": reduce_only,
            "marginAsset": margin_asset,
            "placeType": "ORDER_FORM",
        }
        if stop_loss_price is not None:
            body["stopLossPrice"] = round(stop_loss_price, 2)
        if take_profit_price is not None:
            body["takeProfitPrice"] = round(take_profit_price, 2)
        return self._signed_request(
            "POST",
            "/v1/order/place-order",
            body,
        )

    def place_stop_loss_order(
        self,
        *,
        pair: str,
        side: str,
        quantity: float,
        stop_price: float,
        margin_asset: str = "USDT",
    ) -> dict[str, Any]:
        """Place a STOP_MARKET SL order via POST /v1/order/place-order."""
        return self._signed_request(
            "POST",
            "/v1/order/place-order",
            {
                "symbol": pair,
                "side": side,
                "type": "STOP_MARKET",
                "quantity": quantity,
                "stopPrice": round(stop_price, 2),
                "reduceOnly": True,
                "marginAsset": margin_asset,
                "placeType": "ORDER_FORM",
            },
        )

    def place_take_profit_order(
        self,
        *,
        pair: str,
        side: str,
        quantity: float,
        tp_price: float,
        margin_asset: str = "USDT",
    ) -> dict[str, Any]:
        """Place a reduce-only LIMIT take-profit order via POST /v1/order/place-order."""
        return self._signed_request(
            "POST",
            "/v1/order/place-order",
            {
                "symbol": pair,
                "side": side,
                "type": "LIMIT",
                "quantity": quantity,
                "price": round(tp_price, 2),
                "reduceOnly": True,
                "marginAsset": margin_asset,
                "placeType": "ORDER_FORM",
            },
        )

    def get_open_orders(self, pair: str) -> Any:
        """Fetch active open orders via GET /v1/order/open-orders."""
        return self._signed_request("GET", "/v1/order/open-orders", {"symbol": pair})
