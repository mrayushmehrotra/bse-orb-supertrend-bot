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
from bot.indstocks_api import INDstocksClient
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


def _build_client(config: Any) -> Any:
    if config.broker_provider == "kotak_neo":
        return KotakNeoClient(
            access_token=config.access_token,
            mobile_number=config.kotak_mobile,
            ucc=config.kotak_ucc,
            mpin=config.kotak_mpin,
            totp=config.kotak_totp,
            totp_secret=config.kotak_totp_secret,
            cache_dir=config.log_dir,
        )
    return INDstocksClient(
        access_token=config.access_token,
        base_url=config.base_url,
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
    """Run the ADANIPOWER MTF 4x BTST-2 bot (Indian ORB strategies disabled)."""
    from bot.btst import run_btst_loop
    from btst_bot import load_btst_config_interactive

    cfg = load_btst_config_interactive()
    setup_logging(cfg.log_dir)
    client = _build_client(cfg)
    broker = _build_broker(cfg, client)

    stop_event = threading.Event()
    logger = logging.getLogger(__name__)

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, stopping BTST bot gracefully...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    run_btst_loop(config=cfg, client=client, broker=broker, stop_event=stop_event)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
