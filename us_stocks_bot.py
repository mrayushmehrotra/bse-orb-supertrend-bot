"""Entrypoint for Shark Exchange US Stock Perpetuals (NY ORB 1:1 R) bot."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from shark_us.broker import LiveUSBroker, PaperUSBroker, USBroker
from shark_us.shark_api import SharkClient
from shark_us.strategy import DEFAULT_US_PAIRS, USStockConfig, run_us_stocks_bot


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
    fh = RotatingFileHandler(log_dir / "us_stocks_bot.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(formatter)
    root.addHandler(sh)
    root.addHandler(fh)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Shark Exchange US Stock Perps NY ORB 1:1 R Bot")
    parser.add_argument("--mode", choices=["paper", "live"], help="Trading mode")
    parser.add_argument("--session", choices=["all", "ny", "london"], default="all", help="Sessions to trade (default: all)")
    parser.add_argument("--pairs", default=",".join(DEFAULT_US_PAIRS), help="Comma-separated NY US stock pairs")
    parser.add_argument("--ny-open", default="09:30", help="NY session start HH:MM EST (09:30 = 8:00 PM IST)")
    parser.add_argument("--orbs", default="30,60", help="Comma-separated NY ORB minutes to trade (default: 30,60)")
    parser.add_argument("--london-pairs", default="ETHUSDT", help="Comma-separated London pairs (default: ETHUSDT)")
    parser.add_argument("--london-open", default="07:00", help="London session start HH:MM UTC (07:00 = 12:30 PM IST)")
    parser.add_argument("--london-orb", type=int, default=60, help="London ORB duration in minutes (default: 60)")
    parser.add_argument("--margin-asset", default="INR", choices=["INR", "USDT"], help="Shark wallet margin asset (default: INR)")
    parser.add_argument("--margin-usdt", type=float, default=2.0, help="Margin per trade in USDT (~200 INR)")
    parser.add_argument("--leverage", type=float, default=10.0, help="Leverage multiplier (default: 10)")
    parser.add_argument("--poll-sec", type=int, default=5, help="Polling interval in seconds (default: 5)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    print("\n=== Shark Exchange US Stock Perps (NY ORB 1:1 R) ===\n")

    mode = args.mode
    while mode not in ("paper", "live"):
        raw = input("Select mode [paper/live] (default: paper): ").strip().lower()
        mode = raw or "paper"

    api_key = os.environ.get("SHARK_API_KEY", "").strip()
    api_secret = os.environ.get("SHARK_API_SECRET", "").strip()
    if not api_key or not api_secret:
        try:
            from shark_us.local_creds import SHARK_API_KEY, SHARK_API_SECRET

            api_key = api_key or SHARK_API_KEY.strip()
            api_secret = api_secret or SHARK_API_SECRET.strip()
        except ImportError:
            pass

    if mode == "live":
        if not api_key:
            api_key = getpass.getpass("Enter Shark Exchange API Key (hidden): ").strip()
        if not api_secret:
            api_secret = getpass.getpass("Enter Shark Exchange API Secret (hidden): ").strip()
        if not api_key or not api_secret:
            raise SystemExit("API Key and Secret are required for live mode.")
        confirm = input("LIVE WARNING: Real orders will be placed on US Stock Perps. Continue? [yes/no] (default: no): ").strip().lower()
        if confirm != "yes":
            raise SystemExit("Aborted by user.")

    pairs = tuple(p.strip().upper() for p in args.pairs.split(",") if p.strip())
    london_pairs = tuple(p.strip().upper() for p in args.london_pairs.split(",") if p.strip())
    orb_minutes_list = tuple(int(x.strip()) for x in args.orbs.split(",") if x.strip())
    config = USStockConfig(
        mode=mode,
        pairs=pairs,
        api_key=api_key,
        api_secret=api_secret,
        ny_open_time=args.ny_open,
        orb_minutes_list=orb_minutes_list,
        london_pairs=london_pairs,
        london_open_time=args.london_open,
        london_orb_minutes=max(5, int(args.london_orb)),
        enable_ny=args.session in ("all", "ny"),
        enable_london=args.session in ("all", "london"),
        margin_usdt_per_trade=max(0.1, float(args.margin_usdt)),
        leverage=max(1.0, float(args.leverage)),
        margin_asset=args.margin_asset,
        poll_interval_sec=max(2, int(args.poll_sec)),
    )
    setup_logging(config.log_dir)

    client = SharkClient(api_key=config.api_key, api_secret=config.api_secret)
    broker: USBroker = LiveUSBroker(client, margin_asset=config.margin_asset) if mode == "live" else PaperUSBroker()
    run_us_stocks_bot(config=config, client=client, broker=broker)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
