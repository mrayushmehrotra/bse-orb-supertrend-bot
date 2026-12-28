"""CLI entrypoint for the ADANIPOWER MTF 4x BTST-2 trading bot."""

from __future__ import annotations

import os
from pathlib import Path

from bot.btst import BtstConfig, run_btst_loop
from bot.config import (
    _prompt_choice,
    _prompt_indmoney_token,
    _prompt_kotak_credentials,
)
from bot.env_loader import load_dotenv
from main import _build_broker, _build_client, setup_logging


def load_btst_config_interactive() -> BtstConfig:
    """Prompt for broker (default kotak_neo) and mode (default paper) for ADANIPOWER BTST-2."""
    load_dotenv()

    print("\n=== ADANIPOWER MTF 4x BTST-2 Bot ===")
    broker_provider = _prompt_choice("Select broker", ["kotak_neo", "indmoney"], default="kotak_neo")
    mode = _prompt_choice("Select trading mode", ["paper", "live"], default="paper")

    cfg = BtstConfig(
        mode=mode,
        broker_provider=broker_provider,
        symbol="NSE:ADANIPOWER",
        product="MTF",
        leverage=4.0,
        capital_inr=10_000.0,
        sma_period=20,
        min_ibs=0.75,
        algo_id=os.environ.get("INDSTOCKS_ALGO_ID", "9999999999999999").strip() or "9999999999999999",
        log_dir=Path("logs"),
    )

    if broker_provider == "kotak_neo":
        creds = _prompt_kotak_credentials()
        cfg.access_token = creds["access_token"]
        cfg.kotak_mobile = creds["mobile_number"]
        cfg.kotak_ucc = creds["ucc"]
        cfg.kotak_mpin = creds["mpin"]
        cfg.kotak_totp = creds.get("totp", "")
        cfg.kotak_totp_secret = creds.get("totp_secret", "")
    else:
        cfg.access_token = _prompt_indmoney_token()

    return cfg


def main() -> int:
    cfg = load_btst_config_interactive()
    setup_logging(cfg.log_dir)
    client = _build_client(cfg)  # type: ignore[arg-type]
    broker = _build_broker(cfg, client)  # type: ignore[arg-type]
    run_btst_loop(config=cfg, client=client, broker=broker)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
