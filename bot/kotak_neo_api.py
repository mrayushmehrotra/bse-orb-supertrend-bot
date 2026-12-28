"""Kotak Neo Trade API v2 REST client (pure-Python, Termux-friendly)."""

from __future__ import annotations

import base64
import csv
import hashlib
import hmac
import io
import json
import logging
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

from bot.indicators import Candle
from bot.indstocks_api import IST, InstrumentInfo

logger = logging.getLogger(__name__)
KOTAK_SESSION_FILE = Path.home() / ".kotak_neo_session.json"


def generate_totp(secret_base32: str, interval: int = 30, digits: int = 6) -> str:
    """Pure-Python RFC 6238 TOTP generator (no pyotp dependency needed on Termux)."""
    cleaned = "".join(secret_base32.strip().upper().split())
    padding = "=" * ((8 - len(cleaned) % 8) % 8)
    key = base64.b32decode(cleaned + padding, casefold=True)
    counter = int(time.time()) // interval
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (10**digits)
    return str(code_int).zfill(digits)


class KotakNeoAPIError(RuntimeError):
    """Raised when Kotak Neo API returns an error or authentication fails."""


class KotakNeoClient:
    """Lightweight REST client for Kotak Neo Trade API v2."""

    LOGIN_URL = "https://mis.kotaksecurities.com/login/1.0/tradeApiLogin"
    VALIDATE_URL = "https://mis.kotaksecurities.com/login/1.0/tradeApiValidate"

    def __init__(
        self,
        *,
        access_token: str,
        mobile_number: str,
        ucc: str,
        mpin: str,
        totp: str = "",
        totp_secret: str = "",
        cache_dir: Path = Path("logs"),
        timeout: int = 15,
    ) -> None:
        self.access_token = access_token.strip()
        self.mobile_number = mobile_number.strip()
        self.ucc = ucc.strip()
        self.mpin = mpin.strip()
        self.totp = totp.strip()
        self.totp_secret = totp_secret.strip()
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.timeout = timeout

        self.session = requests.Session()
        self.trading_token: str = ""
        self.trading_sid: str = ""
        self.base_url: str = "https://gw-napi.kotaksecurities.com"
        self._live_bars: dict[str, dict[int, Candle]] = {}
        self._yf_symbol_map: dict[str, str] = {}

        if self.access_token and self.mobile_number and self.ucc and self.mpin:
            if not self._try_reuse_session():
                if not self.totp and self.totp_secret:
                    self.totp = generate_totp(self.totp_secret)
                if self.totp:
                    self.authenticate()

    def _try_reuse_session(self) -> bool:
        """Reuse today's cached Kotak Neo trading session if still valid."""
        if not KOTAK_SESSION_FILE.exists():
            return False
        try:
            data = json.loads(KOTAK_SESSION_FILE.read_text(encoding="utf-8"))
            today_str = datetime.now(IST).strftime("%Y-%m-%d")
            if data.get("date") != today_str or data.get("ucc") != self.ucc:
                return False
            self.trading_token = str(data.get("trading_token", ""))
            self.trading_sid = str(data.get("trading_sid", ""))
            self.base_url = str(data.get("base_url", self.base_url)).rstrip("/")
            if not self.trading_token or not self.trading_sid:
                return False
            if self.get_available_funds() is not None:
                logger.info("Reused active Kotak Neo session for today (UCC=%s).", self.ucc)
                return True
        except Exception:
            pass
        return False

    def _save_session(self) -> None:
        try:
            import os

            KOTAK_SESSION_FILE.write_text(
                json.dumps(
                    {
                        "date": datetime.now(IST).strftime("%Y-%m-%d"),
                        "ucc": self.ucc,
                        "trading_token": self.trading_token,
                        "trading_sid": self.trading_sid,
                        "base_url": self.base_url,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.chmod(KOTAK_SESSION_FILE, 0o600)
        except OSError:
            pass

    def authenticate(self) -> None:
        """Perform 2-step Kotak Neo TOTP + MPIN authentication."""
        login_headers = {
            "Authorization": self.access_token,
            "neo-fin-key": "neotradeapi",
            "Content-Type": "application/json",
        }
        login_body = {
            "mobileNumber": self.mobile_number,
            "ucc": self.ucc,
            "totp": self.totp,
        }
        resp = self.session.post(
            self.LOGIN_URL,
            headers=login_headers,
            json=login_body,
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise KotakNeoAPIError(f"Kotak Neo TOTP login failed ({resp.status_code}): {resp.text[:300]}")
        login_data = resp.json().get("data", resp.json())
        view_token = str(login_data.get("token", ""))
        view_sid = str(login_data.get("sid", ""))
        if not view_token or not view_sid:
            raise KotakNeoAPIError(f"Kotak Neo TOTP login missing token/sid: {resp.text[:300]}")

        val_headers = {
            "Authorization": self.access_token,
            "neo-fin-key": "neotradeapi",
            "sid": view_sid,
            "Auth": view_token,
            "Content-Type": "application/json",
        }
        resp2 = self.session.post(
            self.VALIDATE_URL,
            headers=val_headers,
            json={"mpin": self.mpin},
            timeout=self.timeout,
        )
        if resp2.status_code >= 400:
            raise KotakNeoAPIError(f"Kotak Neo MPIN validation failed ({resp2.status_code}): {resp2.text[:300]}")

        val_data = resp2.json().get("data", resp2.json())
        self.trading_token = str(val_data.get("token", ""))
        self.trading_sid = str(val_data.get("sid", ""))
        if val_data.get("baseUrl"):
            self.base_url = str(val_data["baseUrl"]).rstrip("/")

        if not self.trading_token or not self.trading_sid:
            raise KotakNeoAPIError(f"Kotak Neo MPIN validate missing session tokens: {resp2.text[:300]}")

        self._save_session()
        logger.info("Kotak Neo authenticated (UCC=%s, baseUrl=%s)", self.ucc, self.base_url)

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Auth": self.trading_token,
            "Sid": self.trading_sid,
            "neo-fin-key": "neotradeapi",
            "accept": "application/json",
        }

    def _fetch_scrip_master_csv(self, segment: str = "nse_cm") -> str:
        cache_file = self.cache_dir / f"kotak_scrip_{segment}.csv"
        today_str = datetime.now(IST).strftime("%Y-%m-%d")
        if cache_file.exists():
            mtime_date = datetime.fromtimestamp(cache_file.stat().st_mtime, tz=IST).strftime("%Y-%m-%d")
            if mtime_date == today_str:
                return cache_file.read_text(encoding="utf-8", errors="replace")

        url = f"{self.base_url}/script-details/1.0/masterscrip/file-paths"
        resp = self.session.get(
            url,
            headers={"Authorization": self.access_token},
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise KotakNeoAPIError(f"Kotak scrip master paths failed ({resp.status_code}): {resp.text[:300]}")

        paths_data = resp.json().get("data", resp.json())
        file_paths = paths_data.get("filesPaths", []) if isinstance(paths_data, dict) else []
        target_url = next((p for p in file_paths if segment in str(p).lower()), None)
        if not target_url:
            raise KotakNeoAPIError(f"Could not find {segment} CSV in Kotak masterscrip paths: {file_paths}")

        csv_resp = self.session.get(target_url, timeout=30)
        if csv_resp.status_code >= 400:
            raise KotakNeoAPIError(f"Failed downloading Kotak scrip CSV ({csv_resp.status_code})")
        cache_file.write_text(csv_resp.text, encoding="utf-8")
        return csv_resp.text

    def resolve_instrument(
        self,
        symbol_or_id: str,
        explicit_security_id: str | None = None,
    ) -> InstrumentInfo:
        """Resolve an NSE/BSE equity symbol (e.g. ADANIPOWER, BSE) from Kotak Neo scrip master."""
        target = symbol_or_id.strip().upper()
        if ":" in target:
            exch_pref, sym = target.split(":", 1)
            segments = ["bse_cm"] if exch_pref == "BSE" else ["nse_cm"]
        else:
            sym = target
            segments = ["nse_cm", "bse_cm"]

        if explicit_security_id:
            exch = "BSE" if segments[0] == "bse_cm" else "NSE"
            return InstrumentInfo(exchange=exch, security_id=explicit_security_id.strip(), trading_symbol=sym)

        for seg in segments:
            try:
                csv_text = self._fetch_scrip_master_csv(seg)
                reader = csv.DictReader(io.StringIO(csv_text))
                for row in reader:
                    norm = {k.strip(): (v or "").strip() for k, v in row.items() if k}
                    p_sym = norm.get("pSymbolName", "").upper()
                    p_trd = norm.get("pTrdSymbol", "").upper()
                    p_tok = norm.get("pSymbol", "")
                    if sym in (p_sym, p_trd, p_tok) or p_trd == f"{sym}-EQ":
                        exch = "BSE" if seg == "bse_cm" else "NSE"
                        inst = InstrumentInfo(
                            exchange=exch,
                            security_id=p_tok or sym,
                            trading_symbol=p_trd or sym,
                        )
                        self._yf_symbol_map[inst.scrip_code] = p_sym or sym
                        return inst
            except Exception as exc:
                logger.warning("Kotak scrip lookup failed for %s (%s): %s", sym, seg, exc)

        # Clean fallback for standard NSE symbols
        return InstrumentInfo(exchange="NSE", security_id=sym, trading_symbol=f"{sym}-EQ")

    def get_ltp(self, scrip_code: str) -> float:
        """Fetch live LTP via Kotak Neo quotes/neosymbol endpoint."""
        # scrip_code format: NSE_17388 or BSE_500325
        if "_" in scrip_code:
            exch, tok = scrip_code.split("_", 1)
            seg = "bse_cm" if exch.upper() == "BSE" else "nse_cm"
        else:
            seg, tok = "nse_cm", scrip_code

        url = f"{self.base_url}/script-details/1.0/quotes/neosymbol/{seg}|{tok}/ltp"
        resp = self.session.get(
            url,
            headers={"Authorization": self.access_token},
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise KotakNeoAPIError(f"Kotak LTP failed ({resp.status_code}): {resp.text[:250]}")

        payload = resp.json()
        items = payload if isinstance(payload, list) else payload.get("data", [payload])
        if isinstance(items, list) and items:
            entry = items[0]
            if isinstance(entry, dict):
                for key in ("ltp", "last_price", "lastPrice", "lp"):
                    if key in entry and entry[key] is not None:
                        return float(entry[key])
        raise KotakNeoAPIError(f"Could not parse Kotak LTP for {scrip_code}: {payload}")

    def get_available_funds(self) -> float | None:
        """Fetch available cash margin via Kotak Neo /quick/user/limits."""
        url = f"{self.base_url}/quick/user/limits"
        try:
            resp = self.session.post(
                url,
                headers={
                    **self._auth_headers(),
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                data={"jData": json.dumps({"seg": "ALL", "exch": "ALL", "prod": "ALL"})},
                timeout=self.timeout,
            )
            if resp.status_code >= 400:
                return None
            data = resp.json()
            for key in ("Net", "Cash", "collateral", "MarginAvailable", "availableBalance"):
                if key in data and data[key] is not None:
                    return float(data[key])
        except Exception as exc:
            logger.warning("Could not fetch Kotak Neo limits: %s", exc)
        return None

    def get_historical_candles(
        self,
        scrip_code: str,
        interval: str,
        start_ms: int,
        end_ms: int,
    ) -> list[Candle]:
        """Fetch 5m/daily warmup candles + fold in live Kotak Neo LTP ticks into the active bar."""
        is_daily = interval.lower() in ("1day", "1d", "day", "daily")
        tf_min = 1440 if is_daily else int("".join(ch for ch in interval if ch.isdigit()) or "5")
        tf_sec = tf_min * 60
        yf_interval = "1d" if is_daily else f"{tf_min}m"
        yf_range = "3mo" if is_daily else "5d"

        # 1. Warmup from Yahoo Finance public chart (no API key needed)
        sym = self._yf_symbol_map.get(scrip_code) or (scrip_code.split("_", 1)[1] if "_" in scrip_code else scrip_code)
        suffix = ".BO" if scrip_code.startswith("BSE_") else ".NS"
        bars = self._live_bars.setdefault(scrip_code, {})

        if not bars:
            # Map common numeric tokens or use symbol if known
            yf_sym = f"{sym}{suffix}"
            try:
                r = self.session.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{yf_sym}",
                    params={"interval": yf_interval, "range": yf_range},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=10,
                )
                if r.status_code == 200:
                    chart = r.json().get("chart", {}).get("result", [{}])[0]
                    timestamps = chart.get("timestamp", []) or []
                    quote = (chart.get("indicators", {}).get("quote") or [{}])[0]
                    opens = quote.get("open", [])
                    highs = quote.get("high", [])
                    lows = quote.get("low", [])
                    closes = quote.get("close", [])
                    vols = quote.get("volume", [])
                    for idx, ts in enumerate(timestamps):
                        if None in (opens[idx], highs[idx], lows[idx], closes[idx]):
                            continue
                        bars[int(ts)] = Candle(
                            ts=int(ts),
                            open=float(opens[idx]),
                            high=float(highs[idx]),
                            low=float(lows[idx]),
                            close=float(closes[idx]),
                            volume=float(vols[idx] or 0.0) if idx < len(vols) else 0.0,
                        )
            except Exception as exc:
                logger.debug("Yahoo 5m warmup skipped for %s: %s", yf_sym, exc)

        # 2. Fold live Kotak Neo LTP into current 5m bar
        try:
            ltp = self.get_ltp(scrip_code)
            now_ts = int(time.time())
            bucket_ts = (now_ts // tf_sec) * tf_sec
            if bucket_ts in bars:
                prev = bars[bucket_ts]
                bars[bucket_ts] = Candle(
                    ts=bucket_ts,
                    open=prev.open,
                    high=max(prev.high, ltp),
                    low=min(prev.low, ltp),
                    close=ltp,
                    volume=prev.volume,
                )
            else:
                bars[bucket_ts] = Candle(ts=bucket_ts, open=ltp, high=ltp, low=ltp, close=ltp)
        except Exception:
            pass

        result = [c for c in bars.values() if start_ms // 1000 <= c.ts <= end_ms // 1000]
        result.sort(key=lambda c: c.ts)
        return result

    def place_order(
        self,
        *,
        security_id: str,
        txn_type: str,
        qty: int,
        product: str,
        exchange: str = "NSE",
        order_type: str = "MARKET",
        limit_price: float | None = None,
        algo_id: str = "",
        trading_symbol: str | None = None,
    ) -> dict[str, Any]:
        """Place an equity order via Kotak Neo /quick/order/rule/ms/place."""
        exch_seg = "bse_cm" if exchange.upper() == "BSE" else "nse_cm"
        prod_upper = product.upper()
        if prod_upper == "INTRADAY":
            kotak_prod = "MIS"
        elif prod_upper == "MTF":
            kotak_prod = "MTF"
        else:
            kotak_prod = "CNC"
        kotak_otype = "MKT" if order_type.upper() == "MARKET" else "L"
        kotak_txn = "B" if txn_type.upper() == "BUY" else "S"

        jdata = {
            "am": "NO",
            "dq": "0",
            "es": exch_seg,
            "mp": "0",
            "pc": kotak_prod,
            "pf": "N",
            "pr": str(round(limit_price, 2)) if (kotak_otype == "L" and limit_price) else "0",
            "pt": kotak_otype,
            "qt": str(qty),
            "rt": "DAY",
            "tp": "0",
            "ts": trading_symbol or security_id,
            "tt": kotak_txn,
        }
        url = f"{self.base_url}/quick/order/rule/ms/place"
        resp = self.session.post(
            url,
            headers={
                **self._auth_headers(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            data={"jData": json.dumps(jdata)},
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise KotakNeoAPIError(f"Kotak place_order failed ({resp.status_code}): {resp.text[:300]}")
        payload = resp.json()
        if str(payload.get("stat", "")).lower() not in ("ok", "success", ""):
            raise KotakNeoAPIError(f"Kotak order rejected: {payload}")
        return {"order_id": payload.get("nOrdNo") or payload.get("order_id") or "KOTAK-OK", "raw": payload}

    def get_open_mtf_position(self, trading_symbol: str) -> dict[str, float | int] | None:
        """Fetch open MTF net-buy position for trading_symbol via GET /quick/user/positions."""
        target = trading_symbol.upper().replace("-EQ", "").strip()
        try:
            resp = self.session.get(
                f"{self.base_url}/quick/user/positions",
                headers=self._auth_headers(),
                timeout=self.timeout,
            )
            if resp.status_code >= 400:
                return None
            payload = resp.json()
            rows = payload.get("data") if isinstance(payload, dict) else payload
            if not isinstance(rows, list):
                return None
            for row in rows:
                if not isinstance(row, dict):
                    continue
                prod = str(row.get("prod") or row.get("pc") or "").upper()
                if prod != "MTF":
                    continue
                sym = str(row.get("trdSym") or row.get("sym") or "").upper().replace("-EQ", "").strip()
                if sym != target:
                    continue
                buy_qty = int(float(row.get("flBuyQty") or row.get("buyQty") or 0))
                sell_qty = int(float(row.get("flSellQty") or row.get("sellQty") or 0))
                net_qty = buy_qty - sell_qty
                if net_qty <= 0:
                    continue
                buy_amt = float(row.get("buyAmt") or 0.0)
                avg_px = (buy_amt / buy_qty) if buy_qty > 0 and buy_amt > 0 else float(row.get("avgPrc") or 0.0)
                return {"qty": net_qty, "entry_price": round(avg_px, 2)}
        except Exception as exc:
            logger.debug("Could not fetch Kotak Neo MTF positions: %s", exc)
        return None
