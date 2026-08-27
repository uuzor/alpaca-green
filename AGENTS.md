# Repository Knowledge

## What this is
AI-gated paper-trading bot for Alpaca, now options-only (SPY/QQQ by default,
ASSET_CLASS=option). Single deterministic momentum strategy; AI (heuristic or
OpenAI-compatible LLM) only reviews decisions, never in the hot loop, fails
closed. TREND_ENTRY_WINDOW_BARS-state crossover so confirmation can confirm.

## Commands
- Run bot: `python run.py`
- Tests: `python -m pytest tests/ -q` (34 tests, synthetic bars, NO mocks)
- Backtest: `python -m bot.backtest --symbols SPY,QQQ --start YYYY-MM-DD --end YYYY-MM-DD`
- Live integration smoke (places real paper orders): `python scripts/integration_smoke.py`

## Hard-won findings (do not regress)
- **Strategy = momentum only**: EMA(20/100) cross on 1H bars, LONG (calls) on
  bullish cross within a 3-bar window, FLAT below the slow EMA; bearish cross
  buys puts only when ENABLE_SHORTS=true. Stop = 1.5*ATR, TP = 2R.
- **Exit structure dominates**: TP_R=4 (≈6 ATR) never hits before TIME_STOP_HOURS,
  so winners were cut to noise while losers took the full stop (-5.0%/6mo on
  SPY+QQQ). TIME_STOP_HOURS=12 with TP 2R turned it positive. Keep exits aligned
  with what the timeframe can actually reach.
- **Backtest Feb-Aug 2026, 1H SPY+QQQ: +1.3%, PF 1.40, maxDD 2.9%** — but not
  robust per symbol (QQQ +3631, SPY -2323). Treat as breakeven-ish, not as
  "very profitable"; other simple EMA pairs (10/50, 20/200, 50/200, daily)
  tested and were worse or untradeable.
- Alpaca options facts: DAY time-in-force only; market/limit orders; levels 1+2
  (paper accounts get level 3) = buy calls/puts + covered; no fractional,
  no extended hours; pricing increments $0.05 (<$3) / $0.10 (>=$3).
- Options path: signals and backtest always use UNDERLYING bars (StockHistoricalDataClient);
  `AlpacaGateway.pick_contract()` picks near-the-money 21-45 DTE contracts;
  monitor watches the underlying for stop/TP and closes the option.
- **Event signals (MA crosses) can't pass consecutive-bar confirmation** —
  a cross opens an entry window (state-based) so CONFIRM_BARS can confirm it.
- alpaca-py: never construct TimeFrame(60, Minute) style — `_timeframe()` in
  bot/alpaca_clients.py maps minutes to Hour/Day units.
- Risk sizing implies leverage on tight stops; notional capped at
  min(MAX_NOTIONAL_PCT equity, cash) in bot/risk.py.

## Conventions
- No mocks in tests; synthetic OHLCV via tests/conftest.py make_df.
  Empirically probe indicator values before hardcoding test expectations.
- All config via .env (never committed; .gitignore covers it).
- Backtest artifacts go to backtests/<run_id>/ (gitignored): config.json,
  data_fingerprint.json, summary.json, trades.csv, equity_curve.csv,
  report.md, notes.md — reports must carry the Alpaca hypothetical-performance
  disclosure (see .agents/skills/backtest/SKILL.md).
