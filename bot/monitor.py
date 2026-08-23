"""Position clock (spec §5). For stocks the bracket order manages both legs on
the exchange; here we only reconcile state. For crypto the bot manages both
stop-loss and take-profit, so this cycle runs faster when crypto trades are open
(crypto_stop_check_seconds) — spec §1's 10-minute cadence applies to the
exchange-bracket path, where downside protection doesn't depend on the bot.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def position_cycle(cfg, gateway, state, executor) -> None:
    trades = state.trades
    positions = gateway.positions()
    by_symbol = {p.symbol: p for p in positions}

    # reconcile: state trades whose position is gone (stopped/TP'd by exchange, or closed)
    for token in list(trades):
        if token.replace("/", "") not in by_symbol:
            log.info("position %s no longer open — dropping trade record", token)
            state.drop_trade(token)

    crypto_open = [t for t, m in trades.items()
                   if m.get("stop_managed_by") == "bot" and t.replace("/", "") in by_symbol]
    if not crypto_open:
        return  # exchange brackets are babysitting the rest

    prices = gateway.latest_prices(crypto_open)
    for token in crypto_open:
        meta = trades[token]
        price = prices.get(token)
        if price is None:
            continue
        side = meta.get("side", "LONG")
        stop, tp = float(meta["stop"]), float(meta["take_profit"])
        if side == "LONG":
            if price <= stop:
                executor.close_position(token, f"bot stop-loss hit: {price:.6g} <= {stop:.6g}")
            elif price >= tp:
                executor.close_position(token, f"take-profit hit: {price:.6g} >= {tp:.6g}")
        else:
            if price >= stop:
                executor.close_position(token, f"bot stop-loss hit: {price:.6g} >= {stop:.6g}")
            elif price <= tp:
                executor.close_position(token, f"take-profit hit: {price:.6g} <= {tp:.6g}")


def effective_position_interval(cfg, state) -> int:
    if any(m.get("stop_managed_by") == "bot" for m in state.trades.values()):
        return cfg.crypto_stop_check_seconds
    return cfg.position_check_seconds
