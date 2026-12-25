"""Persistent JSON state store so restarts never lose ORB levels, tickets, or SL."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

SessionStatus = Literal["IDLE", "ARMED", "IN_TRADE", "DONE"]


@dataclass
class BotState:
    """Crash-safe persisted strategy state."""

    session_date: str = ""  # UTC YYYY-MM-DD
    status: SessionStatus = "IDLE"
    orb_high: float | None = None
    orb_low: float | None = None
    buy_ticket: int | None = None
    sell_ticket: int | None = None
    position_ticket: int | None = None
    position_side: str | None = None  # "LONG" or "SHORT"
    entry_price: float | None = None
    initial_sl: float | None = None
    current_sl: float | None = None
    volume_lots: float | None = None
    entry_time_utc: str | None = None
    last_processed_bar_ts: int = 0


class StateStore:
    """Atomic JSON persistence for USD/JPY ORB state."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> BotState:
        if not self.path.exists():
            return BotState()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return BotState(**{k: v for k, v in raw.items() if k in BotState.__dataclass_fields__})
        except (OSError, json.JSONDecodeError, TypeError):
            pass
        return BotState()

    def save(self, state: BotState) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(state), indent=2), encoding="utf-8")
        tmp.replace(self.path)
