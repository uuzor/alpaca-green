import numpy as np
import pandas as pd
import pytest

from bot.config import load_config


def make_df(closes, spread=0.002, volume=100.0, freq="5min"):
    closes = np.asarray(closes, dtype=float)
    volume = np.broadcast_to(np.asarray(volume, dtype=float), closes.shape).copy()
    idx = pd.date_range("2026-01-01", periods=len(closes), freq=freq, tz="UTC")
    return pd.DataFrame({
        "open": closes,
        "high": closes * (1 + spread),
        "low": closes * (1 - spread),
        "close": closes,
        "volume": volume,
    }, index=idx)


@pytest.fixture
def cfg():
    return load_config(".env")
