"""Backtester for NSE 60m ORB + Fixed 1:2 R:R (with 12 bps slippage, broker fee, OOS split & -Top 5 stress test)."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Sequence

import requests

from bot.indicators import Candle
from bot.indstocks_api import IST


@dataclass
class BacktestTrade:
    date: str
    symbol: str
    side: str
    qty: int
    entry_price: float
    sl: float
    tp: float
    exit_price: float
    gross_pnl: float
    broker_cost: float
    net_pnl: float
    reason: str


def fetch_yahoo_5m(symbol: str, days: int = 59) -> list[Candle]:
    """Fetch up to 59 days of 5m NSE candles from Yahoo Finance."""
    yf_sym = symbol if symbol.endswith(".NS") or symbol.endswith(".BO") else f"{symbol}.NS"
    r = requests.get(
        f"https://query1.finance.yahoo.com/v8/finance/chart/{yf_sym}",
        params={"interval": "5m", "range": f"{min(59, days)}d"},
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=15,
    )
    r.raise_for_status()
    result = r.json().get("chart", {}).get("result", [])
    if not result:
        return []
    res = result[0]
    ts_list = res.get("timestamp", []) or []
    quote = (res.get("indicators", {}).get("quote") or [{}])[0]
    opens, highs, lows, closes, vols = (
        quote.get("open", []),
        quote.get("high", []),
        quote.get("low", []),
        quote.get("close", []),
        quote.get("volume", []),
    )
    candles: list[Candle] = []
    for i, ts in enumerate(ts_list):
        if None in (opens[i], highs[i], lows[i], closes[i]):
            continue
        candles.append(
            Candle(
                ts=int(ts),
                open=float(opens[i]),
                high=float(highs[i]),
                low=float(lows[i]),
                close=float(closes[i]),
                volume=float(vols[i] or 0.0) if i < len(vols) else 0.0,
            )
        )
    candles.sort(key=lambda c: c.ts)
    return candles


def run_nse_60m_orb_1to2(
    symbol: str,
    candles: Sequence[Candle],
    *,
    starting_equity: float = 10_000.0,
    leverage: float = 5.0,
    max_risk_pct: float = 2.0,
    min_or_pct: float = 0.5,
    max_or_pct: float = 3.0,
    entry_slip_bps: float = 5.0,
    exit_slip_bps: float = 7.0,
    broker_cost_per_trade: float = 20.0,
) -> tuple[list[BacktestTrade], float]:
    """Run exact 60m ORB + Fixed 1:2 R:R simulation over 5m candles."""
    by_day: dict[datetime.date, list[Candle]] = {}  # type: ignore[type-arg]
    for c in candles:
        d = datetime.fromtimestamp(c.ts, tz=IST).date()
        by_day.setdefault(d, []).append(c)

    equity = starting_equity
    trades: list[BacktestTrade] = []

    for d in sorted(by_day):
        day_c = by_day[d]
        orb_start = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        orb_end = orb_start + timedelta(minutes=60)
        cutoff = datetime(d.year, d.month, d.day, 13, 30, tzinfo=IST)
        sq_dt = datetime(d.year, d.month, d.day, 15, 15, tzinfo=IST)

        oc = [c for c in day_c if int(orb_start.timestamp()) <= c.ts < int(orb_end.timestamp())]
        if len(oc) < 6:
            continue

        open_0915 = oc[0].open
        or_high = max(x.high for x in oc)
        or_low = min(x.low for x in oc)
        or_pct = ((or_high - or_low) / open_0915) * 100.0 if open_0915 > 0 else 0.0
        if not (min_or_pct <= or_pct <= max_or_pct):
            continue

        pos: tuple[str, int, float, float, float] | None = None  # side, qty, entry, sl, tp
        for c in day_c:
            if c.ts < int(orb_end.timestamp()):
                continue
            close_dt = datetime.fromtimestamp(c.ts + 300, tz=IST)

            if pos is not None:
                side, qty, ent, sl, tp = pos
                exit_px: float | None = None
                reason = ""
                if side == "BUY":
                    if c.low <= sl:
                        exit_px = sl * (1.0 - exit_slip_bps / 10_000.0)
                        reason = "SL"
                    elif c.high >= tp:
                        exit_px = tp * (1.0 - exit_slip_bps / 10_000.0)
                        reason = "TP 1:2"
                    elif close_dt >= sq_dt:
                        exit_px = c.close * (1.0 - exit_slip_bps / 10_000.0)
                        reason = "EOD 15:15"
                else:
                    if c.high >= sl:
                        exit_px = sl * (1.0 + exit_slip_bps / 10_000.0)
                        reason = "SL"
                    elif c.low <= tp:
                        exit_px = tp * (1.0 + exit_slip_bps / 10_000.0)
                        reason = "TP 1:2"
                    elif close_dt >= sq_dt:
                        exit_px = c.close * (1.0 + exit_slip_bps / 10_000.0)
                        reason = "EOD 15:15"

                if exit_px is not None:
                    gross = ((exit_px - ent) * qty) if side == "BUY" else ((ent - exit_px) * qty)
                    net = gross - broker_cost_per_trade
                    equity += net
                    trades.append(
                        BacktestTrade(
                            date=str(d),
                            symbol=symbol,
                            side=side,
                            qty=qty,
                            entry_price=round(ent, 2),
                            sl=round(sl, 2),
                            tp=round(tp, 2),
                            exit_price=round(exit_px, 2),
                            gross_pnl=round(gross, 2),
                            broker_cost=broker_cost_per_trade,
                            net_pnl=round(net, 2),
                            reason=reason,
                        )
                    )
                    pos = None
                    break
                continue

            if close_dt > cutoff or close_dt >= sq_dt:
                break

            if c.close > or_high:
                ent = c.close * (1.0 + entry_slip_bps / 10_000.0)
                sl = or_low
                risk = abs(ent - sl)
                if risk <= 0:
                    break
                max_afford = int((equity * leverage) // ent)
                if max_afford < 1:
                    break
                risk_cap = max(1, int((equity * (max_risk_pct / 100.0)) // risk))
                qty = min(max_afford, risk_cap)
                pos = ("BUY", qty, ent, sl, ent + 2.0 * risk)
            elif c.close < or_low:
                ent = c.close * (1.0 - entry_slip_bps / 10_000.0)
                sl = or_high
                risk = abs(sl - ent)
                if risk <= 0:
                    break
                max_afford = int((equity * leverage) // ent)
                if max_afford < 1:
                    break
                risk_cap = max(1, int((equity * (max_risk_pct / 100.0)) // risk))
                qty = min(max_afford, risk_cap)
                pos = ("SELL", qty, ent, sl, ent - 2.0 * risk)

    return trades, equity


def summarize(label: str, trades: Sequence[BacktestTrade], start_eq: float) -> None:
    if not trades:
        print(f"  {label:28s}: 0 trades")
        return
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gw = sum(t.net_pnl for t in wins)
    gl = sum(abs(t.net_pnl) for t in losses)
    pf = gw / gl if gl > 0 else 99.9
    net = sum(t.net_pnl for t in trades)
    eq = start_eq
    peak = start_eq
    mdd = 0.0
    for t in trades:
        eq += t.net_pnl
        peak = max(peak, eq)
        mdd = min(mdd, ((eq - peak) / peak) * 100.0 if peak > 0 else 0.0)
    wr = len(wins) / len(trades) * 100.0
    print(
        f"  {label:28s}: Tr={len(trades):2d} (W:{len(wins):2d}/L:{len(losses):2d}, WR={wr:4.1f}%) | "
        f"PF={pf:4.2f} | Net=INR {net:+8.2f} | End=INR {eq:9.2f} | MaxDD={mdd:6.1f}%"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="NSE 60m ORB + 1:2 R:R Backtester")
    parser.add_argument("--symbols", default="HINDPETRO,ADANIPOWER,BSE", help="Comma-separated NSE symbols")
    parser.add_argument("--equity", type=float, default=10_000.0, help="Starting equity INR (default: 10000)")
    parser.add_argument("--cost", type=float, default=20.0, help="Broker cost per trade INR (20 Kotak / 55 standard)")
    args = parser.parse_args()

    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    for sym in symbols:
        candles = fetch_yahoo_5m(sym, days=59)
        if not candles:
            print(f"{sym}: No candles fetched.")
            continue
        trades, _ = run_nse_60m_orb_1to2(
            sym,
            candles,
            starting_equity=args.equity,
            broker_cost_per_trade=args.cost,
        )
        print(f"\n=== {sym} | 60m ORB + 1:2 R:R | 12 bps slip + INR {args.cost:g}/trade ({len(candles)} 5m bars) ===")
        summarize("Full Sample", trades, args.equity)
        split = max(1, int(len(trades) * 0.6))
        if len(trades) >= 4:
            summarize("In-Sample (60%)", trades[:split], args.equity)
            summarize("Out-of-Sample (40%)", trades[split:], args.equity)
        top5 = sorted(trades, key=lambda t: t.net_pnl, reverse=True)[:5]
        top5_ids = {id(t) for t in top5}
        without_top5 = [t for t in trades if id(t) not in top5_ids]
        summarize("Stress (-Top 5 Wins)", without_top5, args.equity)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
