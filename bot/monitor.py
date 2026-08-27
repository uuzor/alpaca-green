"""Position clock (spec §5). For stocks the bracket order manages both legs on
the exchange; for crypto the bot manages both stop-loss and take-profit, plus
trailing stops and a time stop. The clock runs faster when crypto trades are
open (crypto_stop_check_seconds).
"""
from __future__ import annotations

import logging
from datetime import timezone
from datetime import datetime

log = logging.getLogger(__name__)


# --- trailing-stop engine used by the live monitor and the backtester -------
def trail_level(entry: float, original_stop: float, highest: float, atr: float | None) -> float:
    """Best stop given trade high: breakeven at >=1R, ATR trail at >=2R, else original."""
    stop = original_stop
    r = max(entry - original_stop, 0.0)
    gain = highest - entry
    if r > 0 and gain >= 2 * r and atr and atr > 0:
        stop = max(stop, highest - 2 * atr)
    elif r > 0 and gain >= r:
        stop = max(stop, entry)
    return stop


def time_stop(entry_time: datetime, now: datetime, hours: float) -> bool:
    """Give up trades that haven't reached TP within the time limit."""
    return (now - entry_time).total_seconds() >= hours * 3600


def position_cycle(cfg, gateway, state, executor) -> None:
    trades = state.trades
    positions = gateway.positions()
    by_symbol = {p.symbol: p for p in positions}

    # reconcile: state trades whose position is gone (stopped/TP'd by exchange, or closed)
    for token in list(trades):
        if token.replace("/", "") not in by_symbol:
            log.info("position %s no longer open — dropping trade record", token)
            state.drop_trade(token)

    bot_managed = [t for t, m in trades.items()
                   if m.get("stop_managed_by") == "bot" and t.replace("/", "") in by_symbol]
    if not bot_managed:
        return  # exchange brackets are babysitting the rest

    # options positions: monitor the *underlying* for stop/TP, close the option
    options_open = [t for t in bot_managed if trades[t].get("underlying")]
    crypto_open = [t for t in bot_managed if not trades[t].get("underlying")]

    if options_open:
        # underlying prices drive the channel's stop/TP
        underlyings = {trades[t]["underlying"] for t in options_open}
        prices = gateway.latest_prices(list(underlyings))
        for token in options_open:
            meta = trades[token]
            underlying = meta["underlying"]
            price = prices.get(underlying)
            if price is None:
                continue
            side = meta.get("side", "LONG")
            stop = float(meta["stop"])
            tp = float(meta["take_profit"])
            opened = meta.get("opened_at")
            opened_dt = datetime.fromisoformat(opened) if opened else None
            if opened_dt and time_stop(opened_dt, datetime.now(timezone.utc), cfg.time_stop_hours):
                executor.close_position(token, f"time stop after {cfg.time_stop_hours}h")
                continue
            if side == "LONG":
                if price <= stop:
                    executor.close_position(token, f"underlying stop: {price:.6g} <= {stop:.6g}")
                elif price >= tp:
                    executor.close_position(token, f"underlying TP: {price:.6g} >= {tp:.6g}")
            else:
                if price >= stop:
                    executor.close_position(token, f"underlying stop: {price:.6g} >= {stop:.6g}")
                elif price <= tp:
                    executor.close_position(token, f"underlying TP: {price:.6g} <= {tp:.6g}")

    if not crypto_open:
        return

    prices = gateway.latest_prices(crypto_open)
    for token in crypto_open:
        meta = trades[token]
        price = prices.get(token)
        if price is None:
            continue
        side = meta.get("side", "LONG")
        entry = float(meta["entry"])
        stop = float(meta["stop"])
        tp = float(meta["take_profit"])

        # trailing stop + time stop (bot-side adjustment; exchange sees none)
        if side == "LONG":
            highest = max(float(meta.get("highest_price", entry)), price)
            meta["highest_price"] = highest
            atr = float(meta.get("entry_atr", 0.0)) or None
            stop = trail_level(entry, stop, highest, atr)

        opened = meta.get("opened_at")
        opened_dt = datetime.fromisoformat(opened) if opened else None
        if opened_dt and time_stop(opened_dt, datetime.now(timezone.utc), cfg.time_stop_hours):
            executor.close_position(token, f"time stop after {cfg.time_stop_hours}h")
            continue

        if side == "LONG":
            if price <= stop:
                executor.close_position(token, f"stop-loss hit: {price:.6g} <= trailed {stop:.6g}")
            elif price >= tp:
                executor.close_position(token, f"take-profit hit: {price:.6g} >= {tp:.6g}")
        else:
            if price >= stop:
                executor.close_position(token, f"stop-loss hit: {price:.6g} >= {stop:.6g}")
            elif price <= tp:
                executor.close_position(token, f"take-profit hit: {price:.6g} <= {tp:.6g}")


def effective_position_interval(cfg, state) -> int:
    if any(m.get("stop_managed_by") == "bot" for m in state.trades.values()):
        return cfg.crypto_stop_check_seconds
    return cfg.position_check_seconds
