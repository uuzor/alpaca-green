"""Pure deterministic strategies: bars in, signal out. No orders, no AI calls.

Both strategies evaluate on the last *completed* bar of the frame passed in
(the caller is responsible for dropping any in-progress bar).

v2 (validated by backtests on Alpaca market data):
- trend:    EMA fast/slow cross + ADX above threshold *and rising* + volume
            confirmation (volume >= TREND_VOL_MULT x volume SMA).
- meanrev:  RSI oversold AND close below the lower Bollinger Band, only in a
            range-bound regime (low ADX + flat slow MA). Exit at the mid band
            (the mean), with an ATR stop.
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
    if {"ema_fast", "bb_lower", "vol_sma"} <= set(df.columns):
        return df   # already enriched (backtester shares one enrichment across strategies)
    out = df.copy()
    out["ema_fast"] = ind.ema(out["close"], cfg.trend_fast)
    out["ema_slow"] = ind.ema(out["close"], cfg.trend_slow)
    out["sma_slow"] = ind.sma(out["close"], cfg.trend_slow)
    out["atr"] = ind.atr(out, cfg.adx_period)
    out["adx"] = ind.adx(out, cfg.adx_period)
    out["rsi"] = ind.rsi(out["close"], cfg.rsi_period)
    out["vol_sma"] = ind.sma(out["volume"], cfg.vol_sma_period)
    mid, upper, lower = ind.bollinger(out["close"], cfg.bb_period, cfg.bb_std)
    out["bb_mid"], out["bb_upper"], out["bb_lower"] = mid, upper, lower
    return out


def trend_following(df: pd.DataFrame, cfg) -> Candidate:
    """EMA crossover, state-based: a bullish cross opens an entry window of
    TREND_ENTRY_WINDOW_BARS bars during which the LONG signal persists (so the
    consecutive-bar confirmation filter can actually confirm it). Filters: ADX
    above threshold (level at the current bar, rising at the cross bar) and
    cross-bar volume >= TREND_VOL_MULT x its average. FLAT on bearish cross."""
    name = "trend"
    d = _enrich(df, cfg)
    if len(d) < cfg.trend_slow + 2:
        return Candidate(name, Signal.NONE, float(df["close"].iloc[-1]), None, None, "warming up")

    last, prev = d.iloc[-1], d.iloc[-2]
    if pd.isna(last["adx"]) or pd.isna(last["atr"]):
        return Candidate(name, Signal.NONE, float(last["close"]), None, None, "indicators not ready")

    f, s = d["ema_fast"], d["ema_slow"]
    crossed_down = prev["ema_fast"] >= prev["ema_slow"] and last["ema_fast"] < last["ema_slow"]

    snap = {"ema_fast": float(last["ema_fast"]), "ema_slow": float(last["ema_slow"]),
            "adx": float(last["adx"]), "adx_prev": float(prev["adx"]), "atr": float(last["atr"]),
            "volume": float(last["volume"]),
            "vol_sma": None if pd.isna(last["vol_sma"]) else float(last["vol_sma"])}

    if crossed_down:
        return Candidate(name, Signal.FLAT, float(last["close"]), None, None,
                         f"EMA{cfg.trend_fast}/{cfg.trend_slow} bearish cross", snap)

    cross_up = (f.shift(1) <= s.shift(1)) & (f > s)
    cross_bars = [i for i, v in enumerate(cross_up) if v]
    bars_since_cross = (len(d) - 1 - cross_bars[-1]) if cross_bars else None

    if (bars_since_cross is None or bars_since_cross > cfg.trend_entry_window
            or last["ema_fast"] <= last["ema_slow"]):
        return Candidate(name, Signal.NONE, float(last["close"]), None, None, "no recent bullish cross", snap)

    cb = d.iloc[cross_bars[-1]]   # the cross bar: event-level filters are checked there
    snap["cross_bars_ago"] = bars_since_cross
    if last["adx"] <= cfg.adx_trend_min:
        return Candidate(name, Signal.NONE, float(last["close"]), None, None,
                         f"cross ignored, ADX {last['adx']:.1f} <= {cfg.adx_trend_min}", snap)
    if len(d) >= 2 and not pd.isna(d["adx"].iloc[cross_bars[-1] - 1]) \
            and cb["adx"] < d["adx"].iloc[cross_bars[-1] - 1]:
        return Candidate(name, Signal.NONE, float(last["close"]), None, None,
                         f"cross ignored, ADX falling at cross ({d['adx'].iloc[cross_bars[-1]-1]:.1f} -> {cb['adx']:.1f})", snap)
    cb_vol_sma = None if pd.isna(cb["vol_sma"]) else float(cb["vol_sma"])
    if cb_vol_sma is not None and cb_vol_sma > 0 and float(cb["volume"]) < cfg.trend_vol_mult * cb_vol_sma:
        return Candidate(name, Signal.NONE, float(last["close"]), None, None,
                         f"cross ignored, weak volume at cross ({cb['volume']:.0f} < "
                         f"{cfg.trend_vol_mult}x avg {cb_vol_sma:.0f})", snap)

    entry = float(last["close"])
    atr_stop = entry - cfg.trend_stop_atr_mult * float(last["atr"])
    # structure stop: below the recent swing low. On small timeframes ATR stops
    # are too tight (noise + costs), so take the wider of the two. If structure
    # is far below entry, a wide TP covers the distance while still R-ratio
    # respecting the actual (and tight) swing stop for sizing.
    swing = float(d["low"].tail(cfg.swing_lookback).min())
    stop = min(atr_stop, swing) if swing < entry else atr_stop
    tp = entry + cfg.trend_tp_r * (entry - atr_stop)
    return Candidate(name, Signal.LONG, entry, stop, tp,
                     f"EMA{cfg.trend_fast}/{cfg.trend_slow} bullish cross {bars_since_cross} bar(s) ago, "
                     f"ADX {last['adx']:.1f}, cross vol {cb['volume']:.0f}", snap)


def mean_reversion(df: pd.DataFrame, cfg) -> Candidate:
    """Oversold bounce off the lower Bollinger Band, only in a range-bound
    regime. FLAT when price reverts to the mid band. Tighter ATR stop than the
    trend strategy."""
    name = "meanrev"
    d = _enrich(df, cfg)
    if len(d) < max(cfg.trend_slow, cfg.bb_period) + 2:
        return Candidate(name, Signal.NONE, float(df["close"].iloc[-1]), None, None, "warming up")

    last = d.iloc[-1]
    needed = (last["rsi"], last["adx"], last["atr"], last["sma_slow"], last["bb_mid"], last["bb_lower"])
    if any(pd.isna(v) for v in needed):
        return Candidate(name, Signal.NONE, float(last["close"]), None, None, "indicators not ready")

    lookback = min(10, len(d) - 1)
    slope = abs(float(last["sma_slow"]) - float(d["sma_slow"].iloc[-1 - lookback])) / float(last["sma_slow"])
    # the regime describes the environment *before* the extreme move: a sharp dip
    # pushes ADX up by itself, so judge range-bound-ness on lagged ADX
    lag = min(cfg.mr_regime_lag, len(d) - 1)
    adx_regime = float(d["adx"].iloc[-1 - lag])
    range_bound = adx_regime < cfg.mr_adx_max and slope < cfg.mr_slope_max

    snap = {"rsi": float(last["rsi"]), "adx": float(last["adx"]), "adx_regime": adx_regime,
            "atr": float(last["atr"]), "bb_mid": float(last["bb_mid"]), "bb_lower": float(last["bb_lower"]),
            "sma_slow_slope": slope, "range_bound": bool(range_bound)}

    close = float(last["close"])
    if close >= float(last["bb_mid"]) and last["rsi"] > 50:
        return Candidate(name, Signal.FLAT, close, None, None,
                         f"reverted to mid band ({close:.6g} >= {last['bb_mid']:.6g}), RSI {last['rsi']:.1f}", snap)

    if last["rsi"] < cfg.rsi_oversold and close < float(last["bb_lower"]):
        if not range_bound:
            return Candidate(name, Signal.NONE, close, None, None,
                             f"oversold ignored, regime not range-bound (ADX regime {adx_regime:.1f}, slope {slope:.4f})", snap)
        atr_stop = close - cfg.mr_stop_atr_mult * float(last["atr"])
        swing = float(d["low"].tail(cfg.swing_lookback).min())
        stop = min(atr_stop, swing) if swing < close else atr_stop
        tp = max(float(last["bb_mid"]), close + cfg.mr_tp_r * (close - stop))
        return Candidate(name, Signal.LONG, close, stop, tp,
                         f"RSI {last['rsi']:.1f} < {cfg.rsi_oversold} and close below lower band "
                         f"({close:.6g} < {last['bb_lower']:.6g}) in range-bound regime", snap)
    if last["rsi"] > cfg.rsi_overbought and close > float(last["bb_upper"]):
        if cfg.enable_shorts and range_bound:
            stop = close + cfg.mr_stop_atr_mult * float(last["atr"])
            tp = min(float(last["bb_mid"]), close - cfg.mr_tp_r * (stop - close))
            return Candidate(name, Signal.SHORT, close, stop, tp,
                             f"RSI {last['rsi']:.1f} > {cfg.rsi_overbought} and close above upper band "
                             f"in range-bound regime", snap)
    return Candidate(name, Signal.NONE, close, None, None, "rsi neutral / inside bands", snap)


STRATEGIES = {"trend": trend_following, "meanrev": mean_reversion}
