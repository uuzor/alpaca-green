"""Backtest engine tests on synthetic bars. Exercises the real pipeline:
strategies -> confirmation -> risk engine -> heuristic AI gate -> simulated
fills -> metrics -> artifact files. No mocks."""
import json
import os
from datetime import timezone

import numpy as np
import pytest

from bot.backtest import Backtester, write_artifacts
from tests.conftest import make_df


def _series_with_bounce():
    # 120-bar decline then 80-bar rise: EMA(10)/EMA(50) bullish cross ~bar 139
    # (verified empirically), so the momentum strategy fires at least once.
    return list(np.linspace(120, 90, 120)) + list(np.linspace(90, 115, 80))


@pytest.fixture
def bt_result(cfg):
    import dataclasses
    # force heuristic gate: tests must be deterministic regardless of
    # AI_GATE_PROVIDER in .env (a flaky upstream would make tests non-deterministic)
    cfg = dataclasses.replace(cfg, ai_provider="heuristic", ai_api_key="")
    # index frequency must match BAR_TIMEFRAME_MINUTES from .env (15), so the
    # backtester's bars-per-day math and the time-stop align with the config
    freq = f"{cfg.bar_timeframe_minutes}min"
    df = make_df(_series_with_bounce(), spread=0.001, freq=freq)
    bt = Backtester(cfg, {"TEST/USD": df}, 100_000.0)
    metrics = bt.run()
    return bt, metrics


def test_pipeline_produces_confirmed_trade(bt_result):
    bt, metrics = bt_result
    assert metrics["n_trades"] >= 1
    t = bt.trades[0]
    assert t.strategy == "momentum"
    assert t.side == "LONG"
    assert t.exit_reason in ("stop_loss", "take_profit", "end_of_data") or t.exit_reason.startswith("flat:")
    assert metrics["final_equity"] != metrics["initial_equity"]


def test_fees_applied_when_nonzero(cfg):
    import dataclasses
    cfg = dataclasses.replace(cfg, ai_provider="heuristic", ai_api_key="", fee_bps_stock=25.0)
    freq = f"{cfg.bar_timeframe_minutes}min"
    df = make_df(_series_with_bounce(), spread=0.001, freq=freq)
    bt = Backtester(cfg, {"TEST/USD": df}, 100_000.0)
    bt.run()
    assert bt.trades and bt.trades[0].fees_usd > 0


def test_equity_curve_covers_all_bars(bt_result):
    bt, _ = bt_result
    assert len(bt.equity_curve) == len(_series_with_bounce())
    assert all(e > 0 for _, e in bt.equity_curve)


def test_metrics_shape(bt_result):
    _, m = bt_result
    for key in ("total_return_pct", "max_drawdown_pct", "sharpe_annualized", "win_rate_pct",
                "avg_pnl_r", "total_fees_usd", "per_strategy", "per_symbol",
                "blocked_by_risk", "blocked_by_gate"):
        assert key in m
    assert 0.0 <= m["max_drawdown_pct"] <= 100.0


def test_fees_reduce_pnl(cfg):
    # same series with zero fees must be >= the fee'd result
    import dataclasses
    freq = f"{cfg.bar_timeframe_minutes}min"
    df = make_df(_series_with_bounce(), spread=0.001, freq=freq)
    with_fees = Backtester(cfg, {"TEST/USD": df}, 100_000.0).run()
    free_cfg = dataclasses.replace(cfg, fee_bps_crypto=0.0, fee_bps_stock=0.0, slippage_bps=0.0)
    without_fees = Backtester(free_cfg, {"TEST/USD": df}, 100_000.0).run()
    assert without_fees["final_equity"] >= with_fees["final_equity"]


def test_artifacts_written(cfg, bt_result, tmp_path):
    bt, metrics = bt_result
    outdir = str(tmp_path / "run1")
    from datetime import datetime
    write_artifacts(outdir, cfg, bt, metrics, ["TEST/USD"],
                    datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 1, 2, tzinfo=timezone.utc))
    for name in ("config.json", "data_fingerprint.json", "summary.json",
                 "trades.csv", "equity_curve.csv", "report.md", "notes.md"):
        assert os.path.exists(os.path.join(outdir, name)), name
    summary = json.load(open(os.path.join(outdir, "summary.json")))
    assert summary["n_trades"] == metrics["n_trades"]
    report = open(os.path.join(outdir, "report.md")).read()
    assert "hypothetical historical simulation" in report   # required disclosure
    assert "api_key" not in open(os.path.join(outdir, "config.json")).read().lower()  # no secrets
