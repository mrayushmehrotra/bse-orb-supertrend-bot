# 60m ORB + Supertrend(10, 3) Bot (INDstocks)

Lightweight Python trading bot designed to run on **Termux (Android VPS)** or Linux.
Supports **Paper** mode (INDstocks live market feed with simulated orders from **₹10,000 INR**) and **Live** mode (INDstocks real order execution).

## Strategy Rules
- **Default Stock**: `BSE` (press Enter at the stock prompt to auto-select `BSE`, or enter any NSE/BSE symbol).
- **Opening Range (ORB)**: First **60 minutes** (`09:15` – `10:15` IST) high & low from 5-minute candles.
- **Timeframe**: **5-minute** closed candles (`5minute` interval).
- **Position Sizing (Paper Mode)**: Automatically sizes quantity from **₹10,000 INR** capital (`int(available_capital // price)`).
- **Entry**:
  - **LONG**: Closed 5m candle `close > ORB High` (after `10:15` IST).
  - **SHORT** (`INTRADAY` + `BOTH`/`SHORT_ONLY`): Closed 5m candle `close < ORB Low` (after `10:15` IST).
- **Trailing Stop Loss**: **Supertrend (10, 3)** ratcheted in trade direction on every 5m close, plus intrabar LTP check.
- **Square-Off**: Automatically closes open intraday positions at `15:15` IST (configurable via `--square-off`).

## Quick Start (Termux / Linux)

```bash
chmod +x run.sh
./run.sh
```

`run.sh` will:
1. Install `python` on Termux if missing and acquire `termux-wake-lock` (if available).
2. Create `.venv` and install `requirements.txt` (`requests` only — no heavy C extensions).
3. Launch `main.py`, which prompts on the CLI for:
   - Mode (`paper` / `live`, default: `paper`)
   - Stock symbol (default: `BSE` — just press Enter)
   - INDstocks API Access Token (hidden input, optionally saved to `~/.orb_bot_creds.json` with `0600` permissions)

You can also pass flags directly:

```bash
./run.sh --mode paper --symbol BSE --capital 10000
```

> **Note on Live Mode**: INDstocks order placement (`POST /order`) requires a whitelisted Static IP in your INDstocks API settings, and access tokens expire daily at `07:00` IST.

## Logs & JSON PnL Ledger
- **Paper Trade & PnL JSON**: `logs/paper_trades.json` (starting capital, current capital, total realized PnL, return %, open position, and full completed trade history)
- **Live Trade & PnL JSON**: `logs/live_trades.json`
- **Order Legs CSV**: `logs/trades.csv`
- **Runtime Logs**: `logs/orb_bot.log`

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
