"""Deterministic risk engine (spec §3). Runs on every confirmed candidate BEFORE
the AI gate. If it blocks a trade, the AI is never called.

Position size is derived from stop distance: qty = risk_budget / stop_distance,
so a wider stop means a smaller position — never a flat share count.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

from .strategies import Candidate, Signal


@dataclass
class Sizing:
    qty: float            # whole shares for stocks, fractional for crypto
    notional_usd: float
    risk_usd: float


@dataclass
class RiskDecision:
    allowed: bool
    reason: str
    sizing: Sizing | None = None


def _money(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_DOWN))


class RiskEngine:
    def __init__(self, cfg):
        self.cfg = cfg

    def review(self, token: str, cand: Candidate, *, equity: float,
               open_trades: dict, position_symbols: set[str],
               in_cooldown: bool, circuit_breaker_tripped: bool,
               day_start_equity: float | None, cash: float | None = None) -> RiskDecision:
        cfg = self.cfg
        pos_symbol = token.replace("/", "")

        if cand.signal not in (Signal.LONG, Signal.SHORT):
            return RiskDecision(False, f"not an entry signal ({cand.signal.value})")
        if cand.signal == Signal.SHORT and not cfg.enable_shorts:
            return RiskDecision(False, "shorts disabled")
        if cand.stop_price is None:
            return RiskDecision(False, "candidate has no stop price")
        if pos_symbol in position_symbols or token in open_trades:
            return RiskDecision(False, f"already holding a position in {token}")
        if circuit_breaker_tripped:
            return RiskDecision(False, "daily loss circuit breaker tripped — no new entries today")
        if day_start_equity is not None and day_start_equity > 0:
            daily_dd = (day_start_equity - equity) / day_start_equity * 100.0
            if daily_dd >= cfg.daily_loss_circuit_pct:
                return RiskDecision(False, f"daily loss {daily_dd:.2f}% >= {cfg.daily_loss_circuit_pct}% circuit breaker")
        if in_cooldown:
            return RiskDecision(False, f"({token}, {cand.strategy}) is in cooldown")

        stop_distance = abs(cand.price - cand.stop_price)
        if stop_distance <= 0:
            return RiskDecision(False, "zero stop distance")

        per_trade_budget = equity * cfg.risk_per_trade_pct / 100.0
        used_risk = sum(float(t.get("risk_usd", 0.0)) for t in open_trades.values())
        remaining_capacity = equity * cfg.max_total_risk_pct / 100.0 - used_risk
        budget = min(per_trade_budget, remaining_capacity)
        if budget <= 0:
            return RiskDecision(False, f"exposure cap reached (open risk ${used_risk:.2f})")

        qty = budget / stop_distance

        # risk sizing can imply leverage; cap notional at what the account can fund
        max_notional = min(
            equity * cfg.max_notional_pct / 100.0,
            cash if cash is not None else equity,
        )
        # ... and keep round-trip trading costs inside a fraction of the risk
        # budget: cost(notional) = notional * 2 * (slippage + fee) <= budget * cap
        fee_bps = cfg.fee_bps_crypto if cfg.asset_class == "crypto" else cfg.fee_bps_stock
        cost_frac = 2.0 * (cfg.slippage_bps + fee_bps) / 1e4
        if cost_frac > 0:
            max_notional = min(max_notional,
                               budget * cfg.max_cost_pct_of_risk / 100.0 / cost_frac)
        if qty * cand.price > max_notional:
            qty = max_notional / cand.price

        if cfg.asset_class == "stock":
            qty = math.floor(qty)  # bracket orders require whole shares
            if qty < 1:
                return RiskDecision(False, f"position too small ({qty} shares) for bracket order")
        notional = _money(qty * cand.price)
        if notional < cfg.min_notional_usd:
            return RiskDecision(False, f"notional ${notional:.2f} below minimum ${cfg.min_notional_usd:.2f}")

        sizing = Sizing(qty=qty, notional_usd=notional, risk_usd=_money(qty * stop_distance))
        return RiskDecision(True, "ok", sizing)
