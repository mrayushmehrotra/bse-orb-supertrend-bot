"""Technical indicators implemented in pure Python (Termux-friendly, no C extensions)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class Candle:
    """OHLCV candle with open timestamp in epoch seconds (UTC)."""

    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


@dataclass(frozen=True)
class SupertrendPoint:
    """Supertrend output for a single candle."""

    ts: int
    atr: float
    supertrend: float
    direction: int  # 1 = bullish (uptrend, support below price), -1 = bearish (downtrend, resistance above price)


def compute_supertrend(
    candles: Sequence[Candle],
    period: int = 10,
    multiplier: float = 3.0,
) -> list[SupertrendPoint | None]:
    """Compute Wilder's ATR and Supertrend(period, multiplier) over a candle series.

    Returns a list aligned with `candles`. Indices before `period - 1` return None
    because ATR needs `period` candles to seed.
    """
    n = len(candles)
    if n == 0:
        return []
    if period < 1:
        raise ValueError("Supertrend period must be >= 1")

    true_ranges: list[float] = []
    for i, c in enumerate(candles):
        if i == 0:
            tr = c.high - c.low
        else:
            prev_close = candles[i - 1].close
            tr = max(
                c.high - c.low,
                abs(c.high - prev_close),
                abs(c.low - prev_close),
            )
        true_ranges.append(tr)

    results: list[SupertrendPoint | None] = [None] * n
    if n < period:
        return results

    # Seed ATR with simple average of the first `period` true ranges.
    atr = sum(true_ranges[:period]) / period
    final_upper = 0.0
    final_lower = 0.0
    direction = 1

    for i in range(period - 1, n):
        if i > period - 1:
            atr = (atr * (period - 1) + true_ranges[i]) / period

        c = candles[i]
        hl2 = (c.high + c.low) / 2.0
        basic_upper = hl2 + multiplier * atr
        basic_lower = hl2 - multiplier * atr

        if i == period - 1:
            final_upper = basic_upper
            final_lower = basic_lower
            direction = 1 if c.close >= hl2 else -1
        else:
            prev_close = candles[i - 1].close
            final_upper = (
                basic_upper
                if (basic_upper < final_upper or prev_close > final_upper)
                else final_upper
            )
            final_lower = (
                basic_lower
                if (basic_lower > final_lower or prev_close < final_lower)
                else final_lower
            )

            if direction == 1 and c.close < final_lower:
                direction = -1
            elif direction == -1 and c.close > final_upper:
                direction = 1

        supertrend_val = final_lower if direction == 1 else final_upper
        results[i] = SupertrendPoint(
            ts=c.ts,
            atr=atr,
            supertrend=supertrend_val,
            direction=direction,
        )

    return results
