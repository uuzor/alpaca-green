"""Strategy tests on synthetic bars. Deterministic data in, signal out.
Cross/firing bar indices below were verified empirically against the indicator
implementations."""
import numpy as np

from bot.strategies import Signal, mean_reversion, trend_following
from tests.conftest import make_df


def _vshape():
    # decline then sharp rise; EMA(10)/EMA(50) bullish cross lands at bar 139 with ADX ~55 rising
    return list(np.linspace(120, 90, 120)) + list(np.linspace(90, 115, 80))


def test_trend_fires_long_on_bullish_cross_with_trend(cfg):
    closes = _vshape()
    vol = np.full(len(closes), 100.0)
    vol[135:140] = [100, 150, 200, 250, 300]   # volume confirmation around the cross
    df = make_df(closes, volume=vol).iloc[:140]
    cand = trend_following(df, cfg)
    assert cand.signal == Signal.LONG, cand.reason
    assert cand.stop_price < cand.price
    assert cand.take_profit_price > cand.price
    assert cand.snapshot["adx"] > cfg.adx_trend_min
    assert cand.snapshot["adx"] >= cand.snapshot["adx_prev"]


def test_trend_blocks_cross_on_weak_volume(cfg):
    closes = _vshape()
    vol = np.full(len(closes), 200.0)
    vol[139] = 100.0   # cross bar at half its average, below the 1.0x threshold
    df = make_df(closes, volume=vol).iloc[:140]
    cand = trend_following(df, cfg)
    assert cand.signal == Signal.NONE, cand.reason
    assert "volume" in cand.reason


def test_trend_ignores_crossover_in_chop(cfg):
    t = np.arange(300)
    closes = 100 + 3 * np.sin(t / 3.0)
    cand = trend_following(make_df(closes), cfg)
    assert cand.signal in (Signal.NONE, Signal.FLAT)


def test_trend_flat_on_bearish_cross(cfg):
    # long ramp up then a decline; EMA bearish cross lands at bar 181
    closes = list(np.linspace(100, 130, 160)) + list(np.linspace(130, 100, 140))
    df = make_df(closes).iloc[:182]
    cand = trend_following(df, cfg)
    assert cand.signal == Signal.FLAT, cand.reason


def _meanrev_series():
    # mean-reverting noise (seed 42) + a 4-bar dip: RSI ~24, ADX ~17, flat slow
    # MA, close below the lower Bollinger band. Verified empirically.
    rng = np.random.default_rng(42)
    n = 170
    x = np.zeros(n)
    eps = rng.normal(0, 0.35, n)
    for i in range(1, n):
        x[i] = 0.985 * x[i - 1] + eps[i]
    return list(100 + x) + [97.5, 96.0, 95.0, 94.5]


def test_meanrev_fires_long_when_oversold_below_band_and_range_bound(cfg):
    cand = mean_reversion(make_df(_meanrev_series(), spread=0.001), cfg)
    assert cand.signal == Signal.LONG, cand.reason
    assert cand.snapshot["rsi"] < cfg.rsi_oversold
    assert cand.snapshot["range_bound"] is True
    assert cand.price < cand.snapshot["bb_lower"]
    assert cand.take_profit_price > cand.price
    assert cand.stop_price < cand.price


def test_meanrev_requires_close_below_lower_band(cfg):
    closes = _meanrev_series()
    closes[-1] = 96.5   # above the lower band (~95.4) but still weak
    cand = mean_reversion(make_df(closes, spread=0.001), cfg)
    assert cand.signal != Signal.LONG, cand.reason


def test_meanrev_skips_oversold_in_strong_downtrend(cfg):
    closes = list(np.linspace(150, 90, 200))
    cand = mean_reversion(make_df(closes), cfg)
    assert cand.signal != Signal.LONG, cand.reason


def test_meanrev_flat_when_reverted_to_mid_band(cfg):
    t = np.arange(160)
    closes = list(100 + 0.3 * np.sin(t / 8.0)) + [101, 103, 106, 109, 112]
    cand = mean_reversion(make_df(closes, spread=0.001), cfg)
    assert cand.signal == Signal.FLAT, cand.reason


def test_strategies_report_warming_up_on_short_history(cfg):
    df = make_df([100.0, 100.1, 100.2])
    assert trend_following(df, cfg).signal == Signal.NONE
    assert mean_reversion(df, cfg).signal == Signal.NONE
