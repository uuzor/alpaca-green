"""Deterministic backtest engine. Runs the *same* strategy, confirmation,
risk-engine, and (heuristic) AI-gate code the live bot uses, bar by bar over
historical Alpaca market data, with an explicit fill model.

Fill model (documented in every report):
- signals evaluate on a completed bar close; entries fill at the NEXT bar open
  +/- slippage (BT_SLIPPAGE_BPS) plus a per-side fee (BT_FEE_BPS of notional)
- stop-loss exits fill at the stop price minus slippage (stop-market);
  take-profit exits fill at the TP price (limit, no slippage); both sides fee'd
- if a bar's range spans both stop and TP, the STOP is assumed to fill first
  (pessimistic)
- strategy FLAT exits fill at the next bar open
- indicator windows match the live bot exactly (last WARMUP_BARS bars per call)

Usage:
    python -m bot.backtest --symbols BTC/USD,ETH/USD --start 2026-05-25 --end 2026-08-23
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import math
import os
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from .ai_gate import AIGate
from .alpaca_clients import AlpacaGateway
from .config import load_config
from .confirmation import ConfirmationTracker
from .monitor import time_stop, trail_level
from .risk import RiskEngine
from .strategies import STRATEGIES, Signal, _enrich

log = logging.getLogger("backtest")

DISCLOSURE = (
    "This backtest is a hypothetical historical simulation and does not represent actual "
    "trading performance. Backtested results do not guarantee future results. Results depend "
    "on market-data quality, data feed selection, corporate-action handling, fees, slippage, "
    "liquidity, taxes, execution assumptions, and implementation details. This material is for "
    "research and educational purposes only and is not investment advice, a recommendation, an "
    "offer, or a solicitation to buy or sell securities, options, cryptocurrencies, or any other "
    "financial product. All investments involve risk and may lose value. Review Alpaca's "
    "disclosures and agreements at https://alpaca.markets/disclosures . "
    "Paper trading is a simulated environment. It does not involve real money or actual "
    "securities transactions. Paper results may differ from live trading because of fill "
    "assumptions, market impact, liquidity, latency, data differences, order handling, fees, "
    "and other market conditions."
)


@dataclass
class SimPosition:
    token: str
    strategy: str
    side: str                # "LONG" | "SHORT"
    qty: float
    entry_price: float
    stop: float
    take_profit: float
    risk_usd: float
    entry_time: str
    reason: str
    highest_price: float = 0.0
    entry_atr: float = 0.0


@dataclass
class SimTrade:
    token: str
    strategy: str
    side: str
    qty: float
    entry_price: float
    exit_price: float
    entry_time: str
    exit_time: str
    exit_reason: str
    pnl_usd: float
    pnl_r: float
    fees_usd: float


class Backtester:
    def __init__(self, cfg, data: dict, initial_equity: float, use_ai_gate: bool = True):
        self.cfg = cfg
        self.data = data                      # symbol -> DataFrame of bars
        self.symbols = list(data)
        self.equity0 = initial_equity
        self.cash = initial_equity
        self.positions: dict[str, SimPosition] = {}
        self.trades: list[SimTrade] = []
        self.equity_curve: list[tuple] = []   # (ts, equity)
        self.cooldowns: dict[str, datetime] = {}
        self.tracker = ConfirmationTracker(cfg.confirm_bars)
        self.risk = RiskEngine(cfg)
        self.gate = AIGate(cfg) if use_ai_gate else None
        self.tripped = False
        self.day = None
        self.day_start_equity = initial_equity
        self.last_close: dict[str, float] = {}
        self.blocked = {"risk": 0, "gate": 0}

    # ------------------------------------------------------------------ helpers
    def _slip(self, price: float, buy: bool) -> float:
        s = self.cfg.slippage_bps / 1e4
        return price * (1 + s) if buy else price * (1 - s)

    def _fee(self, notional: float) -> float:
        bps = self.cfg.fee_bps_crypto if self.cfg.asset_class == "crypto" else self.cfg.fee_bps_stock
        return notional * bps / 1e4

    def _equity(self) -> float:
        eq = self.cash
        for sym, p in self.positions.items():
            px = self.last_close.get(sym, p.entry_price)
            eq += p.qty * px if p.side == "LONG" else p.qty * (2 * p.entry_price - px)
        return eq

    def _open(self, token: str, cand, sizing, ts: datetime, next_open: float):
        buy = cand.signal == Signal.LONG
        fill = self._slip(next_open, buy)
        qty = sizing.notional_usd / next_open if self.cfg.asset_class == "crypto" else sizing.qty
        notional = qty * fill
        fee = self._fee(notional)
        if buy:
            self.cash -= notional + fee
        else:   # short sale proceeds, simplified (no borrow cost modeled)
            self.cash += notional - fee
        self.positions[token] = SimPosition(
            token=token, strategy=cand.strategy, side="LONG" if buy else "SHORT",
            qty=qty, entry_price=fill, stop=cand.stop_price, take_profit=cand.take_profit_price,
            risk_usd=sizing.risk_usd, entry_time=ts.isoformat(), reason=cand.reason,
            highest_price=fill,
            entry_atr=float(cand.snapshot.get("atr", 0.0)) if cand.snapshot else 0.0)

    def _close(self, token: str, price: float, ts: datetime, reason: str, market: bool):
        p = self.positions.pop(token)
        buy = p.side != "LONG"   # closing a long sells; closing a short buys
        fill = self._slip(price, buy) if market else price
        notional = p.qty * fill
        fee = self._fee(notional)
        if not buy:
            self.cash += notional - fee
        else:
            self.cash -= notional + fee
        pnl = p.qty * (fill - p.entry_price) if p.side == "LONG" else p.qty * (p.entry_price - fill)
        fees = self._fee(p.qty * p.entry_price) + fee
        pnl -= fees
        self.trades.append(SimTrade(
            token=token, strategy=p.strategy, side=p.side, qty=p.qty,
            entry_price=p.entry_price, exit_price=fill, entry_time=p.entry_time,
            exit_time=ts.isoformat(), exit_reason=reason, pnl_usd=round(pnl, 2),
            pnl_r=round(pnl / p.risk_usd, 3) if p.risk_usd else 0.0, fees_usd=round(fees, 2)))

    # --------------------------------------------------------------------- run
    def run(self):
        cfg = self.cfg
        timelines = self.data
        all_ts = sorted({ts for df in timelines.values() for ts in df.index})
        bars_per_year = 365.25 * 24 * 60 / cfg.bar_timeframe_minutes

        for ts in all_ts:
            day = ts.date()
            if day != self.day:
                self.day, self.day_start_equity, self.tripped = day, self._equity(), False
            eq_now = self._equity()
            if (not self.tripped and self.day_start_equity > 0
                    and (self.day_start_equity - eq_now) / self.day_start_equity * 100
                    >= cfg.daily_loss_circuit_pct):
                self.tripped = True

            for sym, df in timelines.items():
                if ts not in df.index:
                    continue
                i = df.index.get_loc(ts)
                bar = df.iloc[i]
                self.last_close[sym] = float(bar["close"])

                # 1) manage open position intrabar (stop first - pessimistic)
                pos = self.positions.get(sym)
                if pos is not None:
                    lo, hi = float(bar["low"]), float(bar["high"])
                    pos.highest_price = max(pos.highest_price, hi)
                    # time stop: give up trades aging past the limit (same as live)
                    opened = datetime.fromisoformat(pos.entry_time)
                    if time_stop(opened, ts, cfg.time_stop_hours):
                        self._close(sym, float(bar["close"]), ts, "time_stop", market=True)
                        pos = None
                    if pos is not None and pos.side == "LONG":
                        pos.stop = trail_level(pos.entry_price, pos.stop,
                                               pos.highest_price, pos.entry_atr or None)
                        if lo <= pos.stop:
                            self._close(sym, pos.stop, ts, "stop_loss", market=True)
                        elif hi >= pos.take_profit:
                            self._close(sym, pos.take_profit, ts, "take_profit", market=False)
                    elif pos is not None:
                        if hi >= pos.stop:
                            self._close(sym, pos.stop, ts, "stop_loss", market=True)
                        elif lo <= pos.take_profit:
                            self._close(sym, pos.take_profit, ts, "take_profit", market=False)

                # 2) strategy evaluation on the completed bar (same window as live)
                window = _enrich(df.iloc[max(0, i + 1 - cfg.warmup_bars): i + 1], cfg)
                for name, strat in STRATEGIES.items():
                    key = f"{sym}|{name}"
                    cand = strat(window, cfg)
                    if (cand.signal == Signal.FLAT and sym in self.positions
                            and self.positions[sym].strategy == name):
                        nxt = df.iloc[i + 1] if i + 1 < len(df) else None
                        px = float(nxt["open"]) if nxt is not None else float(bar["close"])
                        self._close(sym, px, ts, f"flat:{cand.reason[:60]}", market=True)
                        self.tracker.reset(key)
                        continue
                    if not self.tracker.update(key, cand.signal):
                        continue
                    self.tracker.reset(key)
                    if i + 1 >= len(df):
                        continue   # no next bar to fill on

                    eq = self._equity()
                    decision = self.risk.review(
                        sym, cand, equity=eq, cash=self.cash,
                        open_trades={s: {"risk_usd": p.risk_usd} for s, p in self.positions.items()},
                        position_symbols=set(self.positions),
                        in_cooldown=self.cooldowns.get(key, ts) > ts,
                        circuit_breaker_tripped=self.tripped,
                        day_start_equity=self.day_start_equity)
                    self.cooldowns[key] = ts + timedelta(minutes=cfg.signal_cooldown_minutes)
                    if not decision.allowed:
                        self.blocked["risk"] += 1
                        continue
                    if self.gate is not None:
                        last_bar = window.iloc[-1]
                        g = self.gate.validate_trade(sym, cand, {
                            "last_bar": {"open": float(last_bar["open"]), "high": float(last_bar["high"]),
                                         "low": float(last_bar["low"]), "close": float(last_bar["close"])},
                            "recent_closes": [float(c) for c in window["close"].tail(10)]},
                            {"equity": eq,
                             "daily_dd_pct": (self.day_start_equity - eq) / self.day_start_equity * 100,
                             "circuit_pct": cfg.daily_loss_circuit_pct,
                             "open_risk_usd": sum(p.risk_usd for p in self.positions.values()),
                             "proposed_risk_usd": decision.sizing.risk_usd})
                        if not g.approved:
                            self.blocked["gate"] += 1
                            continue
                    self._open(sym, cand, decision.sizing, ts, float(df.iloc[i + 1]["open"]))

            self.equity_curve.append((ts, self._equity()))

        last_ts = all_ts[-1]
        for sym in list(self.positions):
            self._close(sym, self.last_close[sym], last_ts, "end_of_data", market=True)
        return self._metrics(bars_per_year)

    # ----------------------------------------------------------------- metrics
    def _metrics(self, bars_per_year: float) -> dict:
        eq = [e for _, e in self.equity_curve]
        peak, max_dd = eq[0], 0.0
        for e in eq:
            peak = max(peak, e)
            max_dd = max(max_dd, (peak - e) / peak * 100)
        rets = [(eq[i] / eq[i - 1] - 1) for i in range(1, len(eq)) if eq[i - 1] > 0]
        mean_r = sum(rets) / len(rets) if rets else 0.0
        var = sum((r - mean_r) ** 2 for r in rets) / len(rets) if rets else 0.0
        sharpe = (mean_r / math.sqrt(var) * math.sqrt(bars_per_year)) if var > 0 else 0.0
        wins = [t for t in self.trades if t.pnl_usd > 0]
        losses = [t for t in self.trades if t.pnl_usd <= 0]
        gross_w = sum(t.pnl_usd for t in wins)
        gross_l = -sum(t.pnl_usd for t in losses)
        return {
            "initial_equity": self.equity0,
            "final_equity": round(eq[-1], 2),
            "total_return_pct": round((eq[-1] / self.equity0 - 1) * 100, 2),
            "max_drawdown_pct": round(max_dd, 2),
            "sharpe_annualized": round(sharpe, 2),
            "n_trades": len(self.trades),
            "win_rate_pct": round(100 * len(wins) / len(self.trades), 1) if self.trades else 0.0,
            "profit_factor": round(gross_w / gross_l, 2) if gross_l > 0 else None,
            "avg_pnl_r": round(sum(t.pnl_r for t in self.trades) / len(self.trades), 3) if self.trades else 0.0,
            "total_fees_usd": round(sum(t.fees_usd for t in self.trades), 2),
            "blocked_by_risk": self.blocked["risk"],
            "blocked_by_gate": self.blocked["gate"],
            "per_strategy": {n: {
                "trades": sum(1 for t in self.trades if t.strategy == n),
                "pnl_usd": round(sum(t.pnl_usd for t in self.trades if t.strategy == n), 2),
            } for n in STRATEGIES},
            "per_symbol": {s: {
                "trades": sum(1 for t in self.trades if t.token == s),
                "pnl_usd": round(sum(t.pnl_usd for t in self.trades if t.token == s), 2),
            } for s in self.symbols},
        }


# ------------------------------------------------------------------- artifacts
def write_artifacts(outdir: str, cfg, bt: Backtester, metrics: dict,
                    symbols: list[str], start: datetime, end: datetime) -> None:
    os.makedirs(outdir, exist_ok=True)

    json.dump({
        "asset_class": cfg.asset_class, "bar_timeframe_minutes": cfg.bar_timeframe_minutes,
        "warmup_bars": cfg.warmup_bars, "confirm_bars": cfg.confirm_bars,
        "risk_per_trade_pct": cfg.risk_per_trade_pct, "max_total_risk_pct": cfg.max_total_risk_pct,
        "max_notional_pct": cfg.max_notional_pct, "daily_loss_circuit_pct": cfg.daily_loss_circuit_pct,
        "signal_cooldown_minutes": cfg.signal_cooldown_minutes,
        "trend": {"fast": cfg.trend_fast, "slow": cfg.trend_slow, "adx_min": cfg.adx_trend_min,
                  "stop_atr": cfg.trend_stop_atr_mult, "tp_r": cfg.trend_tp_r,
                  "vol_mult": cfg.trend_vol_mult, "vol_sma": cfg.vol_sma_period},
        "meanrev": {"rsi_period": cfg.rsi_period, "oversold": cfg.rsi_oversold,
                    "adx_max": cfg.mr_adx_max, "slope_max": cfg.mr_slope_max,
                    "stop_atr": cfg.mr_stop_atr_mult, "tp_r": cfg.mr_tp_r,
                    "bb_period": cfg.bb_period, "bb_std": cfg.bb_std},
        "fill_model": {"slippage_bps": cfg.slippage_bps,
                       "fee_bps": cfg.fee_bps_crypto if cfg.asset_class == "crypto" else cfg.fee_bps_stock,
                       "entry": "next bar open", "stop": "stop price minus slippage",
                       "take_profit": "limit at TP", "both_in_bar": "stop fills first (pessimistic)"},
        "ai_gate": "heuristic" if bt.gate else "disabled",
    }, open(os.path.join(outdir, "config.json"), "w"), indent=2)

    json.dump({
        "source": "Alpaca market data API", "asset_class": cfg.asset_class,
        "timeframe_minutes": cfg.bar_timeframe_minutes,
        "symbols": {s: {"bars": len(bt.data[s]),
                        "first": str(bt.data[s].index[0]), "last": str(bt.data[s].index[-1])}
                    for s in symbols if s in bt.data},
        "requested_range": {"start": start.isoformat(), "end": end.isoformat()},
    }, open(os.path.join(outdir, "data_fingerprint.json"), "w"), indent=2)

    json.dump(metrics, open(os.path.join(outdir, "summary.json"), "w"), indent=2)

    with open(os.path.join(outdir, "trades.csv"), "w", newline="") as f:
        fields = ["token", "strategy", "side", "qty", "entry_price", "exit_price",
                  "entry_time", "exit_time", "exit_reason", "pnl_usd", "pnl_r", "fees_usd"]
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for t in bt.trades:
            w.writerow(asdict(t))

    with open(os.path.join(outdir, "equity_curve.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["timestamp", "equity"])
        for ts, e in bt.equity_curve:
            w.writerow([ts.isoformat(), round(e, 2)])

    report = f"""# Backtest report - {', '.join(symbols)}

