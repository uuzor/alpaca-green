"""Consecutive-bar signal confirmation (spec §2): an entry signal only becomes
'confirmed' after holding for CONFIRM_BARS consecutive bars. Exits (FLAT) are
never delayed — they are risk-reducing and bypass this gate."""
from __future__ import annotations

from .strategies import Signal


class ConfirmationTracker:
    def __init__(self, required_bars: int):
        self.required = required_bars
        self._state: dict[str, tuple[Signal, int]] = {}

    def update(self, key: str, signal: Signal) -> bool:
        """Returns True when an entry signal is confirmed."""
        if signal not in (Signal.LONG, Signal.SHORT):
            self._state.pop(key, None)
            return False
        last_sig, count = self._state.get(key, (None, 0))
        count = count + 1 if last_sig == signal else 1
        self._state[key] = (signal, count)
        return count >= self.required

    def reset(self, key: str) -> None:
        self._state.pop(key, None)
