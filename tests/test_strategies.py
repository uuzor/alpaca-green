"""Momentum strategy tests on synthetic bars. Deterministic data in, signal
out. Cross/firing bar indices below were verified empirically against the
indicator implementations."""
import numpy as np

from bot.strategies import Signal, momentum
from tests.conftest import make_df


def _vshape():
    # decline then sharp rise; EMA(20)/EMA(100) bullish cross lands at bar 157
    return list(np.linspace(120, 90, 120)) + list(np.linspace(90, 115, 80))


def test_momentum_fires_long_on_bullish_cross(cfg):
    df = make_df(_vshape()).iloc[:158]
    cand = momentum(df, cfg)
    assert cand.signal == Signal.LONG, cand.reason
    assert cand.stop_price < cand.price
    assert cand.take_profit_price > cand.price
    stop_dist = cand.price - cand.stop_price
    assert abs((cand.take_profit_price - cand.price) - cfg.trend_tp_r * stop_dist) < 1e-9


def test_momentum_none_after_entry_window_expires(cfg):
    df = make_df(_vshape()).iloc[:162]   # 4 bars after the cross (window is 3)
    cand = momentum(df, cfg)
    assert cand.signal == Signal.NONE, cand.reason
    assert "no bullish cross" in cand.reason


def test_momentum_flat_in_chop(cfg):
    t = np.arange(300)
    closes = 100 + 3 * np.sin(t / 3.0)
    cand = momentum(make_df(closes), cfg)
    assert cand.signal in (Signal.NONE, Signal.FLAT)


def test_momentum_flat_on_bearish_cross_when_shorts_disabled(cfg):
    # long ramp up then a decline; EMA(20)/EMA(100) bearish cross lands at bar 201
    closes = list(np.linspace(100, 130, 160)) + list(np.linspace(130, 100, 140))
    df = make_df(closes).iloc[:202]
    cand = momentum(df, cfg)
    assert cand.signal == Signal.FLAT, cand.reason


def test_momentum_short_on_bearish_cross_when_enabled(cfg):
    import dataclasses
    cfg2 = dataclasses.replace(cfg, enable_shorts=True)
    closes = list(np.linspace(100, 130, 160)) + list(np.linspace(130, 100, 140))
    df = make_df(closes).iloc[:202]
    cand = momentum(df, cfg2)
    assert cand.signal == Signal.SHORT, cand.reason
    assert cand.stop_price > cand.price
    assert cand.take_profit_price < cand.price


def test_momentum_reports_warming_up_on_short_history(cfg):
    df = make_df([100.0, 100.1, 100.2])
    assert momentum(df, cfg).signal == Signal.NONE
