"""CLI entrypoint for the ADANIPOWER (1st) / BEL (fallback) MTF 4x BTST-2 bot (Kotak Neo Only)."""

from __future__ import annotations

from pathlib import Path

from bot.btst import BtstConfig, run_btst_priority_loop
from bot.config import (
    _prompt_choice,
    _prompt_kotak_creds,
)
from bot.env_loader import load_dotenv
from main import _build_broker, _build_client, setup_logging


BTST_SYMBOLS = ("NSE:ADANIPOWER", "NSE:BEL")


def load_btst_configs_interactive() -> list[BtstConfig]:
    """Configure Kotak Neo and return [ADANIPOWER (1st), BEL (fallback)] MTF 4x BTST-2 configs."""
    load_dotenv()

    print("\n=== ADANIPOWER (1st) -> BEL (Fallback) MTF 4x BTST-2 Bot (Kotak Neo Only) ===")
    mode = _prompt_choice("Select trading mode", ["paper", "live"], default="paper")
    creds = _prompt_kotak_creds()

    return [
        BtstConfig(
            mode=mode,
            broker_provider="kotak_neo",
            access_token=creds["access_token"],
            kotak_mobile=creds["mobile_number"],
            kotak_ucc=creds["ucc"],
            kotak_mpin=creds["mpin"],
            kotak_totp=creds.get("totp", ""),
            kotak_totp_secret=creds.get("totp_secret", ""),
            symbol=sym,
            product="MTF",
            leverage=4.0,
            capital_inr=10_000.0,
            capital_fraction=1.0,
            sma_period=20,
            min_ibs=0.75,
            log_dir=Path("logs"),
        )
        for sym in BTST_SYMBOLS
    ]


def load_btst_config_interactive() -> BtstConfig:
    """Backward-compatible single-config helper returning primary ADANIPOWER config."""
    return load_btst_configs_interactive()[0]


def main() -> int:
    configs = load_btst_configs_interactive()
    setup_logging(configs[0].log_dir)
    client = _build_client(configs[0])
    broker = _build_broker(configs[0], client)
    run_btst_priority_loop(
        primary_cfg=configs[0],
        fallback_cfg=configs[1],
        client=client,
        broker=broker,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
