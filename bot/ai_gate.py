"""AI Gate (spec §4) — the only two places AI is invoked:

4a. validate_trade:   per confirmed + risk-approved signal. Gate, not strategist:
                      approve/reject with reasoning. FAILS CLOSED on any error.
4b. universe_review:  after 60 min with no executed trade. May consult the
                      CoinMarketCap tool for candidate comparison.

Provider is pluggable via AI_GATE_PROVIDER:
  - "openai":    OpenAI-compatible chat/completions endpoint (any vendor).
  - "heuristic": deterministic stand-in (no external calls) so the bot runs
                 with zero AI cost until a real model is wired in.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

import requests

from .strategies import Candidate, Signal

log = logging.getLogger(__name__)


@dataclass
class GateDecision:
    approved: bool
    reasoning: str
    source: str


@dataclass
class UniverseDecision:
    action: str                     # "keep" | "add" | "replace"
    token_out: str | None = None
    token_in: str | None = None
    reasoning: str = ""
    source: str = "heuristic"


# --------------------------------------------------------------------------- LLM

def _chat_json(cfg, system: str, user: str) -> dict:
    """One OpenAI-compatible chat call expecting a JSON object back."""
    resp = requests.post(
        f"{cfg.ai_base_url.rstrip('/')}/chat/completions",
        headers={"Authorization": f"Bearer {cfg.ai_api_key}"},
        json={
            "model": cfg.ai_model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        },
        timeout=cfg.ai_timeout_seconds,
    )
    resp.raise_for_status()
    content = resp.json()["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", content, re.S)
    return json.loads(m.group(0))


TRADE_SYSTEM = """You are a trade-validation gate inside a deterministic trading system.
You do NOT invent trades. You only approve or reject the specific candidate below.
Reject when the signal looks like a mid-anomaly spike, a stale/illiquid print,
a falling knife, or otherwise inconsistent with the indicator context.
Answer with JSON only: {"decision": "approve"|"reject", "reasoning": "<=120 chars"}."""

UNIVERSE_SYSTEM = """You are reviewing the token universe of a deterministic trading bot.
Given per-token stats and candidate tokens, decide whether to keep the universe,
add one token, or replace one token. Prefer "keep" unless a token is clearly
unproductive (collapsing volume, dead volatility) and a candidate is clearly better.
Answer with JSON only:
{"action": "keep"|"add"|"replace", "token_out": "<symbol or null>",
 "token_in": "<symbol or null>", "reasoning": "<=160 chars"}."""


# --------------------------------------------------------------------------- gate

class AIGate:
    def __init__(self, cfg):
        self.cfg = cfg

    # --- 4a: trade validation -------------------------------------------------------
    def validate_trade(self, token: str, cand: Candidate, bars_tail: dict,
                       risk_ctx: dict) -> GateDecision:
        if self.cfg.ai_provider == "openai" and self.cfg.ai_api_key:
            try:
                return self._llm_validate(token, cand, bars_tail, risk_ctx)
            except Exception as e:
                # fail closed: no AI, no trade
                return GateDecision(False, f"AI gate error, failing closed: {str(e)[:150]}", "llm-error")
        return self._heuristic_validate(token, cand, bars_tail, risk_ctx)

    def _llm_validate(self, token, cand, bars_tail, risk_ctx) -> GateDecision:
        user = json.dumps({
            "token": token, "strategy": cand.strategy, "signal": cand.signal.value,
            "price": cand.price, "stop": cand.stop_price, "take_profit": cand.take_profit_price,
            "indicators": cand.snapshot, "recent_bars": bars_tail, "risk": risk_ctx,
        })
        out = _chat_json(self.cfg, TRADE_SYSTEM, user)
        approved = str(out.get("decision", "")).lower() == "approve"
        return GateDecision(approved, str(out.get("reasoning", ""))[:200], "llm")

    def _heuristic_validate(self, token, cand, bars_tail, risk_ctx) -> GateDecision:
        atr = cand.snapshot.get("atr") or 0
        last_bar = bars_tail.get("last_bar") or {}
        bar_range = (last_bar.get("high", 0) or 0) - (last_bar.get("low", 0) or 0)

        if atr > 0 and bar_range > 3 * atr:
            return GateDecision(False, f"rejected: last bar range {bar_range:.4g} > 3x ATR — anomaly spike", "heuristic")
        if cand.signal == Signal.LONG and atr > 0:
            body = (last_bar.get("close", 0) or 0) - (last_bar.get("open", 0) or 0)
            if body < -1.5 * atr:
                return GateDecision(False, "rejected: last bar fell > 1.5x ATR — falling knife", "heuristic")
        if cand.strategy == "meanrev" and cand.signal == Signal.LONG and cand.snapshot.get("rsi", 100) < 15:
            return GateDecision(False, f"rejected: RSI {cand.snapshot['rsi']:.1f} < 15 — possible crash, not a bounce", "heuristic")
        if risk_ctx.get("daily_dd_pct", 0) > 0.8 * risk_ctx.get("circuit_pct", 3):
            return GateDecision(False, "rejected: daily drawdown within 20% of circuit breaker — stand down", "heuristic")
        return GateDecision(True, "approved: signal consistent with indicator context, no anomaly detected", "heuristic")

    # --- 4b: universe review -----------------------------------------------------------
    def universe_review(self, universe_stats: dict, candidate_stats: dict) -> UniverseDecision:
        if self.cfg.ai_provider == "openai" and self.cfg.ai_api_key:
            try:
                return self._llm_universe(universe_stats, candidate_stats)
            except Exception as e:
                log.warning("LLM universe review failed (%s); keeping universe", str(e)[:150])
                return UniverseDecision("keep", reasoning=f"AI error, keeping universe: {str(e)[:100]}", source="llm-error")
        return self._heuristic_universe(universe_stats, candidate_stats)

    def _llm_universe(self, universe_stats, candidate_stats) -> UniverseDecision:
        user = json.dumps({"current_universe": universe_stats, "candidates": candidate_stats})
        out = _chat_json(self.cfg, UNIVERSE_SYSTEM, user)
        action = str(out.get("action", "keep")).lower()
        if action not in ("keep", "add", "replace"):
            action = "keep"
        return UniverseDecision(action, out.get("token_out"), out.get("token_in"),
                                str(out.get("reasoning", ""))[:250], "llm")

    def _heuristic_universe(self, universe_stats, candidate_stats) -> UniverseDecision:
        shaky = [
            sym for sym, s in universe_stats.items()
            if s.get("volume_trend", 1.0) < 0.5 or s.get("atr_pct", 1.0) < 0.05
        ]
        ranked = sorted(
            candidate_stats.items(),
            key=lambda kv: (kv[1].get("volume_usd", 0), kv[1].get("atr_pct", 0)),
            reverse=True,
        )
        if shaky and ranked:
            worst = min(shaky, key=lambda s: universe_stats[s].get("volume_usd", 0))
            best_new = ranked[0][0]
            if best_new not in universe_stats:
                return UniverseDecision("replace", token_out=worst, token_in=best_new,
                                        reasoning=f"{worst} looks unproductive (vol/volume collapse); "
                                                  f"{best_new} has stronger liquidity", source="heuristic")
        return UniverseDecision("keep", reasoning="no token flagged shaky; universe unchanged", source="heuristic")


# --------------------------------------------------------------------------- CoinMarketCap tool

def cmc_top_by_volume(cfg, limit: int = 15) -> list[dict]:
    """CoinMarketCap tool for universe review (spec §4b). Empty list without a key."""
    if not cfg.cmc_api_key:
        return []
    resp = requests.get(
        "https://pro-api.coinmarketcap.com/v1/cryptocurrency/listings/latest",
        headers={"X-CMC_PRO_API_KEY": cfg.cmc_api_key},
        params={"limit": limit, "convert": "USD", "sort": "volume_24h", "sort_dir": "desc"},
        timeout=cfg.ai_timeout_seconds,
    )
    resp.raise_for_status()
    out = []
    for row in resp.json().get("data", []):
        q = row["quote"]["USD"]
        out.append({
            "symbol": f"{row['symbol']}/USD",
            "cmc_rank": row.get("cmc_rank"),
            "volume_24h_usd": q.get("volume_24h"),
            "market_cap_usd": q.get("market_cap"),
            "percent_change_24h": q.get("percent_change_24h"),
        })
    return out