**Important disclosure**: {DISCLOSURE}

## Headline metrics

| metric | value |
|---|---|
| total return | {metrics['total_return_pct']}% |
| final equity | ${metrics['final_equity']:,.2f} (from ${metrics['initial_equity']:,.2f}) |
| max drawdown | {metrics['max_drawdown_pct']}% |
| Sharpe (annualized) | {metrics['sharpe_annualized']} |
| trades | {metrics['n_trades']} (win rate {metrics['win_rate_pct']}%) |
| profit factor | {metrics['profit_factor']} |
| avg P&L per trade | {metrics['avg_pnl_r']}R |
| fees paid | ${metrics['total_fees_usd']:,.2f} |
| blocked by risk engine | {metrics['blocked_by_risk']} |
| blocked by AI gate | {metrics['blocked_by_gate']} |

## Per strategy

```json
{json.dumps(metrics['per_strategy'], indent=2)}
```

## Per symbol

```json
{json.dumps(metrics['per_symbol'], indent=2)}
```

Artifacts: config.json, data_fingerprint.json, summary.json, trades.csv, equity_curve.csv, notes.md.
"""
    open(os.path.join(outdir, "report.md"), "w").write(report)

    notes = f"""# Backtest notes

Request: backtest the bot's dual strategies on {', '.join(symbols)} from {start.date()} to {end.date()}.

