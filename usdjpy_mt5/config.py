"""Configuration, .env loader, and interactive MT5 credential prompt."""

from __future__ import annotations

import argparse
import getpass
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ModeType = Literal["PAPER", "LIVE"]


@dataclass
class USDJPYConfig:
    """Runtime configuration for USD/JPY 09:00 UTC 1H ORB + 1-Bar Trail."""

    mode: ModeType = "PAPER"
    symbol: str = "USDJPY"
    mt5_login: int = 0
    mt5_password: str = ""
    mt5_server: str = "SharkFunded-Live"
    risk_pct: float = 0.5
    max_risk_pct: float = 0.6
    min_range_pips: float = 10.0
    max_spread_pips: float = 2.0
    pip_size: float = 0.01
    tick_size: float = 0.001
    contract_size: float = 100_000.0
    lot_step: float = 0.01
    min_lot: float = 0.01
    paper_equity_usd: float = 10_000.0
    poll_interval_sec: int = 10
    magic_number: int = 20260900
    state_file: Path = Path("logs/usdjpy_state.json")
    trades_file: Path = Path("logs/usdjpy_trades.json")
    log_dir: Path = Path("logs")


def _load_dotenv(env_path: Path) -> None:
    """Minimal .env parser (no external python-dotenv dependency required)."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="USD/JPY 09:00 UTC (14:30 IST) 1H ORB + 1-Bar Trail (MT5 SharkFunded)",
    )
    parser.add_argument("--env-file", default=".env", help="Path to .env file (default: .env)")
    parser.add_argument("--mode", choices=["PAPER", "LIVE", "paper", "live"], help="Execution mode")
    parser.add_argument("--symbol", help="MT5 symbol (default: USDJPY)")
    parser.add_argument("--login", type=int, help="MT5 account login ID")
    parser.add_argument("--server", help="MT5 server (default: SharkFunded-Live)")
    parser.add_argument("--risk-pct", type=float, help="Risk per trade %% (default: 0.5)")
    parser.add_argument("--max-spread-pips", type=float, help="Max spread in pips (default: 2.0)")
    parser.add_argument("--equity", type=float, help="Starting equity for PAPER mode (default: 10000)")
    parser.add_argument("--poll-sec", type=int, help="Polling interval in seconds (default: 10)")
    return parser.parse_args(argv)


def load_usdjpy_config(argv: list[str] | None = None) -> USDJPYConfig:
    """Load config from .env, CLI flags, and interactive CLI prompts for MT5 credentials."""
    args = parse_args(argv)
    _load_dotenv(Path(args.env_file))

    print("\n=== USD/JPY 09:00 UTC (14:30 IST) 1H ORB + 1-Bar Trail (MT5) ===\n")

    raw_mode = (args.mode or os.environ.get("MODE", "")).strip().upper()
    while raw_mode not in ("PAPER", "LIVE"):
        choice = input("Select mode [PAPER/LIVE] (default: PAPER): ").strip().upper()
        raw_mode = choice or "PAPER"
    mode: ModeType = raw_mode  # type: ignore[assignment]

    symbol = (args.symbol or os.environ.get("SYMBOL", "USDJPY")).strip().upper()
    mt5_server = (args.server or os.environ.get("MT5_SERVER", "SharkFunded-Live")).strip()
    if mode == "LIVE" and not args.server and not os.environ.get("MT5_SERVER"):
        srv_in = input(f"Enter MT5 Server (default: {mt5_server}): ").strip()
        if srv_in:
            mt5_server = srv_in

    mt5_login = args.login or int(os.environ.get("MT5_LOGIN", "0") or 0)
    mt5_password = os.environ.get("MT5_PASSWORD", "").strip()

    if mode == "LIVE":
        while mt5_login <= 0:
            raw_id = input("Enter MT5 Login ID: ").strip()
            if raw_id.isdigit() and int(raw_id) > 0:
                mt5_login = int(raw_id)
            else:
                print("Please enter a valid numeric MT5 Login ID.")
        while not mt5_password:
            mt5_password = getpass.getpass("Enter MT5 Password (hidden): ").strip()
            if not mt5_password:
                print("MT5 Password cannot be empty.")

        confirm = input(
            f"LIVE WARNING: Real OCO orders will be placed on {symbol} (Account {mt5_login} @ {mt5_server}). Continue? [yes/no] (default: no): "
        ).strip().lower()
        if confirm != "yes":
            raise SystemExit("Aborted by user.")

    return USDJPYConfig(
        mode=mode,
        symbol=symbol,
        mt5_login=mt5_login,
        mt5_password=mt5_password,
        mt5_server=mt5_server,
        risk_pct=float(args.risk_pct or os.environ.get("RISK_PCT", 0.5)),
        max_risk_pct=float(os.environ.get("MAX_RISK_PCT", 0.6)),
        min_range_pips=float(os.environ.get("MIN_RANGE_PIPS", 10.0)),
        max_spread_pips=float(args.max_spread_pips or os.environ.get("MAX_SPREAD_PIPS", 2.0)),
        pip_size=float(os.environ.get("PIP_SIZE", 0.01)),
        tick_size=float(os.environ.get("TICK_SIZE", 0.001)),
        contract_size=float(os.environ.get("CONTRACT_SIZE", 100_000)),
        lot_step=float(os.environ.get("LOT_STEP", 0.01)),
        min_lot=float(os.environ.get("MIN_LOT", 0.01)),
        paper_equity_usd=float(args.equity or os.environ.get("PAPER_EQUITY_USD", 10_000.0)),
        poll_interval_sec=max(2, int(args.poll_sec or os.environ.get("POLL_INTERVAL_SEC", 10))),
        state_file=Path(os.environ.get("STATE_FILE", "logs/usdjpy_state.json")),
        trades_file=Path(os.environ.get("TRADES_FILE", "logs/usdjpy_trades.json")),
    )
