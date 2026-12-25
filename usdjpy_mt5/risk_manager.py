"""0.5% risk-based position sizing for USD/JPY (account currency: USD)."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass

from usdjpy_mt5.config import USDJPYConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SizingResult:
    """Calculated USD/JPY position size."""

    lots: float
    units: float
    risk_usd: float
    effective_risk_pct: float


def calculate_usdjpy_position_size(
    *,
    account_equity_usd: float,
    expected_entry_price: float,
    stop_distance_jpy: float,
    config: USDJPYConfig,
) -> SizingResult | None:
    """Calculate USD/JPY units and MT5 lots for 0.5% USD risk.

    Formula:
      risk_usd = account_equity_usd * (risk_pct / 100)
      units = (risk_usd * expected_entry_price) / stop_distance_jpy
      lots = floor((units / contract_size) / lot_step) * lot_step

    Returns None if equity/price/distance is invalid, rounded lots < min_lot,
    or effective risk exceeds max_risk_pct.
    """
    if account_equity_usd <= 0 or expected_entry_price <= 0 or stop_distance_jpy <= 0:
        logger.warning("Invalid sizing inputs: equity=%.2f entry=%.3f stop=%.4f", account_equity_usd, expected_entry_price, stop_distance_jpy)
        return None

    target_risk_usd = account_equity_usd * (config.risk_pct / 100.0)
    raw_units = (target_risk_usd * expected_entry_price) / stop_distance_jpy
    raw_lots = raw_units / config.contract_size

    step = config.lot_step
    floored_lots = math.floor((raw_lots + 1e-12) / step) * step
    precision = max(0, len(f"{step:.8f}".rstrip("0").split(".")[1]) if "." in f"{step:.8f}".rstrip("0") else 0)
    lots = round(floored_lots, precision)

    if lots < config.min_lot:
        logger.warning(
            "Calculated size %.4f lots < broker min_lot %.2f (would exceed max risk). Skipping trade.",
            raw_lots,
            config.min_lot,
        )
        return None

    units = lots * config.contract_size
    actual_risk_usd = (units * stop_distance_jpy) / expected_entry_price
    effective_risk_pct = (actual_risk_usd / account_equity_usd) * 100.0

    if effective_risk_pct > config.max_risk_pct:
        logger.warning(
            "Effective risk %.3f%% exceeds max_risk_pct %.3f%%. Skipping trade.",
            effective_risk_pct,
            config.max_risk_pct,
        )
        return None

    return SizingResult(
        lots=lots,
        units=units,
        risk_usd=round(actual_risk_usd, 2),
        effective_risk_pct=round(effective_risk_pct, 4),
    )
