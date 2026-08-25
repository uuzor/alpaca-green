"""Thin wrapper around alpaca-py. Bars come back as DataFrames indexed by
timestamp; the in-progress bar is dropped so strategies only see completed bars.
Retries with exponential backoff on transient errors (incl. HTTP 429)."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
from alpaca.data.historical import CryptoHistoricalDataClient, OptionHistoricalDataClient, StockHistoricalDataClient
from alpaca.data.requests import (
    CryptoBarsRequest, CryptoLatestTradeRequest,
    OptionChainRequest, StockBarsRequest, StockLatestTradeRequest,
)
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from alpaca.trading.client import TradingClient
from alpaca.trading.enums import AssetClass, AssetStatus, ContractType, OrderSide, TimeInForce
from alpaca.trading.requests import GetAssetsRequest, GetOptionContractsRequest, GetOrdersRequest

log = logging.getLogger(__name__)


def _timeframe(minutes: int) -> TimeFrame:
    if minutes % 1440 == 0:
        return TimeFrame(minutes // 1440, TimeFrameUnit.Day)
    if minutes % 60 == 0:
        return TimeFrame(minutes // 60, TimeFrameUnit.Hour)
    return TimeFrame(minutes, TimeFrameUnit.Minute)


def with_retry(fn, *, attempts: int = 5, initial_delay: float = 1.0, what: str = "api call"):
    delay = initial_delay
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as e:
            msg = str(e)
            transient = "429" in msg or "500" in msg or "502" in msg or "503" in msg or "timeout" in msg.lower()
            if attempt == attempts or not transient:
                raise
            log.warning("%s failed (attempt %d/%d): %s — retrying in %.1fs", what, attempt, attempts, msg[:200], delay)
            time.sleep(delay)
            delay *= 2


class AlpacaGateway:
    def __init__(self, cfg):
        self.cfg = cfg
        self.trading = TradingClient(cfg.api_key, cfg.api_secret, paper=cfg.paper)
        if cfg.asset_class == "crypto":
            self.data = CryptoHistoricalDataClient(cfg.api_key, cfg.api_secret)
        else:
            self.data = StockHistoricalDataClient(cfg.api_key, cfg.api_secret)
        # options chain is its own client; only built when needed
        self.options: OptionHistoricalDataClient | None = None
        if cfg.asset_class == "option":
            self.options = OptionHistoricalDataClient(cfg.api_key, cfg.api_secret)
            # options signals are driven by underlying bars
            self.data = StockHistoricalDataClient(cfg.api_key, cfg.api_secret)

    # --- account / positions ----------------------------------------------------
    def account(self) -> tuple[Decimal, Decimal]:
        """(equity, cash)"""
        acct = with_retry(lambda: self.trading.get_account(), what="get_account")
        return Decimal(str(acct.equity)), Decimal(str(acct.cash))

    def equity(self) -> Decimal:
        return self.account()[0]

    def positions(self) -> list:
        return with_retry(lambda: self.trading.get_all_positions(), what="get_all_positions")

    def position_symbols(self) -> set[str]:
        return {p.symbol for p in self.positions()}

    # --- market data ---------------------------------------------------------------
    def bars(self, symbols: list[str], n_bars: int) -> dict[str, pd.DataFrame]:
        """Fetch the last n_bars completed bars per symbol."""
        cfg = self.cfg
        tf = _timeframe(cfg.bar_timeframe_minutes)
        start = datetime.now(timezone.utc) - timedelta(minutes=cfg.bar_timeframe_minutes * (n_bars + 10))
        if cfg.asset_class == "crypto":
            req = CryptoBarsRequest(symbol_or_symbols=symbols, timeframe=tf, start=start)
            barset = with_retry(lambda: self.data.get_crypto_bars(req), what="get_crypto_bars")
        else:
            req = StockBarsRequest(symbol_or_symbols=symbols, timeframe=tf, start=start)
            barset = with_retry(lambda: self.data.get_stock_bars(req), what="get_stock_bars")

        out: dict[str, pd.DataFrame] = {}
        bucket = timedelta(minutes=cfg.bar_timeframe_minutes)
        now = datetime.now(timezone.utc)
        for sym in symbols:
            rows = [
                {"timestamp": b.timestamp, "open": float(b.open), "high": float(b.high),
                 "low": float(b.low), "close": float(b.close), "volume": float(b.volume)}
                for b in barset.data.get(sym, [])
            ]
            if not rows:
                continue
            df = pd.DataFrame(rows).set_index("timestamp").sort_index()
            if len(df) and df.index[-1] + bucket > now:
                df = df.iloc[:-1]   # drop the in-progress bar
            out[sym] = df.tail(n_bars)
        return out

    def historical_bars(self, symbols: list[str], start: datetime, end: datetime) -> dict[str, pd.DataFrame]:
        """Fetch completed bars in [start, end) per symbol, for backtesting."""
        cfg = self.cfg
        tf = _timeframe(cfg.bar_timeframe_minutes)
        out: dict[str, pd.DataFrame] = {}
        for sym in symbols:   # one request per symbol keeps pages small under rate limits
            if cfg.asset_class == "crypto":
                req = CryptoBarsRequest(symbol_or_symbols=sym, timeframe=tf, start=start, end=end)
                barset = with_retry(lambda r=req: self.data.get_crypto_bars(r), what=f"crypto_bars[{sym}]")
            else:
                req = StockBarsRequest(symbol_or_symbols=sym, timeframe=tf, start=start, end=end)
                barset = with_retry(lambda r=req: self.data.get_stock_bars(r), what=f"stock_bars[{sym}]")
            rows = [
                {"timestamp": b.timestamp, "open": float(b.open), "high": float(b.high),
                 "low": float(b.low), "close": float(b.close), "volume": float(b.volume)}
                for b in barset.data.get(sym, [])
            ]
            if rows:
                out[sym] = pd.DataFrame(rows).set_index("timestamp").sort_index()
        return out

    def latest_prices(self, symbols: list[str]) -> dict[str, float]:
        if self.cfg.asset_class == "crypto":
            req = CryptoLatestTradeRequest(symbol_or_symbols=symbols)
            res = with_retry(lambda: self.data.get_crypto_latest_trade(req), what="crypto_latest_trade")
        else:
            req = StockLatestTradeRequest(symbol_or_symbols=symbols)
            res = with_retry(lambda: self.data.get_stock_latest_trade(req), what="stock_latest_trade")
        return {sym: float(t.price) for sym, t in res.items()}

    def tradable_symbols(self, candidates: list[str]) -> set[str]:
        asset_class = AssetClass.CRYPTO if self.cfg.asset_class == "crypto" else AssetClass.US_EQUITY
        req = GetAssetsRequest(asset_class=asset_class, status=AssetStatus.ACTIVE)
        assets = with_retry(lambda: self.trading.get_all_assets(req), what="get_all_assets")
        tradable = {a.symbol for a in assets if a.tradable}
        # asset symbols for crypto come back as "BTC/USD"; normalize both sides
        out = set()
        for c in candidates:
            if c in tradable or c.replace("/", "") in {s.replace("/", "") for s in tradable}:
                out.add(c)
        return out

    # --- options (used when asset_class == "option") ---------------------------------
    def pick_contract(self, underlying: str, side: str, price: float,
                      min_dte_days: int = 21, max_dte_days: int = 45) -> dict | None:
        """Choose a single option contract for a directional signal.

        side is "call" or "put". Picks the contract with strike nearest to
        price * (1 + side_delta) where side_delta = +1% for calls, -1% for puts
        (near-the-money, slight ITM lean for a higher delta and better
        premium-recovery on the channel's modest targets), within the DTE
        window. Returns the contract dict or None if no tradable contract.
        """
        if self.options is None:
            raise RuntimeError("options data client not initialized")
        from alpaca.trading.enums import AssetStatus
        from alpaca.trading.requests import GetOptionContractsRequest
        ctype = ContractType.CALL if side == "call" else ContractType.PUT
        # near-the-money, slight ITM lean
        target_strike = price * (1.0 + 0.01 if ctype == ContractType.CALL else 1.0 - 0.01)
        req = GetOptionContractsRequest(
            underlying_symbols=[underlying],
            status=AssetStatus.ACTIVE,
            expiration_date_gte=(datetime.now(timezone.utc) + timedelta(days=min_dte_days)).date(),
            expiration_date_lte=(datetime.now(timezone.utc) + timedelta(days=max_dte_days)).date(),
            strike_price_gte=str(round(target_strike * 0.9, 2)),
            strike_price_lte=str(round(target_strike * 1.1, 2)),
            type=ctype,
        )
        resp = with_retry(lambda: self.trading.get_option_contracts(req), what="get_option_contracts")
        contracts = list(resp.option_contracts)
        if not contracts:
            return None
        # choose the strike nearest the target
        best = min(contracts, key=lambda c: abs(float(c.strike_price) - target_strike))
        return {
            "symbol": best.symbol, "underlying": underlying, "type": ctype.value,
            "strike": float(best.strike_price), "expiration_date": str(best.expiration_date),
            "size": best.size, "open_interest": best.open_interest,
            "close_price": best.close_price,
        }

    # --- order flow (used by execution.py) -------------------------------------------
    def submit_order(self, req):
        return with_retry(lambda: self.trading.submit_order(req), what="submit_order", attempts=2)

    def close_position(self, symbol: str):
        return with_retry(lambda: self.trading.close_position(symbol), what=f"close_position {symbol}")

    def get_order_by_client_id(self, client_order_id: str):
        return with_retry(lambda: self.trading.get_order_by_client_id(client_order_id),
                          what="get_order_by_client_id")
