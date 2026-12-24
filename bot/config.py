"""Configuration, CLI argument parsing, and interactive credential prompts."""

from __future__ import annotations

import argparse
import getpass
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

ModeType = Literal["paper", "live"]
ProductType = Literal["INTRADAY", "CNC"]
DirectionType = Literal["BOTH", "LONG_ONLY", "SHORT_ONLY"]

CREDS_FILE = Path.home() / ".orb_bot_creds.json"
DEFAULT_PAPER_CAPITAL_INR = 10_000.0
DEFAULT_STOCK_SYMBOL = "BSE"


@dataclass
class BotConfig:
    """Runtime configuration for the 60m ORB + Supertrend(10, 3) bot."""

    mode: ModeType
    access_token: str
    symbol: str = DEFAULT_STOCK_SYMBOL
    qty: int | None = None
    capital_inr: float = DEFAULT_PAPER_CAPITAL_INR
    product: ProductType = "INTRADAY"
    direction: DirectionType = "BOTH"
    security_id: str | None = None
    orb_minutes: int = 60
    timeframe_minutes: int = 5
    supertrend_period: int = 10
    supertrend_multiplier: float = 3.0
    max_trades_per_day: int = 2
    square_off_time: str = "15:15"
    poll_interval_sec: int = 5
    base_url: str = "https://api.indstocks.com"
    algo_id: str = "9999999999999999"
    log_dir: Path = Path("logs")


def _load_saved_token() -> str | None:
    """Load saved INDstocks access token from env or ~/.orb_bot_creds.json."""
    env_token = os.environ.get("INDSTOCKS_ACCESS_TOKEN", "").strip()
    if env_token:
        return env_token
    if not CREDS_FILE.exists():
        return None
    try:
        data = json.loads(CREDS_FILE.read_text(encoding="utf-8"))
        token = str(data.get("access_token", "")).strip()
        return token or None
    except (OSError, json.JSONDecodeError):
        return None


def _save_token(token: str) -> None:
    """Persist access token with strict owner-only permissions (0600)."""
    try:
        CREDS_FILE.write_text(
            json.dumps({"access_token": token}, indent=2),
            encoding="utf-8",
        )
        os.chmod(CREDS_FILE, 0o600)
    except OSError:
        pass


def _prompt_choice(prompt: str, choices: list[str], default: str) -> str:
    """Prompt user for a choice with a default value."""
    choices_lower = {c.lower(): c for c in choices}
    while True:
        raw = input(f"{prompt} [{'/'.join(choices)}] (default: {default}): ").strip()
        if not raw:
            return default
        if raw.lower() in choices_lower:
            return choices_lower[raw.lower()]
        print(f"Invalid choice '{raw}'. Choose from: {', '.join(choices)}")


def _prompt_int(prompt: str, default: int, minimum: int = 1) -> int:
    """Prompt user for a positive integer."""
    while True:
        raw = input(f"{prompt} (default: {default}): ").strip()
        if not raw:
            return default
        try:
            val = int(raw)
            if val >= minimum:
                return val
        except ValueError:
            pass
        print(f"Please enter an integer >= {minimum}.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="60m ORB (5m TF) + Supertrend(10, 3) Bot using INDstocks API",
    )
    parser.add_argument("--mode", choices=["paper", "live"], help="Trading mode (paper or live)")
    parser.add_argument(
        "--symbol",
        help=f"Stock symbol or security ID (default: {DEFAULT_STOCK_SYMBOL})",
    )
    parser.add_argument("--security-id", help="Explicit security_id (skips symbol lookup)")
    parser.add_argument("--qty", type=int, help="Fixed order quantity (optional; paper mode auto-sizes from capital)")
    parser.add_argument(
        "--capital",
        type=float,
        default=DEFAULT_PAPER_CAPITAL_INR,
        help=f"Capital in INR for position sizing in paper mode (default: {DEFAULT_PAPER_CAPITAL_INR:.0f})",
    )
    parser.add_argument("--product", choices=["INTRADAY", "CNC"], default="INTRADAY", help="Product type")
    parser.add_argument(
        "--direction",
        choices=["BOTH", "LONG_ONLY", "SHORT_ONLY"],
        default="BOTH",
        help="Allowed trade direction",
    )
    parser.add_argument("--max-trades", type=int, default=2, help="Max trades per day (default: 2)")
    parser.add_argument("--square-off", default="15:15", help="Intraday square-off IST HH:MM (default: 15:15)")
    parser.add_argument("--poll-sec", type=int, default=5, help="Polling interval in seconds (default: 5)")
    parser.add_argument("--prompt-creds", action="store_true", help="Force interactive credential prompt")
    return parser.parse_args(argv)


