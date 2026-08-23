"""Technical indicators, pandas-based, Wilder smoothing where the canonical
definition calls for it (RSI, ATR, ADX)."""
from __future__ import annotations

import pandas as pd


def sma(s: pd.Series, n: int) -> pd.Series:
    return s.rolling(n).mean()


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def true_range(df: pd.DataFrame) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev_close).abs(),
        (df["low"] - prev_close).abs(),
    ], axis=1).max(axis=1)
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return true_range(df).ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()
    rs = avg_gain / avg_loss
    out = 100.0 - 100.0 / (1.0 + rs)
    return out.where(avg_loss != 0, 100.0)


def adx(df: pd.DataFrame, n: int = 14) -> pd.Series:
    high, low = df["high"], df["low"]
    plus_dm = high.diff()
    minus_dm = -low.diff()
    plus_dm = plus_dm.where((plus_dm > minus_dm) & (plus_dm > 0), 0.0)
    minus_dm = minus_dm.where((minus_dm > plus_dm) & (minus_dm > 0), 0.0)
    atr_w = atr(df, n)
    plus_di = 100.0 * plus_dm.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean() / atr_w
    minus_di = 100.0 * minus_dm.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean() / atr_w
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di)
    return dx.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()


def zscore(s: pd.Series, n: int = 20) -> pd.Series:
    mu = s.rolling(n).mean()
    sigma = s.rolling(n).std(ddof=0)
    return (s - mu) / sigma


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> tuple[pd.Series, pd.Series, pd.Series]:
    """(middle, upper, lower) bands: SMA(n) +/- k * population stdev(n)."""
    mid = close.rolling(n).mean()
    sigma = close.rolling(n).std(ddof=0)
    return mid, mid + k * sigma, mid - k * sigma
