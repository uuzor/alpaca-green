"""Persistent bot state: JSON file, keyed on Alpaca IDs where they exist.

Tracked per open trade: strategy, entry/stop/take-profit, qty, risk in USD,
and the Alpaca order id (our correlation key for reconciliation).
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


def _parse(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


DEFAULTS = {
    "day": None,                    # UTC date stamp for the daily circuit breaker
    "day_start_equity": None,
    "circuit_breaker_tripped": False,
    "last_trade_executed_at": None,
    "last_universe_review_at": None,
    "last_swap_at": None,
    "cooldowns": {},                # "TOKEN|strategy" -> iso timestamp until which entries are blocked
    "trades": {},                   # token -> trade metadata (see open_trade)
}


class StateStore:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        self._load()

    def _load(self) -> None:
        if os.path.exists(self.path):
            with open(self.path) as f:
                loaded = json.load(f)
            for k, v in loaded.items():
                self._data[k] = v

    def save(self) -> None:
        with self._lock:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(self._data, f, indent=2)
            os.replace(tmp, self.path)

    # --- daily circuit breaker -------------------------------------------------
    def roll_day_if_needed(self, equity: float) -> None:
        today = _now().date().isoformat()
        if self._data["day"] != today:
            self._data["day"] = today
            self._data["day_start_equity"] = equity
            self._data["circuit_breaker_tripped"] = False
            self.save()

    @property
    def day_start_equity(self) -> float | None:
        v = self._data["day_start_equity"]
        return float(v) if v is not None else None

    @property
    def circuit_breaker_tripped(self) -> bool:
        return bool(self._data["circuit_breaker_tripped"])

    def trip_circuit_breaker(self) -> None:
        self._data["circuit_breaker_tripped"] = True
        self.save()

    # --- clocks ----------------------------------------------------------------
    @property
    def last_trade_executed_at(self) -> datetime | None:
        return _parse(self._data["last_trade_executed_at"])

    def mark_trade_executed(self) -> None:
        self._data["last_trade_executed_at"] = _iso(_now())
        self.save()

    @property
    def last_universe_review_at(self) -> datetime | None:
        return _parse(self._data["last_universe_review_at"])

    def mark_universe_review(self) -> None:
        self._data["last_universe_review_at"] = _iso(_now())
        self.save()

    @property
    def last_swap_at(self) -> datetime | None:
        return _parse(self._data["last_swap_at"])

    def mark_swap(self) -> None:
        self._data["last_swap_at"] = _iso(_now())
        self.save()

    # --- cooldowns ---------------------------------------------------------------
    def cooldown_key(self, token: str, strategy: str) -> str:
        return f"{token}|{strategy}"

    def in_cooldown(self, token: str, strategy: str) -> bool:
        until = _parse(self._data["cooldowns"].get(self.cooldown_key(token, strategy)))
        return until is not None and _now() < until

    def set_cooldown(self, token: str, strategy: str, minutes: int) -> None:
        from datetime import timedelta
        until = _now() + timedelta(minutes=minutes)
        self._data["cooldowns"][self.cooldown_key(token, strategy)] = _iso(until)
        self.save()

    # --- open trades ---------------------------------------------------------------
    @property
    def trades(self) -> dict:
        return self._data["trades"]

    def record_trade(self, token: str, meta: dict) -> None:
        self._data["trades"][token] = meta
        self.save()

    def drop_trade(self, token: str) -> None:
        if token in self._data["trades"]:
            del self._data["trades"][token]
            self.save()
