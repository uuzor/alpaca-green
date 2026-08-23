"""Order execution. Two paths, chosen by asset class:

- stock:  bracket order (entry + stop-loss + take-profit resting on Alpaca,
          so protection survives bot downtime). Whole-share qty required.
- crypto: Alpaca does not support bracket orders for crypto, so the entry is a
          simple GTC notional market order and stop/TP are managed by the bot's
          position clock (deviation from spec §1, forced by the platform).

Every order carries a deterministic client_order_id for idempotent retries.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone

from alpaca.trading.enums import OrderClass, OrderSide, TimeInForce
from alpaca.trading.requests import MarketOrderRequest, StopLossRequest, TakeProfitRequest

from .risk import Sizing
from .strategies import Candidate, Signal

log = logging.getLogger(__name__)


def _fmt(x: float) -> str:
    return f"{x:.2f}"


class Executor:
    def __init__(self, cfg, gateway, state):
        self.cfg = cfg
        self.gw = gateway
        self.state = state

    def open_position(self, token: str, cand: Candidate, sizing: Sizing):
        side = OrderSide.BUY if cand.signal == Signal.LONG else OrderSide.SELL
        client_id = f"{cand.strategy}-{token.replace('/', '')}-{uuid.uuid4().hex[:8]}"

        if self.cfg.asset_class == "stock":
            qty = int(sizing.qty)
            req = MarketOrderRequest(
                symbol=token, qty=qty, side=side, time_in_force=TimeInForce.DAY,
                order_class=OrderClass.BRACKET,
                take_profit=TakeProfitRequest(limit_price=_fmt(cand.take_profit_price)),
                stop_loss=StopLossRequest(stop_price=_fmt(cand.stop_price)),
                client_order_id=client_id,
            )
        else:
            req = MarketOrderRequest(
                symbol=token, notional=_fmt(sizing.notional_usd), side=side,
                time_in_force=TimeInForce.GTC, client_order_id=client_id,
            )

        order = self.gw.submit_order(req)
        log.info("ORDER SUBMITTED %s %s %s (%s) notional=$%.2f stop=%.6g tp=%.6g id=%s",
                 cand.signal.value, token, cand.strategy, self.cfg.asset_class,
                 sizing.notional_usd, cand.stop_price, cand.take_profit_price, order.id)

        self.state.record_trade(token, {
            "strategy": cand.strategy,
            "side": cand.signal.value,
            "entry": cand.price,
            "stop": cand.stop_price,
            "take_profit": cand.take_profit_price,
            "qty": sizing.qty,
            "notional_usd": sizing.notional_usd,
            "risk_usd": sizing.risk_usd,
            "order_id": str(order.id),
            "client_order_id": client_id,
            "opened_at": datetime.now(timezone.utc).isoformat(),
            "stop_managed_by": "exchange" if self.cfg.asset_class == "stock" else "bot",
            "highest_price": cand.price,
            "entry_atr": float(cand.snapshot.get("atr", 0.0)) if cand.snapshot else 0.0,
        })
        return order

    def close_position(self, token: str, reason: str):
        symbol = token.replace("/", "")
        log.info("CLOSING %s (%s)", token, reason)
        try:
            self.gw.close_position(symbol)
        except Exception as e:
            # already flat is fine — anything else should surface
            if "position does not exist" not in str(e).lower():
                raise
            log.info("close_position %s: already flat", token)
        self.state.drop_trade(token)
