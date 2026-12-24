# BSE 60m ORB + Supertrend(10, 3) Bot (INDstocks)

Lightweight Python trading bot designed to run on **Termux (Android VPS)** or Linux.
Supports **Paper** mode (INDstocks live market feed with simulated orders) and **Live** mode (INDstocks BSE order execution).

## Strategy Rules
- **Exchange / Segment**: `BSE` / `EQUITY`
- **Opening Range (ORB)**: First **60 minutes** (`09:15` – `10:15` IST) high & low from 5-minute candles.
- **Timeframe**: **5-minute** closed candles (`5minute` interval).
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
   - Mode (`paper` / `live`)
   - INDstocks API Access Token (hidden input, optionally saved to `~/.orb_bot_creds.json` with `0600` permissions)
   - BSE stock symbol or `security_id` (e.g., `RELIANCE` or `500325`)
   - Quantity, Product (`INTRADAY` / `CNC`), and Direction (`BOTH` / `LONG_ONLY` / `SHORT_ONLY`)

You can also pass flags directly:

```bash
./run.sh --mode paper --symbol RELIANCE --qty 1 --product INTRADAY --direction BOTH
```

> **Note on Live Mode**: INDstocks order placement (`POST /order`) requires a whitelisted Static IP in your INDstocks API settings, and access tokens expire daily at `07:00` IST.

## Logs & Trade Journal
- Runtime logs: `logs/orb_bot.log`
- Executed trades (Paper & Live): `logs/trades.csv`

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