## Strategy interpretation (deterministic rules)

- trend: LONG on EMA{cfg.trend_fast}/EMA{cfg.trend_slow} bullish cross with ADX > {cfg.adx_trend_min}
  and rising, and volume >= {cfg.trend_vol_mult}x its {cfg.vol_sma_period}-bar SMA. Stop = entry -
  {cfg.trend_stop_atr_mult}*ATR, TP = {cfg.trend_tp_r}R. FLAT on bearish cross.
- meanrev: LONG when RSI({cfg.rsi_period}) < {cfg.rsi_oversold} AND close < lower Bollinger
  band ({cfg.bb_period}, {cfg.bb_std} sigma) AND range-bound (ADX < {cfg.mr_adx_max}, flat slow MA).
  Stop = entry - {cfg.mr_stop_atr_mult}*ATR, TP = max(mid band, {cfg.mr_tp_r}R). FLAT at the mid band.
- every entry must confirm on {cfg.confirm_bars} consecutive bars.
- risk: {cfg.risk_per_trade_pct}% of equity per trade from stop distance, total open risk
  <= {cfg.max_total_risk_pct}%, notional <= min({cfg.max_notional_pct}% equity, cash),
  daily circuit breaker at {cfg.daily_loss_circuit_pct}%.

## Assumptions

