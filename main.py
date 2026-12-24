"""Entrypoint for the ORB (5m TF) + Supertrend(10, 3) trading bot (single or dual mode)."""

from __future__ import annotations

import logging
import signal
import sys
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

from bot.broker import Broker, LiveBroker, PaperBroker
from bot.config import BotConfig, load_configs_interactive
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


def _build_broker(config: BotConfig, client: INDstocksClient) -> Broker:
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
    """Run one or multiple ORB trading bots concurrently."""
    configs = load_configs_interactive()
    setup_logging(configs[0].log_dir)

    client = INDstocksClient(
        access_token=configs[0].access_token,
        base_url=configs[0].base_url,
        cache_dir=configs[0].log_dir,
    )

    if len(configs) == 1:
        broker = _build_broker(configs[0], client)
        run_bot_loop(config=configs[0], client=client, broker=broker)
        return 0

    stop_event = threading.Event()
    logger = logging.getLogger(__name__)

    def _handle_stop(signum: int, _frame: object) -> None:
        logger.info("Received signal %d, stopping all bots gracefully...", signum)
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    threads: list[threading.Thread] = []
    for cfg in configs:
        if cfg.auto_wallet_mode:
            funds = client.get_available_funds()
            if funds is not None and funds >= cfg.bse_live_min_wallet:
                cfg.mode = "live"
                logger.info(
                    "[Wallet Check] Available=INR %.2f >= INR %.2f -> %s will trade LIVE.",
                    funds,
                    cfg.bse_live_min_wallet,
                    cfg.symbol,
                )
            else:
                cfg.mode = "paper"
                logger.info(
                    "[Wallet Check] Available=%s (< INR %.2f) -> %s will run in PAPER mode (ADANIPOWER remains LIVE).",
                    f"INR {funds:.2f}" if funds is not None else "Unknown",
                    cfg.bse_live_min_wallet,
                    cfg.symbol,
                )

        broker = _build_broker(cfg, client)
        t = threading.Thread(
            target=run_bot_loop,
            kwargs={"config": cfg, "client": client, "broker": broker, "stop_event": stop_event},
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
