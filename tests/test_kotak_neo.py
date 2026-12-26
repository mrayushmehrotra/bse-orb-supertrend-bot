"""Unit tests for Kotak Neo API v2 client and pre-open broker selection."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from bot.config import load_configs_interactive
from bot.kotak_neo_api import KotakNeoClient, generate_totp


class TestKotakNeo(unittest.TestCase):
    def test_pure_python_totp_generator(self) -> None:
        code = generate_totp("JBSWY3DPEHPK3PXP")
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

    def test_preopen_defaults_to_kotak_neo(self) -> None:
        with (
            patch("builtins.input", side_effect=["", "dual", "+919876543210", "UCC123", "123456", "yes"]),
            patch("getpass.getpass", side_effect=["consumer_key_abc", "654321"]),
            patch("bot.config._load_saved_kotak_creds", return_value={}),
            patch("bot.config.load_dotenv"),
        ):
            cfgs = load_configs_interactive([])
            self.assertEqual(len(cfgs), 2)
            self.assertEqual(cfgs[0].broker_provider, "kotak_neo")
            self.assertEqual(cfgs[0].symbol, "ADANIPOWER")
            self.assertEqual(cfgs[1].broker_provider, "kotak_neo")
            self.assertEqual(cfgs[1].symbol, "BSE")

    def test_auth_resolve_funds_and_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)

            def fake_post(url: str, **kwargs):  # type: ignore[no-untyped-def]
                resp = MagicMock()
                resp.status_code = 200
                if "tradeApiLogin" in url:
                    resp.json.return_value = {"data": {"token": "view_tok", "sid": "view_sid"}}
                elif "tradeApiValidate" in url:
                    resp.json.return_value = {
                        "data": {"token": "trd_tok", "sid": "trd_sid", "baseUrl": "https://gw-napi.kotaksecurities.com"}
                    }
                elif "/quick/user/limits" in url:
                    resp.json.return_value = {"Net": "18500.50"}
                elif "/quick/order/rule/ms/place" in url:
                    jdata = json.loads(kwargs["data"]["jData"])
                    resp.json.return_value = {"stat": "Ok", "nOrdNo": f"KN-{jdata['es']}-{jdata['ts']}"}
                return resp

            csv_sample = "pSymbol,pSymbolName,pTrdSymbol\n17388,ADANIPOWER,ADANIPOWER-EQ\n19585,BSE,BSE-EQ\n"
            def fake_get(url: str, **kwargs):  # type: ignore[no-untyped-def]
                resp = MagicMock()
                resp.status_code = 200
                if "masterscrip/file-paths" in url:
                    resp.json.return_value = {"data": {"filesPaths": ["https://mock/nse_cm.csv"]}}
                else:
                    resp.text = csv_sample
                return resp

            with (
                patch("requests.Session.post", side_effect=fake_post),
                patch("requests.Session.get", side_effect=fake_get),
            ):
                client = KotakNeoClient(
                    access_token="key",
                    mobile_number="+919876543210",
                    ucc="UCC123",
                    mpin="654321",
                    totp="123456",
                    cache_dir=tmp_path,
                )
                self.assertEqual(client.trading_token, "trd_tok")
                self.assertEqual(client.get_available_funds(), 18500.50)

                adani = client.resolve_instrument("ADANIPOWER")
                bse = client.resolve_instrument("BSE")
                self.assertEqual(adani.security_id, "17388")
                self.assertEqual(bse.security_id, "19585")

                res = client.place_order(
                    security_id=bse.security_id,
                    txn_type="BUY",
                    qty=2,
                    product="INTRADAY",
                    exchange=bse.exchange,
                    trading_symbol=bse.trading_symbol,
                )
                self.assertEqual(res["order_id"], "KN-nse_cm-BSE-EQ")


if __name__ == "__main__":
    unittest.main()