- data: Alpaca market data API, {cfg.bar_timeframe_minutes}-minute bars, {cfg.asset_class}
- fill model: see config.json (next-open entries, {cfg.slippage_bps} bps slippage,
  {cfg.fee_bps_crypto if cfg.asset_class == 'crypto' else cfg.fee_bps_stock} bps per-side fee,
  pessimistic stop-first intrabar rule)
- indicator windows: last {cfg.warmup_bars} bars per evaluation, matching the live bot
- AI gate: {'heuristic (deterministic, same code as live fallback)' if bt.gate else 'disabled'}
- no universe review in backtest (universe fixed to the requested symbols)
- no margin, no borrow costs, no funding rates, no taxes

## Caveats

{DISCLOSURE}
"""
    open(os.path.join(outdir, "notes.md"), "w").write(notes)


def main() -> None:
    ap = argparse.ArgumentParser(description="Backtest the bot strategies on Alpaca market data")
    ap.add_argument("--symbols", default=None, help="comma-separated; default: UNIVERSE_START from .env")
    ap.add_argument("--start", default=None, help="YYYY-MM-DD (default: 90 days ago)")
    ap.add_argument("--end", default=None, help="YYYY-MM-DD (default: now)")
    ap.add_argument("--equity", type=float, default=100_000.0)
    ap.add_argument("--out", default="backtests")
    ap.add_argument("--no-ai-gate", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    cfg = load_config(".env")
    symbols = [s.strip() for s in args.symbols.split(",")] if args.symbols else list(cfg.universe_start)
    end = (datetime.fromisoformat(args.end).replace(tzinfo=timezone.utc) if args.end
           else datetime.now(timezone.utc))
    start = (datetime.fromisoformat(args.start).replace(tzinfo=timezone.utc) if args.start
             else end - timedelta(days=90))

    gw = AlpacaGateway(cfg)
    log.info("fetching %s bars for %s from %s to %s", cfg.asset_class, symbols, start.date(), end.date())
    data = gw.historical_bars(symbols, start, end)
    for s in symbols:
        if s not in data:
            log.warning("no data for %s", s)
    data = {s: df for s, df in data.items() if len(df) > cfg.warmup_bars}

    bt = Backtester(cfg, data, args.equity, use_ai_gate=not args.no_ai_gate)
    metrics = bt.run()

    run_id = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S") + "_" + "-".join(
        s.replace("/", "") for s in symbols)
    outdir = os.path.join(args.out, run_id)
    write_artifacts(outdir, cfg, bt, metrics, symbols, start, end)
    print(json.dumps(metrics, indent=2))
    print(f"artifacts: {outdir}/")


if __name__ == "__main__":
    main()
