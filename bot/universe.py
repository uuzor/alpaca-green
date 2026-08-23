"""Token universe management (spec §6): start with 2, cap at 5, swaps only via
the AI-gated Universe Review, new tokens always start cold until they have
enough bars for both strategies."""
from __future__ import annotations

import logging

import pandas as pd

from . import indicators as ind

log = logging.getLogger(__name__)


class UniverseManager:
    def __init__(self, cfg):
        self.cfg = cfg
        self.tokens: list[str] = list(cfg.universe_start)[: cfg.universe_max]

    def min_bars(self) -> int:
        """Bars needed for both strategies' indicators to be meaningful."""
        return max(self.cfg.trend_slow + 2, 3 * self.cfg.adx_period + self.cfg.rsi_period)

    def ready(self, df: pd.DataFrame | None) -> bool:
        """A token is tradable once it has enough bars for the slowest indicator."""
        if df is None:
            return False
        return len(df) >= self.min_bars()

    def add(self, token: str) -> bool:
        if token in self.tokens or len(self.tokens) >= self.cfg.universe_max:
            return False
        self.tokens.append(token)
        log.info("universe: added %s -> %s", token, self.tokens)
        return True

    def remove(self, token: str) -> bool:
        if token not in self.tokens or len(self.tokens) <= 1:
            return False
        self.tokens.remove(token)
        log.info("universe: removed %s -> %s", token, self.tokens)
        return True


def token_stats(symbol: str, df: pd.DataFrame, cfg) -> dict:
    """Behavior stats for the universe review: volatility, volume trend, spread proxy."""
    if df is None or len(df) < 30:
        return {"symbol": symbol, "bars": 0 if df is None else len(df)}
    atr_now = float(ind.atr(df, cfg.adx_period).iloc[-1])
    close = float(df["close"].iloc[-1])
    bars_per_day = int(24 * 60 / cfg.bar_timeframe_minutes)
    recent = df.tail(bars_per_day)["volume"].sum()
    prior = df.iloc[-2 * bars_per_day: -bars_per_day]["volume"].sum() if len(df) > bars_per_day else recent
    spread_proxy = float(((df["high"] - df["low"]) / df["close"]).tail(50).mean())
    return {
        "symbol": symbol,
        "bars": len(df),
        "atr_pct": round(atr_now / close * 100, 3) if close else 0.0,
        "volume_trend": round(float(recent / prior), 3) if prior else 1.0,
        "volume_usd": round(float((df.tail(bars_per_day)["volume"] * df.tail(bars_per_day)["close"]).sum()), 2),
        "spread_proxy_pct": round(spread_proxy * 100, 4),
    }
