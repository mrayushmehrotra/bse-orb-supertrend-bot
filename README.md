# ORB + Supertrend(10, 3) Bot (INDstocks)

Lightweight Python trading bot designed to run on **Termux (Android VPS)** or Linux.
Supports **Paper** mode, **Live** mode, and **Dual** mode (**BSE Paper** + **ADANIPOWER Live** simultaneously).

## Built-In Strategies
1. **BSE (Combined Winning Preset)**:
   - **60m ORB** (`09:15`–`10:15` IST), 5m timeframe
   - **OR Range Filter**: `0.5% – 3.0%`
   - **Entry Cutoff**: `<= 13:30 IST`
   - **Initial SL + Trail**: **OR Midpoint Initial SL** + **5m Supertrend(10, 3) Trail**
   - **Capital & Leverage**: `₹10,000 INR @ 5x MIS` (`INTRADAY`, `BOTH` directions)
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
- `paper` — Single stock paper mode (press Enter for `BSE`, uses the `0.5%-3.0% OR + 13:30 cutoff + OR Mid SL + ST(10,3)` preset)
- `live` — Single stock live mode (auto-applies the `BSE` or `ADANIPOWER` preset)
- `dual` — Runs **ADANIPOWER (Live)** and **BSE (Wallet-Aware)**: checks `/funds` — if wallet `>= ₹17,000`, **BSE also runs Live**; otherwise **only ADANIPOWER runs Live and BSE runs Paper**.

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
