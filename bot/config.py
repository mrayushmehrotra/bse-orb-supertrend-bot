"""Configuration, CLI argument parsing, and interactive broker/credential prompts."""

from __future__ import annotations

import argparse
import getpass
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

BrokerProvider = Literal["kotak_neo", "indmoney"]
ModeType = Literal["paper", "live"]
ProductType = Literal["INTRADAY", "CNC"]
DirectionType = Literal["BOTH", "LONG_ONLY", "SHORT_ONLY"]
InitialSLType = Literal["supertrend", "or_midpoint"]

CREDS_FILE = Path.home() / ".orb_bot_creds.json"
KOTAK_CREDS_FILE = Path.home() / ".kotak_neo_creds.json"
DEFAULT_PAPER_CAPITAL_INR = 10_000.0
DEFAULT_STOCK_SYMBOL = "BSE"
DEFAULT_BSE_LIVE_MIN_WALLET = 17_000.0  # 7k reserved for ADANIPOWER + 10k left for BSE


@dataclass
class BotConfig:
    """Runtime configuration for the ORB + Supertrend(10, 3) bot."""

    mode: ModeType
    access_token: str
    broker_provider: BrokerProvider = "kotak_neo"
    kotak_mobile: str = ""
    kotak_ucc: str = ""
    kotak_mpin: str = ""
    kotak_totp: str = ""
    kotak_totp_secret: str = ""
    symbol: str = DEFAULT_STOCK_SYMBOL
    qty: int | None = None
    capital_inr: float = DEFAULT_PAPER_CAPITAL_INR
    leverage: float = 1.0
    product: ProductType = "INTRADAY"
    direction: DirectionType = "BOTH"
    security_id: str | None = None
    orb_minutes: int = 60
    timeframe_minutes: int = 5
    supertrend_period: int = 10
    supertrend_multiplier: float = 3.0
    initial_sl_mode: InitialSLType = "supertrend"
    entry_cutoff_time: str | None = None
    min_or_pct: float = 0.0
    max_or_pct: float | None = None
    max_trades_per_day: int = 2
    square_off_time: str = "15:15"
    poll_interval_sec: int = 5
    base_url: str = "https://api.indstocks.com"
    algo_id: str = "9999999999999999"
    log_dir: Path = Path("logs")
    auto_wallet_mode: bool = False
    bse_live_min_wallet: float = DEFAULT_BSE_LIVE_MIN_WALLET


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
    """Persist INDstocks access token with strict owner-only permissions (0600)."""
    try:
        CREDS_FILE.write_text(
            json.dumps({"access_token": token}, indent=2),
            encoding="utf-8",
        )
        os.chmod(CREDS_FILE, 0o600)
    except OSError:
        pass


