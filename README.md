# ORB + Supertrend(10, 3) Bot (INDstocks)

Lightweight Python trading bot designed to run on **Termux (Android VPS)** or Linux.
Supports **Paper** mode, **Live** mode, and **Dual** mode (**BSE Paper** + **ADANIPOWER Live** simultaneously).

## Built-In Strategies
1. **BSE (Paper Default)**: 60m ORB (`09:15`–`10:15` IST), 5m timeframe, Supertrend(10, 3) trailing SL, ₹10,000 INR capital (1x), `BOTH` directions.
2. **ADANIPOWER (Optimized Low-DD Preset)**:
   - **30m ORB** (`09:15`–`09:45` IST), 5m timeframe, **Supertrend(10, 3)** trailing SL
   - **Entry Cutoff**: `<= 12:30 IST` (skips late-afternoon breakouts)
   - **OR Range Filter**: `OR <= 2.5%` (skips overextended opening ranges)
   - **Direction**: `BOTH` (`BUY + SELL`)
   - **Capital & Leverage**: `₹7,000 INR @ 5x MIS` (`INTRADAY`, `₹35,000` buying power)
   - **Square-Off**: `15:15 IST`

## Quick Start (Termux / Linux)

```bash
chmod +x run.sh
./run.sh
```

At the prompt, select:
- `paper` — Single stock paper mode (press Enter for `BSE`, ₹10,000 INR)
- `live` — Single stock live mode (offers the optimized `ADANIPOWER` preset automatically if you enter `ADANIPOWER`)
- `dual` — Runs **BSE (Paper)** and **ADANIPOWER (Live)** at the same time in one process

### Direct CLI Examples
Run **both** simultaneously (BSE Paper + ADANIPOWER Live):
```bash
./run.sh --dual
```

Or run them in two separate Termux `tmux` panes:
```bash
# Pane 1 (BSE Paper)
./run.sh --mode paper --symbol BSE --capital 10000 --orb-minutes 60

# Pane 2 (ADANIPOWER Live)
./run.sh --mode live --symbol ADANIPOWER --orb-minutes 30 --entry-cutoff 12:30 --max-or-pct 2.5 --capital 7000 --leverage 5
```

> **Note on Live Mode**: INDstocks order placement (`POST /order`) requires a whitelisted Static IP in your INDstocks API settings, and access tokens expire daily at `07:00` IST.

## Logs & JSON PnL Ledgers
Each bot writes its own JSON ledger so concurrent bots never overwrite each other:
- `logs/paper_bse_trades.json`
- `logs/live_adanipower_trades.json`
- `logs/trades.csv` (all order legs)
- `logs/orb_bot.log`

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
