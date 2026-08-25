"""Heuristic AI-gate tests: deterministic fallback must approve clean signals
and reject anomalies. Real code path, no mocks."""
import dataclasses

from bot.ai_gate import AIGate
from bot.strategies import Candidate, Signal


def make_gate(cfg):
    # force heuristic: tests must be deterministic regardless of AI_GATE_PROVIDER
    return AIGate(dataclasses.replace(cfg, ai_provider="heuristic", ai_api_key=""))


def long_cand(strategy="trend", rsi=50.0, atr=2.0):
    return Candidate(strategy, Signal.LONG, 100.0, 97.0, 106.0, "test",
                     {"atr": atr, "rsi": rsi})


def bars_tail(open_=99.5, high=101.0, low=99.0, close=100.5):
    return {"last_bar": {"open": open_, "high": high, "low": low, "close": close},
            "recent_closes": [100.0] * 10}


RISK = {"equity": 100_000, "daily_dd_pct": 0.5, "circuit_pct": 3.0, "open_risk_usd": 0}


def test_clean_signal_approved(cfg):
    d = make_gate(cfg).validate_trade("BTC/USD", long_cand(), bars_tail(), RISK)
    assert d.approved, d.reasoning


def test_anomaly_spike_rejected(cfg):
    # bar range 10 > 3x ATR(2)
    d = make_gate(cfg).validate_trade("BTC/USD", long_cand(), bars_tail(high=105.0, low=95.0), RISK)
    assert not d.approved


def test_falling_knife_rejected(cfg):
    # body -4 < -1.5x ATR(2)
    d = make_gate(cfg).validate_trade("BTC/USD", long_cand(), bars_tail(open_=102.0, close=98.0), RISK)
    assert not d.approved


def test_extreme_oversold_meanrev_rejected(cfg):
    d = make_gate(cfg).validate_trade("BTC/USD", long_cand(strategy="meanrev", rsi=12.0), bars_tail(), RISK)
    assert not d.approved


def test_near_circuit_breaker_rejected(cfg):
    d = make_gate(cfg).validate_trade("BTC/USD", long_cand(), bars_tail(),
                                      {**RISK, "daily_dd_pct": 2.6})
    assert not d.approved


def test_heuristic_universe_review_keeps_healthy_universe(cfg):
    stats = {"BTC/USD": {"volume_trend": 1.2, "atr_pct": 0.8, "volume_usd": 1e9},
             "ETH/USD": {"volume_trend": 0.9, "atr_pct": 0.7, "volume_usd": 5e8}}
    d = make_gate(cfg).universe_review(stats, {"SOL/USD": {"volume_usd": 3e8, "atr_pct": 1.0}})
    assert d.action == "keep"


def test_heuristic_universe_review_replaces_shaky_token(cfg):
    stats = {"BTC/USD": {"volume_trend": 1.2, "atr_pct": 0.8, "volume_usd": 1e9},
             "ETH/USD": {"volume_trend": 0.3, "atr_pct": 0.7, "volume_usd": 5e8}}  # volume collapsed
    d = make_gate(cfg).universe_review(stats, {"SOL/USD": {"volume_usd": 3e8, "atr_pct": 1.0}})
    assert d.action == "replace"
    assert d.token_out == "ETH/USD"
    assert d.token_in == "SOL/USD"
