"""Entrypoint for the ADANIPOWER MTF 4x BTST-2 trading bot (Kotak Neo / INDmoney)."""

from __future__ import annotations

import logging
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from bot.broker import Broker, LiveBroker, PaperBroker
from bot.kotak_neo_api import KotakNeoClient


def setup_logging(log_dir: Path) -> None:
    """Configure console and rotating file logging."""
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "orb_bot.log"

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root = logging.getLogger()
    root.setLevel(logging.INFO)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    root.addHandler(stream_handler)
    root.addHandler(file_handler)


def _build_client(config: Any) -> KotakNeoClient:
    return KotakNeoClient(
        access_token=config.access_token,
        mobile_number=config.kotak_mobile,
        ucc=config.kotak_ucc,
        mpin=config.kotak_mpin,
        totp=config.kotak_totp,
        totp_secret=config.kotak_totp_secret,
        cache_dir=config.log_dir,
    )


def _build_broker(config: Any, client: Any) -> Broker:
    if config.mode == "live":
        return LiveBroker(
            client=client,
            algo_id=config.algo_id,
            log_dir=config.log_dir,
        )
    return PaperBroker(
        client=client,
        log_dir=config.log_dir,
    )


def main() -> int:
    """Run ADANIPOWER (1st choice) -> BEL (fallback) MTF 4x BTST-2 bot on Kotak Neo."""
    from bot.btst import run_btst_priority_loop
    from btst_bot import load_btst_configs_interactive

    configs = load_btst_configs_interactive()
    setup_logging(configs[0].log_dir)
    client = _build_client(configs[0])
    broker = _build_broker(configs[0], client)

    stop_event = threading.Event()
    logger = logging.getLogger(__name__)

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, stopping Priority BTST bot gracefully...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    run_btst_priority_loop(
        primary_cfg=configs[0],
        fallback_cfg=configs[1],
        client=client,
        broker=broker,
        stop_event=stop_event,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
