"""Risk engine tests: sizing from stop distance, circuit breaker, exposure cap,
cooldowns, and the asset-class-specific constraints found live on paper
(whole-share bracket orders for stocks, notional for crypto)."""
import pytest

from bot.risk import RiskEngine
from bot.strategies import Candidate, Signal


def cand(price=100.0, stop=98.0, signal=Signal.LONG, strategy="trend"):
    tp = price + 2 * (price - stop)
    return Candidate(strategy, signal, price, stop, tp, "test")


def review(cfg, c, **kw):
    defaults = dict(
        equity=100_000.0, open_trades={}, position_symbols=set(),
        in_cooldown=False, circuit_breaker_tripped=False, day_start_equity=100_000.0,
    )
    defaults.update(kw)
    return RiskEngine(cfg).review("BTC/USD", c, **defaults)


def test_position_size_derived_from_stop_distance(cfg):
    # 1% of $100k = $1000 budget; $2 stop distance -> 500 units, but the cost
    # cap (10% of budget = $100 at 60bps round trip) limits notional to $16.7k
    d = review(cfg, cand(price=100.0, stop=98.0))
    assert d.allowed, d.reason
    assert d.sizing.qty == pytest.approx(166.67, abs=0.01)
    assert d.sizing.risk_usd == pytest.approx(333.33, abs=0.01)


def test_cost_cap_scales_with_stop_width(cfg):
    # cost cap notional = 10% of budget / 60bps; independent of stop width,
    # so tighter stops now mean *more* risk deployed, not more notional
    tight = review(cfg, cand(price=100.0, stop=98.0))
    wide = review(cfg, cand(price=100.0, stop=95.0))
    assert tight.sizing.qty == pytest.approx(wide.sizing.qty)
    assert tight.sizing.risk_usd < wide.sizing.risk_usd
    # a very wide stop hits the risk budget before the cost cap
    very_wide = review(cfg, cand(price=100.0, stop=90.0))
    assert very_wide.sizing.risk_usd == pytest.approx(1000.0)
    assert very_wide.sizing.qty == pytest.approx(100.0)


def test_daily_circuit_breaker_blocks(cfg):
    d = review(cfg, cand(), equity=96_500.0, day_start_equity=100_000.0)  # 3.5% down
    assert not d.allowed
    assert "circuit breaker" in d.reason


def test_tripped_breaker_blocks_even_after_recovery(cfg):
    d = review(cfg, cand(), equity=100_000.0, day_start_equity=100_000.0,
               circuit_breaker_tripped=True)
    assert not d.allowed


def test_exposure_cap_shared_across_tokens(cfg):
    # 2.5% of equity already at risk; cap is 3% -> only 0.5% ($500) remains
    open_trades = {"ETH/USD": {"risk_usd": 2500.0}}
    d = review(cfg, cand(price=100.0, stop=98.0), open_trades=open_trades)
    assert d.allowed, d.reason
    assert d.sizing.risk_usd <= 500.01


def test_exposure_cap_full_blocks(cfg):
    open_trades = {"ETH/USD": {"risk_usd": 3000.0}}
    d = review(cfg, cand(), open_trades=open_trades)
    assert not d.allowed
    assert "exposure cap" in d.reason


def test_existing_position_blocks_new_entry(cfg):
    d = review(cfg, cand(), position_symbols={"BTCUSD"})
    assert not d.allowed
    assert "already holding" in d.reason


def test_cooldown_blocks(cfg):
    assert not review(cfg, cand(), in_cooldown=True).allowed


def test_shorts_blocked_when_disabled(cfg):
    d = review(cfg, cand(signal=Signal.SHORT, stop=102.0))
    assert not d.allowed
    assert "shorts disabled" in d.reason


def test_min_notional_enforced_on_small_equity(cfg):
    # $500 equity -> $5 risk budget; stop distance $99 -> qty 0.0505 -> notional $5.05 < $10
    d = review(cfg, cand(price=100.0, stop=1.0), equity=500.0, day_start_equity=500.0)
    assert not d.allowed
    assert "minimum" in d.reason


def test_notional_capped_at_cash(cfg):
    # tight stop -> risk sizing implies $133k notional on a $100k account; must cap at cash
    d = review(cfg, cand(price=100.0, stop=99.25), cash=100_000.0)
    assert d.allowed, d.reason
    assert d.sizing.notional_usd <= 95_000.0           # MAX_NOTIONAL_PCT default 95%
    assert d.sizing.risk_usd < 1000.0                  # capped position risks less than budget


def test_stock_bracket_requires_whole_shares(cfg):
    import dataclasses
    stock_cfg = dataclasses.replace(cfg, asset_class="stock")
    # stop distance $2000 -> budget $1000 / $2000 = 0.5 shares -> floor 0 -> blocked
    d = review(stock_cfg, cand(price=100_000.0, stop=98_000.0))
    assert not d.allowed
    assert "too small" in d.reason
    # stop distance $10 -> 100 whole shares -> allowed, qty is an integer
    d2 = review(stock_cfg, cand(price=100.0, stop=90.0))
    assert d2.allowed, d2.reason
    assert d2.sizing.qty == int(d2.sizing.qty)
