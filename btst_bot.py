"""CLI entrypoint for the ADANIPOWER + BEL MTF 4x BTST-2 trading bot (Kotak Neo Only)."""

from __future__ import annotations

import threading
from pathlib import Path

from bot.btst import BtstConfig, run_btst_loop
from bot.config import (
    _prompt_choice,
    _prompt_kotak_creds,
)
from bot.env_loader import load_dotenv
from main import _build_broker, _build_client, setup_logging


BTST_SYMBOLS = ("NSE:ADANIPOWER", "NSE:BEL")


def load_btst_configs_interactive() -> list[BtstConfig]:
    """Configure Kotak Neo and return ADANIPOWER + BEL MTF 4x BTST-2 configs."""
    load_dotenv()

    print("\n=== ADANIPOWER + BEL MTF 4x BTST-2 Bot (Kotak Neo Only) ===")
    mode = _prompt_choice("Select trading mode", ["paper", "live"], default="paper")
    creds = _prompt_kotak_creds()
    fraction = 1.0 / float(len(BTST_SYMBOLS))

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
            capital_fraction=fraction,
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
    stop_event = threading.Event()
    order_lock = threading.Lock()
    threads: list[threading.Thread] = []
    for cfg in configs:
        broker = _build_broker(cfg, client)
        t = threading.Thread(
            target=run_btst_loop,
            kwargs={
                "config": cfg,
                "client": client,
                "broker": broker,
                "stop_event": stop_event,
                "order_lock": order_lock,
            },
            name=f"{cfg.mode}-{cfg.symbol}",
            daemon=False,
        )
        t.start()
        threads.append(t)
    for t in threads:
        t.join()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
