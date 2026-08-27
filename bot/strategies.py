"""Pure deterministic strategy: bars in, signal out. No orders, no AI calls.

The strategy evaluates on the last *completed* bar of the frame passed in
(the caller is responsible for dropping any in-progress bar).

momentum: a single, deliberately simple EMA-crossover trend strategy designed
for long options on liquid index underlyings (SPY, QQQ). A bullish EMA cross
opens an entry window of TREND_ENTRY_WINDOW_BARS bars during which the LONG
signal persists (so the consecutive-bar confirmation filter can confirm it).
FLAT when the fast EMA falls back below the slow EMA. A bearish cross is a
SHORT entry (buy puts) only when shorts are enabled. Stop = TREND_STOP_ATR_MULT
* ATR; TP at TREND_TP_R * stop distance.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

import pandas as pd

from . import indicators as ind


class Signal(Enum):
    LONG = "LONG"
    SHORT = "SHORT"
    FLAT = "FLAT"    # exit any position this strategy opened
    NONE = "NONE"


@dataclass
class Candidate:
    strategy: str
    signal: Signal
    price: float               # reference price (last completed bar close)
    stop_price: float | None
    take_profit_price: float | None
    reason: str
    snapshot: dict = field(default_factory=dict)   # indicator values for the AI gate


def _enrich(df: pd.DataFrame, cfg) -> pd.DataFrame:
    if {"ema_fast", "ema_slow", "atr"} <= set(df.columns):
        return df   # already enriched (backtester shares one enrichment)
    out = df.copy()
    out["ema_fast"] = ind.ema(out["close"], cfg.trend_fast)
    out["ema_slow"] = ind.ema(out["close"], cfg.trend_slow)
    out["atr"] = ind.atr(out, cfg.adx_period)
    return out


def momentum(df: pd.DataFrame, cfg) -> Candidate:
    """EMA fast/slow crossover, state-based.

    LONG while ema_fast > ema_slow and the bullish cross happened within the
    last TREND_ENTRY_WINDOW_BARS bars. TP must be computed from the SAME stop
    used for risk sizing (risk.py divides the budget by |entry - stop|).
    """
    name = "momentum"
    d = _enrich(df, cfg)
    if len(d) < cfg.trend_slow + 2:
        return Candidate(name, Signal.NONE, float(df["close"].iloc[-1]), None, None, "warming up")

    last = d.iloc[-1]
    if pd.isna(last["atr"]):
        return Candidate(name, Signal.NONE, float(last["close"]), None, None, "indicators not ready")

    f, s = d["ema_fast"], d["ema_slow"]
    close = float(last["close"])
    atr = float(last["atr"])
    snap = {"ema_fast": float(last["ema_fast"]), "ema_slow": float(last["ema_slow"]), "atr": atr}

    cross_up = (f.shift(1) <= s.shift(1)) & (f > s)
    up_bars = [i for i, v in enumerate(cross_up) if v]
    since_up = (len(d) - 1 - up_bars[-1]) if up_bars else None
    stop_dist = cfg.trend_stop_atr_mult * atr

    if last["ema_fast"] <= last["ema_slow"]:
        crossed_down = float(d["ema_fast"].iloc[-2]) > float(d["ema_slow"].iloc[-2])
        if crossed_down and cfg.enable_shorts:
            return Candidate(name, Signal.SHORT, close, close + stop_dist,
                             close - cfg.trend_tp_r * stop_dist,
                             f"EMA{cfg.trend_fast}/{cfg.trend_slow} bearish cross, buying puts", snap)
        return Candidate(name, Signal.FLAT, close, None, None,
                         f"ema_fast <= ema_slow (trend over)", snap)

    if since_up is None or since_up > cfg.trend_entry_window:
        return Candidate(name, Signal.NONE, close, None, None,
                         f"no bullish cross within {cfg.trend_entry_window} bars", snap)

    return Candidate(name, Signal.LONG, close, close - stop_dist,
                     close + cfg.trend_tp_r * stop_dist,
                     f"EMA{cfg.trend_fast}/{cfg.trend_slow} bullish cross {since_up} bar(s) ago, buying calls",
                     snap)


STRATEGIES = {"momentum": momentum}
