"""Main loop (spec §1, §7): three independent clocks.

- Signal clock:   every SIGNAL_POLL_SECONDS, runs both strategies on completed
                  bars only; confirmed entries go risk engine -> AI gate -> execution.
- Position clock: every POSITION_CHECK_SECONDS (faster while bot-managed crypto
                  stops are open), checks take-profit / stop conditions.
- Universe clock: after UNIVERSE_IDLE_MINUTES with no executed trade, runs the
                  AI-gated universe review (rate-limited).

AI is called only at the two gated moments. If the AI gate errors, the trade is
rejected (fails closed) and existing positions keep their stops.
"""
from __future__ import annotations

import logging
import sys
import time
from datetime import datetime, timezone

from . import ai_gate as ai_mod
from . import monitor
from .alpaca_clients import AlpacaGateway
from .ai_gate import AIGate
from .confirmation import ConfirmationTracker
from .config import load_config
from .execution import Executor
from .risk import RiskEngine
from .state import StateStore
from .strategies import STRATEGIES, Signal
from .universe import UniverseManager, token_stats

log = logging.getLogger("bot")


def setup_logging(cfg) -> None:
    import os
    os.makedirs(os.path.dirname(cfg.log_path) or ".", exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(cfg.log_path)],
    )


class Bot:
    def __init__(self, cfg):
        self.cfg = cfg
        self.gw = AlpacaGateway(cfg)
        self.state = StateStore(cfg.state_path)
        self.risk = RiskEngine(cfg)
        self.ai = AIGate(cfg)
        self.exec = Executor(cfg, self.gw, self.state)
        self.universe = UniverseManager(cfg)
        self.tracker = ConfirmationTracker(cfg.confirm_bars)
        self._seen_bar: dict[str, object] = {}
        self._started_at = datetime.now(timezone.utc)

    # ------------------------------------------------------------- signal clock
    def signal_cycle(self) -> None:
        equity_dec, cash_dec = self.gw.account()
        equity, cash = float(equity_dec), float(cash_dec)
        self.state.roll_day_if_needed(equity)
        day_start = self.state.day_start_equity
        if (day_start and day_start > 0
                and (day_start - equity) / day_start * 100 >= self.cfg.daily_loss_circuit_pct
                and not self.state.circuit_breaker_tripped):
            self.state.trip_circuit_breaker()
            log.warning("CIRCUIT BREAKER TRIPPED: equity %.2f vs day start %.2f", equity, day_start)

        bars_by_token = self.gw.bars(list(self.universe.tokens), self.cfg.warmup_bars)
        positions = self.gw.position_symbols()

        for token in self.universe.tokens:
            df = bars_by_token.get(token)
            if not self.universe.ready(df):
                log.info("%s: warming up (%d/%d bars)", token, 0 if df is None else len(df), self.universe.min_bars())
                continue
            last_ts = df.index[-1]
            if self._seen_bar.get(token) == last_ts:
                continue                      # only evaluate new completed bars
            self._seen_bar[token] = last_ts

            for name, strat in STRATEGIES.items():
                key = f"{token}|{name}"
                cand = strat(df, self.cfg)

                # exits are risk-reducing: never gated by confirmation, risk, or AI
                if cand.signal == Signal.FLAT and token in self.state.trades \
                        and self.state.trades[token]["strategy"] == name:
                    self.exec.close_position(token, f"{name} exit: {cand.reason}")
                    self.tracker.reset(key)
                    continue

                if not self.tracker.update(key, cand.signal):
                    continue
                log.info("CONFIRMED SIGNAL %s %s on %s @ %.6g — %s",
                         cand.signal.value, name, token, cand.price, cand.reason)

                decision = self.risk.review(
                    token, cand, equity=equity, cash=cash,
                    open_trades=self.state.trades, position_symbols=positions,
                    in_cooldown=self.state.in_cooldown(token, name),
                    circuit_breaker_tripped=self.state.circuit_breaker_tripped,
                    day_start_equity=day_start,
                )
                self.tracker.reset(key)
                if not decision.allowed:
                    log.info("risk engine blocked %s %s: %s", name, token, decision.reason)
                    self.state.set_cooldown(token, name, self.cfg.signal_cooldown_minutes)
                    continue

                last_bar = df.iloc[-1]
                bars_tail = {
                    "last_bar": {"open": float(last_bar["open"]), "high": float(last_bar["high"]),
                                 "low": float(last_bar["low"]), "close": float(last_bar["close"])},
                    "recent_closes": [float(c) for c in df["close"].tail(10)],
                }
                risk_ctx = {
                    "equity": equity,
                    "daily_dd_pct": ((day_start - equity) / day_start * 100) if day_start else 0.0,
                    "circuit_pct": self.cfg.daily_loss_circuit_pct,
                    "open_risk_usd": sum(float(t.get("risk_usd", 0)) for t in self.state.trades.values()),
                    "proposed_risk_usd": decision.sizing.risk_usd,
                }
                gate = self.ai.validate_trade(token, cand, bars_tail, risk_ctx)
                log.info("AI GATE [%s] %s %s on %s: %s",
                         gate.source, "APPROVED" if gate.approved else "REJECTED", name, token, gate.reasoning)
                self.state.set_cooldown(token, name, self.cfg.signal_cooldown_minutes)
                if not gate.approved:
                    continue

                self.exec.open_position(token, cand, decision.sizing)
                self.state.mark_trade_executed()
                positions.add(token.replace("/", ""))

    # ------------------------------------------------------------ universe clock
    def universe_cycle(self) -> None:
        now = datetime.now(timezone.utc)
        last_trade = self.state.last_trade_executed_at or self._started_at
        idle_min = (now - last_trade).total_seconds() / 60
        if idle_min < self.cfg.universe_idle_minutes:
            return
        last_review = self.state.last_universe_review_at
        if last_review and (now - last_review).total_seconds() < self.cfg.universe_review_cooldown_minutes * 60:
            return

        log.info("UNIVERSE REVIEW triggered (%.0f min without an executed trade)", idle_min)
        tokens = list(self.universe.tokens)
        bars = self.gw.bars(tokens, self.cfg.warmup_bars)
        universe_stats = {t: token_stats(t, bars.get(t), self.cfg) for t in tokens}

        candidate_stats: dict[str, dict] = {}
        if self.cfg.asset_class == "crypto" and self.cfg.cmc_api_key:
            try:
                for row in ai_mod.cmc_top_by_volume(self.cfg):
                    candidate_stats[row["symbol"]] = {
                        "volume_usd": row["volume_24h_usd"], "cmc_rank": row["cmc_rank"],
                        "atr_pct": abs(row.get("percent_change_24h") or 0),
                    }
            except Exception as e:
                log.warning("CoinMarketCap tool failed: %s", str(e)[:150])
        if not candidate_stats:
            cands = [c for c in self.cfg.candidates if c not in tokens]
            cand_bars = self.gw.bars(cands, 60) if cands else {}
            candidate_stats = {c: token_stats(c, cand_bars.get(c), self.cfg) for c in cands}

        decision = self.ai.universe_review(universe_stats, candidate_stats)
        log.info("UNIVERSE REVIEW [%s] action=%s out=%s in=%s — %s",
                 decision.source, decision.action, decision.token_out, decision.token_in, decision.reasoning)

        last_swap = self.state.last_swap_at
        swap_ok = not last_swap or (now - last_swap).total_seconds() >= self.cfg.swap_cooldown_minutes * 60

        if decision.action == "add" and decision.token_in and self.universe.add(decision.token_in):
            pass  # starts cold; warms up before any signal is acted on
        elif decision.action == "replace" and decision.token_out and decision.token_in and swap_ok:
            if decision.token_out in self.state.trades:
                self.exec.close_position(decision.token_out, "universe review replace")
            if self.universe.remove(decision.token_out):
                self.universe.add(decision.token_in)
                self.state.mark_swap()
        elif decision.action == "replace" and not swap_ok:
            log.info("swap suppressed: swap cooldown active")
        self.state.mark_universe_review()

    # ------------------------------------------------------------------- loop
    def run(self) -> None:
        cfg = self.cfg
        log.info("bot starting: env=%s asset_class=%s universe=%s ai_provider=%s",
                 cfg.env, cfg.asset_class, self.universe.tokens, cfg.ai_provider)
        next_signal = next_position = next_universe = 0.0
        while True:
            now = time.time()
            try:
                if now >= next_signal:
                    self.signal_cycle()
                    next_signal = now + cfg.signal_poll_seconds
                if now >= next_position:
                    monitor.position_cycle(cfg, self.gw, self.state, self.exec)
                    next_position = now + monitor.effective_position_interval(cfg, self.state)
                if now >= next_universe:
                    self.universe_cycle()
                    next_universe = now + 60
            except KeyboardInterrupt:
                raise
            except Exception:
                log.exception("cycle failed; continuing")
            time.sleep(2)


def main() -> None:
    cfg = load_config()
    setup_logging(cfg)
    Bot(cfg).run()
