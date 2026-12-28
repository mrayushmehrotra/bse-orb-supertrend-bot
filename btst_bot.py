"""CLI entrypoint for the ADANIPOWER MTF 4x BTST-2 trading bot."""

from __future__ import annotations

import os
from pathlib import Path

from bot.btst import BtstConfig, run_btst_loop
from bot.config import (
    _prompt_choice,
    _prompt_kotak_creds,
)
from bot.env_loader import load_dotenv
from main import _build_broker, _build_client, setup_logging


def load_btst_config_interactive() -> BtstConfig:
    """Configure Kotak Neo and prompt for trading mode (default paper) for ADANIPOWER BTST-2."""
    load_dotenv()

    print("\n=== ADANIPOWER MTF 4x BTST-2 Bot (Kotak Neo Only) ===")
    mode = _prompt_choice("Select trading mode", ["paper", "live"], default="paper")

    creds = _prompt_kotak_creds()
    return BtstConfig(
        mode=mode,
        broker_provider="kotak_neo",
        access_token=creds["access_token"],
        kotak_mobile=creds["mobile_number"],
        kotak_ucc=creds["ucc"],
        kotak_mpin=creds["mpin"],
        kotak_totp=creds.get("totp", ""),
        kotak_totp_secret=creds.get("totp_secret", ""),
        symbol="NSE:ADANIPOWER",
        product="MTF",
        leverage=4.0,
        capital_inr=10_000.0,
        sma_period=20,
        min_ibs=0.75,
        log_dir=Path("logs"),
    )


def main() -> int:
    cfg = load_btst_config_interactive()
    setup_logging(cfg.log_dir)
    client = _build_client(cfg)  # type: ignore[arg-type]
    broker = _build_broker(cfg, client)  # type: ignore[arg-type]
    run_btst_loop(config=cfg, client=client, broker=broker)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