def _load_saved_kotak_creds() -> dict[str, str]:
    """Load saved Kotak Neo credentials from local_kotak_creds.py, env, or ~/.kotak_neo_creds.json."""
    creds: dict[str, str] = {}
    try:
        from bot.local_kotak_creds import KOTAK_ACCESS_TOKEN

        if KOTAK_ACCESS_TOKEN.strip():
            creds["access_token"] = KOTAK_ACCESS_TOKEN.strip()
    except ImportError:
        pass
    if KOTAK_CREDS_FILE.exists():
        try:
            raw = json.loads(KOTAK_CREDS_FILE.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                creds = {k: str(v).strip() for k, v in raw.items() if v}
        except (OSError, json.JSONDecodeError):
            pass
    for env_k, key in (
        ("KOTAK_ACCESS_TOKEN", "access_token"),
        ("KOTAK_MOBILE", "mobile_number"),
        ("KOTAK_UCC", "ucc"),
        ("KOTAK_MPIN", "mpin"),
        ("KOTAK_TOTP", "totp"),
        ("KOTAK_TOTP_SECRET", "totp_secret"),
    ):
        val = os.environ.get(env_k, "").strip()
        if val:
            creds[key] = val
    return creds


def _save_kotak_creds(access_token: str, mobile: str, ucc: str, mpin: str, totp_secret: str = "") -> None:
    try:
        KOTAK_CREDS_FILE.write_text(
            json.dumps(
                {
                    "access_token": access_token,
                    "mobile_number": mobile,
                    "ucc": ucc,
                    "mpin": mpin,
                    "totp_secret": totp_secret,
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        os.chmod(KOTAK_CREDS_FILE, 0o600)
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


def _prompt_indmoney_token(force_prompt: bool = False) -> str:
    """Load saved INDstocks token automatically, or prompt once on CLI."""
    saved_token = None if force_prompt else _load_saved_token()
    if saved_token:
        print("Using saved/env INDstocks access token (pass --prompt-creds to change).")
        return saved_token

    access_token = ""
    while not access_token:
        access_token = getpass.getpass("Enter INDstocks API Access Token (hidden): ").strip()
        if not access_token:
            print("Access token cannot be empty.")

    save_choice = _prompt_choice(
        f"Save token to {CREDS_FILE} (0600) so you don't have to re-enter?",
        ["yes", "no"],
        "yes",
    )
    if save_choice == "yes":
        _save_token(access_token)

    return access_token


def _prompt_kotak_creds(force_prompt: bool = False) -> dict[str, str]:
    """Load saved Kotak Neo credentials automatically, or prompt once on CLI."""
    from bot.kotak_neo_api import KOTAK_SESSION_FILE, generate_totp

    saved = {} if force_prompt else _load_saved_kotak_creds()
    if all(saved.get(k) for k in ("access_token", "mobile_number", "ucc", "mpin")):
        print(f"Using saved Kotak Neo credentials (UCC={saved['ucc']}; pass --prompt-creds to change).")
        access_token = saved["access_token"]
        mobile = saved["mobile_number"]
        ucc = saved["ucc"]
        mpin = saved["mpin"]
        totp_secret = saved.get("totp_secret", "")
    else:
        access_token = saved.get("access_token", "")
        if access_token:
            print("Loaded Kotak Neo Consumer Key from local config.")
        while not access_token:
            access_token = getpass.getpass("Enter Kotak Neo Consumer Key / Access Token (hidden): ").strip()
        mobile = ""
        while not mobile:
            mobile = input("Enter Kotak Neo Registered Mobile (e.g. +9198XXXXXXXX): ").strip()
        ucc = ""
        while not ucc:
            ucc = input("Enter Kotak Neo UCC (Client Code): ").strip()
        mpin = ""
        while not mpin:
            mpin = getpass.getpass("Enter Kotak Neo 6-digit MPIN (hidden): ").strip()
        totp_secret = getpass.getpass(
            "Optional: Enter Kotak TOTP Base32 Secret for auto-login (or press Enter to skip): "
        ).strip()

        save_choice = _prompt_choice(
            f"Save Kotak Neo credentials to {KOTAK_CREDS_FILE} (0600) so you don't login each time?",
            ["yes", "no"],
            "yes",
        )
        if save_choice == "yes":
            _save_kotak_creds(access_token, mobile, ucc, mpin, totp_secret)

    totp = saved.get("totp", "")
    if not totp and totp_secret:
        totp = generate_totp(totp_secret)
        print("Auto-generated Kotak Neo TOTP from saved secret.")

    has_today_session = False
    if not totp and KOTAK_SESSION_FILE.exists():
        try:
            sdata = json.loads(KOTAK_SESSION_FILE.read_text(encoding="utf-8"))
            from datetime import datetime
            from bot.indstocks_api import IST

            if sdata.get("date") == datetime.now(IST).strftime("%Y-%m-%d") and sdata.get("ucc") == ucc:
                has_today_session = True
                print("Found active Kotak Neo session for today; skipping TOTP prompt.")
        except Exception:
            pass

    while not totp and not has_today_session:
        totp = input("Enter 6-digit Kotak Neo TOTP from Authenticator: ").strip()

    return {
        "access_token": access_token,
        "mobile_number": mobile,
        "ucc": ucc,
        "mpin": mpin,
        "totp": totp,
        "totp_secret": totp_secret,
    }


def _apply_broker_creds(cfg: BotConfig, broker_provider: BrokerProvider, creds: dict[str, str]) -> BotConfig:
    cfg.broker_provider = broker_provider
    cfg.access_token = creds["access_token"]
    if broker_provider == "kotak_neo":
        cfg.kotak_mobile = creds.get("mobile_number", "")
        cfg.kotak_ucc = creds.get("ucc", "")
        cfg.kotak_mpin = creds.get("mpin", "")
        cfg.kotak_totp = creds.get("totp", "")
        cfg.kotak_totp_secret = creds.get("totp_secret", "")
    return cfg


def build_adanipower_live_preset(access_token: str, *, mode: ModeType = "live") -> BotConfig:
    """ADANIPOWER 30m ORB + 5m Supertrend(10,3) | 12:30 cutoff | OR <= 2.5% | 7k @ 5x MIS."""
    return BotConfig(
        mode=mode,
        access_token=access_token,
        symbol="ADANIPOWER",
        qty=None,
        capital_inr=7_000.0,
        leverage=5.0,
        product="INTRADAY",
        direction="BOTH",
        orb_minutes=30,
        timeframe_minutes=5,
        supertrend_period=10,
        supertrend_multiplier=3.0,
        initial_sl_mode="supertrend",
        entry_cutoff_time="12:30",
        min_or_pct=0.0,
        max_or_pct=2.5,
        max_trades_per_day=1,
        square_off_time="15:15",
    )


def build_bse_preset(
    access_token: str,
    *,
    mode: ModeType = "paper",
    auto_wallet_mode: bool = False,
    bse_live_min_wallet: float = DEFAULT_BSE_LIVE_MIN_WALLET,
) -> BotConfig:
    """BSE 60m ORB + 5m Supertrend(10,3) | OR 0.5%-3.0% | 13:30 cutoff | OR Mid SL | 10k @ 5x MIS."""
    return BotConfig(
        mode=mode,
        access_token=access_token,
        symbol="BSE",
        qty=None,
        capital_inr=DEFAULT_PAPER_CAPITAL_INR,
        leverage=5.0,
        product="INTRADAY",
        direction="BOTH",
        orb_minutes=60,
        timeframe_minutes=5,
        supertrend_period=10,
        supertrend_multiplier=3.0,
        initial_sl_mode="or_midpoint",
        entry_cutoff_time="13:30",
        min_or_pct=0.5,
        max_or_pct=3.0,
        max_trades_per_day=1,
        square_off_time="15:15",
        auto_wallet_mode=auto_wallet_mode,
        bse_live_min_wallet=bse_live_min_wallet,
    )


def build_bse_paper_preset(access_token: str) -> BotConfig:
    return build_bse_preset(access_token, mode="paper")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="ORB (5m TF) + Supertrend(10, 3) Bot (Kotak Neo API / INDmoney)",
    )
    parser.add_argument(
        "--broker",
        choices=["kotak_neo", "indmoney"],
        help="Broker API provider (default: kotak_neo)",
    )
    parser.add_argument(
        "--mode",
        choices=["paper", "live", "dual"],
        help="Trading mode: dual (default), paper, or live",
    )
    parser.add_argument("--dual", action="store_true", help="Run ADANIPOWER Live + BSE (Live if wallet allows, else Paper)")
    parser.add_argument(
        "--bse-live-min-wallet",
        type=float,
        default=DEFAULT_BSE_LIVE_MIN_WALLET,
        help=f"Minimum wallet INR in dual mode to also run BSE Live (default: {DEFAULT_BSE_LIVE_MIN_WALLET:.0f})",
    )
    parser.add_argument("--symbol", help=f"Stock symbol or security ID (default: {DEFAULT_STOCK_SYMBOL})")
    parser.add_argument("--security-id", help="Explicit security_id (skips symbol lookup)")
    parser.add_argument("--qty", type=int, help="Fixed order quantity (optional; auto-sizes from capital*leverage)")
    parser.add_argument(
        "--capital",
        type=float,
        default=DEFAULT_PAPER_CAPITAL_INR,
        help=f"Capital in INR for position sizing (default: {DEFAULT_PAPER_CAPITAL_INR:.0f})",
    )
    parser.add_argument("--leverage", type=float, default=1.0, help="Intraday leverage multiplier (e.g. 5.0 for 5x MIS)")
    parser.add_argument("--orb-minutes", type=int, default=60, help="Opening range duration in minutes (e.g. 30 or 60)")
    parser.add_argument(
        "--initial-sl",
        choices=["supertrend", "or_midpoint"],
        default="supertrend",
        help="Initial SL mode: supertrend or or_midpoint (default: supertrend)",
    )
    parser.add_argument("--entry-cutoff", default=None, help="Cutoff IST HH:MM for new entries (e.g. 12:30 or 13:30)")
    parser.add_argument("--min-or-pct", type=float, default=0.0, help="Minimum OR range %% filter (default: 0.0)")
    parser.add_argument("--max-or-pct", type=float, default=None, help="Maximum OR range %% filter (e.g. 2.5 or 3.0)")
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


def load_configs_interactive(argv: list[str] | None = None) -> list[BotConfig]:
    """Build one or more BotConfigs from CLI args and interactive pre-open prompts."""
    args = parse_args(argv)

    print("\n=== ORB + Supertrend(10, 3) Bot ===\n")

    # Pre-open broker selection (Kotak Neo is default always)
    broker_provider: BrokerProvider = (
        args.broker
        or _prompt_choice("Select broker", ["kotak_neo", "indmoney"], "kotak_neo")
    )  # type: ignore[assignment]

    selected_mode = "dual" if args.dual else (args.mode or _prompt_choice("Select mode", ["dual", "paper", "live"], "dual"))

    if broker_provider == "kotak_neo":
        creds = _prompt_kotak_creds(force_prompt=args.prompt_creds)
    else:
        creds = {"access_token": _prompt_indmoney_token(force_prompt=args.prompt_creds)}

    if selected_mode == "dual":
        adani_cfg = _apply_broker_creds(
            build_adanipower_live_preset(creds["access_token"], mode="live"),
            broker_provider,
            creds,
        )
        bse_cfg = _apply_broker_creds(
            build_bse_preset(
                creds["access_token"],
                mode="paper",
                auto_wallet_mode=True,
                bse_live_min_wallet=max(0.0, float(args.bse_live_min_wallet)),
            ),
            broker_provider,
            creds,
        )
        print(
            f"\n[DUAL MODE | Broker={broker_provider.upper()}]\n"
            "  1) ADANIPOWER (LIVE) : 30m ORB | Cutoff 12:30 | OR<=2.5% | ST(10,3) | INR 7,000 @ 5x MIS\n"
            f"  2) BSE (WALLET-AUTO) : 60m ORB | Cutoff 13:30 | OR 0.5%-3.0% | OR Mid SL + ST(10,3) | INR 10,000 @ 5x MIS\n"
            f"     -> Runs LIVE if wallet >= INR {bse_cfg.bse_live_min_wallet:,.0f}, otherwise runs PAPER automatically.\n"
        )
        confirm = _prompt_choice(
            "LIVE WARNING: Real orders will be placed for ADANIPOWER (and BSE if wallet has funds). Continue?",
            ["yes", "no"],
            "no",
        )
        if confirm != "yes":
            raise SystemExit("Aborted by user.")
        return [adani_cfg, bse_cfg]

    symbol = (args.symbol or "").strip().upper()
    if not symbol:
        raw_symbol = input(f"Enter stock symbol (default: {DEFAULT_STOCK_SYMBOL}): ").strip().upper()
        symbol = raw_symbol or DEFAULT_STOCK_SYMBOL

    if symbol == "BSE" and args.entry_cutoff is None and args.max_or_pct is None and args.initial_sl == "supertrend":
        cfg = _apply_broker_creds(
            build_bse_preset(creds["access_token"], mode=selected_mode),  # type: ignore[arg-type]
            broker_provider,
            creds,
        )
        print(
            f"\n[{selected_mode.upper()} Mode | {broker_provider.upper()}] BSE Strategy: 60m ORB | OR 0.5%-3.0% | "
            f"Cutoff 13:30 | OR Mid SL + ST(10,3) | INR 10,000 @ 5x MIS\n"
        )
        if selected_mode == "live":
            confirm = _prompt_choice(
                "LIVE MODE WARNING: Real orders will be placed for BSE (INR 10,000 @ 5x MIS). Continue?",
                ["yes", "no"],
                "no",
            )
            if confirm != "yes":
                raise SystemExit("Aborted by user.")
        return [cfg]

    if symbol == "ADANIPOWER" and args.orb_minutes == 60 and args.entry_cutoff is None and args.max_or_pct is None:
        cfg = _apply_broker_creds(
            build_adanipower_live_preset(creds["access_token"], mode=selected_mode),  # type: ignore[arg-type]
            broker_provider,
            creds,
        )
        print(
            f"\n[{selected_mode.upper()} Mode | {broker_provider.upper()}] ADANIPOWER Strategy: 30m ORB | OR<=2.5% | "
            f"Cutoff 12:30 | ST(10,3) | INR 7,000 @ 5x MIS\n"
        )
        if selected_mode == "live":
            confirm = _prompt_choice(
                "LIVE MODE WARNING: Real orders will be placed for ADANIPOWER (INR 7,000 @ 5x MIS). Continue?",
                ["yes", "no"],
                "no",
            )
            if confirm != "yes":
                raise SystemExit("Aborted by user.")
        return [cfg]

    product: ProductType = args.product  # type: ignore[assignment]
    direction: DirectionType = args.direction  # type: ignore[assignment]
    qty: int | None = args.qty if (args.qty and args.qty > 0) else None

    if selected_mode == "live":
        if qty is None and args.leverage <= 1.0:
            qty = _prompt_int("Enter order quantity (or 0 to auto-size from capital)", default=0, minimum=0)
            qty = qty if qty > 0 else None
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
            f"LIVE MODE WARNING: Real orders will be placed for {symbol} ({product}). Continue?",
            ["yes", "no"],
            "no",
        )
        if confirm != "yes":
            raise SystemExit("Aborted by user.")
    else:
        if product == "CNC":
            direction = "LONG_ONLY"
        print(
            f"\n[Paper Mode | {broker_provider.upper()}] Stock={symbol} | Capital=INR {args.capital:,.2f} x{args.leverage:g} | "
            f"{args.orb_minutes}m ORB (5m TF) + Supertrend(10, 3)\n"
        )

    cfg = BotConfig(
        mode=selected_mode,  # type: ignore[arg-type]
        access_token=creds["access_token"],
        symbol=symbol,
        security_id=args.security_id,
        qty=qty,
        capital_inr=max(100.0, float(args.capital)),
        leverage=max(1.0, float(args.leverage)),
        product=product,
        direction=direction,
        orb_minutes=max(5, int(args.orb_minutes)),
        initial_sl_mode=args.initial_sl,  # type: ignore[arg-type]
        entry_cutoff_time=args.entry_cutoff,
        min_or_pct=max(0.0, float(args.min_or_pct)),
        max_or_pct=float(args.max_or_pct) if args.max_or_pct is not None else None,
        max_trades_per_day=max(1, args.max_trades),
        square_off_time=args.square_off,
        poll_interval_sec=max(2, args.poll_sec),
    )
    return [_apply_broker_creds(cfg, broker_provider, creds)]


def load_config_interactive(argv: list[str] | None = None) -> BotConfig:
    """Backward-compatible single-config loader."""
    return load_configs_interactive(argv)[0]
