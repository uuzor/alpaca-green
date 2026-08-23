"""Live paper-trading integration smoke test. Submits one real (paper) order
through the full execution path: risk sizing -> AI gate -> execution -> state
-> position monitor -> close. Run manually, never in CI:

    .venv/bin/python scripts/integration_smoke.py
"""
import sys
import time

sys.path.insert(0, ".")

from bot import monitor
from bot.ai_gate import AIGate
from bot.alpaca_clients import AlpacaGateway
from bot.config import load_config
from bot.execution import Executor
from bot.risk import RiskEngine
from bot.state import StateStore
from bot.strategies import Candidate, Signal


def main():
    cfg = load_config(".env")
    gw = AlpacaGateway(cfg)
    state = StateStore("state/smoke_state.json")
    risk = RiskEngine(cfg)
    gate = AIGate(cfg)
    ex = Executor(cfg, gw, state)

    token = "BTC/USD"
    price = gw.latest_prices([token])[token]
    atr = price * 0.005   # synthetic 0.5% ATR for stop/TP placement
    cand = Candidate("trend", Signal.LONG, price, price - 1.5 * atr, price + 3 * atr,
                     "integration smoke", {"atr": atr})

    equity_dec, cash_dec = gw.account()
    equity, cash = float(equity_dec), float(cash_dec)
    state.roll_day_if_needed(equity)
    decision = risk.review(token, cand, equity=equity, cash=cash, open_trades=state.trades,
                           position_symbols=gw.position_symbols(), in_cooldown=False,
                           circuit_breaker_tripped=False, day_start_equity=state.day_start_equity)
    assert decision.allowed, decision.reason
    print(f"risk: allowed, qty={decision.sizing.qty:.6f} notional=${decision.sizing.notional_usd:.2f} "
          f"risk=${decision.sizing.risk_usd:.2f}")

    g = gate.validate_trade(token, cand, {"last_bar": {"open": price, "high": price * 1.001,
                                                       "low": price * 0.999, "close": price}},
                            {"equity": equity, "daily_dd_pct": 0.0, "circuit_pct": 3.0,
                             "open_risk_usd": 0, "proposed_risk_usd": decision.sizing.risk_usd})
    assert g.approved, g.reasoning
    print(f"gate: APPROVED [{g.source}] {g.reasoning}")

    order = ex.open_position(token, cand, decision.sizing)
    print(f"order: {order.id} status={order.status} client_order_id={order.client_order_id}")
    assert token in state.trades and state.trades[token]["order_id"] == str(order.id)

    time.sleep(5)   # let the market order fill
    monitor.position_cycle(cfg, gw, state, ex)
    syms = gw.position_symbols()
    print(f"positions after monitor: {syms}")
    assert token.replace("/", "") in syms, "expected open BTC position"
    assert token in state.trades, "wide stop/TP should not have fired"

    ex.close_position(token, "integration smoke cleanup")
    time.sleep(3)
    assert token not in state.trades
    print(f"closed. equity: {gw.equity()}")
    print("INTEGRATION SMOKE PASSED")


if __name__ == "__main__":
    main()