def load_config_interactive(argv: list[str] | None = None) -> BotConfig:
    """Build BotConfig from CLI args, prompting interactively for mode, stock, and credentials."""
    args = parse_args(argv)

    print("\n=== 60m ORB + Supertrend(10, 3) Bot (INDstocks) ===\n")

    mode = args.mode or _prompt_choice("Select mode", ["paper", "live"], "paper")

    symbol = (args.symbol or "").strip().upper()
    if not symbol:
        raw_symbol = input(f"Enter stock symbol (default: {DEFAULT_STOCK_SYMBOL}): ").strip().upper()
        symbol = raw_symbol or DEFAULT_STOCK_SYMBOL

    # Credentials prompt on CLI
    saved_token = None if args.prompt_creds else _load_saved_token()
    access_token = ""
    if saved_token:
        use_saved = _prompt_choice(
            "Found saved/env INDstocks access token. Use it?",
            ["yes", "no"],
            "yes",
        )
        if use_saved == "yes":
            access_token = saved_token

    while not access_token:
        access_token = getpass.getpass("Enter INDstocks API Access Token (hidden): ").strip()
        if not access_token:
            print("Access token cannot be empty.")

    if access_token != saved_token:
        save_choice = _prompt_choice(
            f"Save token to {CREDS_FILE} (0600) for convenience?",
            ["yes", "no"],
            "no",
        )
        if save_choice == "yes":
            _save_token(access_token)

    product: ProductType = args.product  # type: ignore[assignment]
    direction: DirectionType = args.direction  # type: ignore[assignment]
    qty: int | None = args.qty if (args.qty and args.qty > 0) else None

    if mode == "live":
        if qty is None:
            qty = _prompt_int("Enter order quantity", default=1, minimum=1)
        product = _prompt_choice("Select product", ["INTRADAY", "CNC"], product)  # type: ignore[assignment]
        if product == "CNC":
            direction = "LONG_ONLY"
        else:
            direction = _prompt_choice(  # type: ignore[assignment]
                "Select trade direction",
                ["BOTH", "LONG_ONLY", "SHORT_ONLY"],
                direction,
            )
        confirm = _prompt_choice(
            f"LIVE MODE WARNING: Real orders will be placed for {symbol} qty={qty} ({product}). Continue?",
            ["yes", "no"],
            "no",
        )
        if confirm != "yes":
            raise SystemExit("Aborted by user.")
    else:
        if product == "CNC":
            direction = "LONG_ONLY"
        print(
            f"\n[Paper Mode] Stock={symbol} | Capital=INR {args.capital:,.2f} | "
            f"60m ORB (5m TF) + Supertrend(10, 3)\n"
        )

    return BotConfig(
        mode=mode,  # type: ignore[arg-type]
        access_token=access_token,
        symbol=symbol,
        security_id=args.security_id,
        qty=qty,
        capital_inr=max(100.0, float(args.capital)),
        product=product,
        direction=direction,
        max_trades_per_day=max(1, args.max_trades),
        square_off_time=args.square_off,
        poll_interval_sec=max(2, args.poll_sec),
    )
