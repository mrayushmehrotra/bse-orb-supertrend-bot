"""Entrypoint for USD/JPY 09:00 UTC (14:30 IST) 1H ORB + 1-Bar Trail (MT5 SharkFunded)."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from usdjpy_mt5.broker_adapter import BrokerAdapter, LiveMT5Broker, PaperMT5Broker
from usdjpy_mt5.config import load_usdjpy_config
from usdjpy_mt5.data_feed import Bar1H, DataFeed, MT5DataFeed, TickQuote
from usdjpy_mt5.state_store import StateStore
from usdjpy_mt5.strategy import run_usdjpy_loop


def setup_logging(log_dir: Path) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(formatter)
    fh = RotatingFileHandler(log_dir / "usdjpy_orb.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(formatter)
    root.addHandler(sh)
    root.addHandler(fh)


class _NoopPaperFeed:
    """Fallback feed for PAPER mode when MT5 terminal isn't attached."""

    def get_h1_bars(self, symbol: str, count: int = 50) -> list[Bar1H]:
        raise RuntimeError(
            "MT5 terminal is not connected in PAPER mode. Attach MT5 or run unit tests / LIVE mode on Windows MT5."
        )

    def get_tick(self, symbol: str) -> TickQuote:
        raise RuntimeError("MT5 terminal is not connected.")


def main() -> int:
    config = load_usdjpy_config()
    setup_logging(config.log_dir)
    state_store = StateStore(config.state_file)

    feed: DataFeed
    broker: BrokerAdapter
    if config.mode == "LIVE":
        mt5_feed = MT5DataFeed(
            login=config.mt5_login,
            password=config.mt5_password,
            server=config.mt5_server,
        )
        feed = mt5_feed
        broker = LiveMT5Broker(feed=mt5_feed, trades_file=config.trades_file)
    else:
        if config.mt5_login > 0 and config.mt5_password:
            feed = MT5DataFeed(
                login=config.mt5_login,
                password=config.mt5_password,
                server=config.mt5_server,
            )
        else:
            feed = _NoopPaperFeed()
        broker = PaperMT5Broker(
            trades_file=config.trades_file,
            starting_equity_usd=config.paper_equity_usd,
        )

    run_usdjpy_loop(config=config, feed=feed, broker=broker, state_store=state_store)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
