"""Entrypoint for the BSE 60m ORB (5m TF) + Supertrend(10, 3) trading bot."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bot.broker import Broker, LiveBroker, PaperBroker
from bot.config import load_config_interactive
from bot.indstocks_api import INDstocksClient
from bot.strategy import run_bot_loop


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


def main() -> int:
    """Run the ORB trading bot."""
    config = load_config_interactive()
    setup_logging(config.log_dir)

    client = INDstocksClient(
        access_token=config.access_token,
        base_url=config.base_url,
        cache_dir=config.log_dir,
    )

    broker: Broker
    if config.mode == "live":
        broker = LiveBroker(
            client=client,
            algo_id=config.algo_id,
            log_dir=config.log_dir,
        )
    else:
        broker = PaperBroker(
            client=client,
            log_dir=config.log_dir,
        )

    run_bot_loop(config=config, client=client, broker=broker)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
