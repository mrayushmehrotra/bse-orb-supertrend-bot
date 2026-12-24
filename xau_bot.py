"""Entrypoint for Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10, 3) Shark Exchange bot."""

from __future__ import annotations

import argparse
import getpass
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from shark_gold.broker import GoldBroker, LiveGoldBroker, PaperGoldBroker
from shark_gold.shark_api import SharkClient
from shark_gold.strategy import GoldConfig, run_gold_bot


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
    fh = RotatingFileHandler(log_dir / "xau_bot.log", maxBytes=2 * 1024 * 1024, backupCount=3, encoding="utf-8")
    fh.setFormatter(formatter)
    root.addHandler(sh)
    root.addHandler(fh)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10, 3) Bot")
    parser.add_argument("--mode", choices=["paper", "live"], help="Trading mode")
    parser.add_argument("--pair", default="XAUUSDT", help="Trading pair (default: XAUUSDT)")
    parser.add_argument("--equity", type=float, default=1000.0, help="Account equity in USDT (default: 1000)")
    parser.add_argument("--risk-pct", type=float, default=0.5, help="Risk per trade %% (default: 0.5)")
    parser.add_argument("--cutoff-hours", type=float, default=6.0, help="Entry cutoff hours after 00:30 UTC (default: 6.0)")
    parser.add_argument("--min-range", type=float, default=0.10, help="Minimum 30m OR range (default: 0.10)")
    parser.add_argument("--poll-sec", type=int, default=5, help="Polling interval in seconds (default: 5)")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    print("\n=== Asia Gold (XAUUSDT) 30m ORB + 5m Supertrend(10,3) [Shark Exchange] ===\n")

    mode = args.mode
    while mode not in ("paper", "live"):
        raw = input("Select mode [paper/live] (default: paper): ").strip().lower()
        mode = raw or "paper"

    api_key = os.environ.get("SHARK_API_KEY", "").strip()
    api_secret = os.environ.get("SHARK_API_SECRET", "").strip()
    if not api_key or not api_secret:
        try:
            from shark_gold.local_creds import SHARK_API_KEY, SHARK_API_SECRET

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
        confirm = input(f"LIVE WARNING: Real orders will be placed on {args.pair}. Continue? [yes/no] (default: no): ").strip().lower()
        if confirm != "yes":
            raise SystemExit("Aborted by user.")

    config = GoldConfig(
        mode=mode,
        pair=args.pair.upper(),
        api_key=api_key,
        api_secret=api_secret,
        equity_usdt=max(10.0, float(args.equity)),
        risk_per_trade_pct=max(0.05, float(args.risk_pct)),
        entry_cutoff_hours=max(0.5, float(args.cutoff_hours)),
        min_or_range=max(0.0, float(args.min_range)),
        poll_interval_sec=max(2, int(args.poll_sec)),
    )
    setup_logging(config.log_dir)

    client = SharkClient(api_key=config.api_key, api_secret=config.api_secret)
    broker: GoldBroker = LiveGoldBroker(client) if mode == "live" else PaperGoldBroker()
    run_gold_bot(config=config, client=client, broker=broker)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
