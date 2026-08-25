# Repository Knowledge

## What this is
AI-gated dual-strategy paper-trading bot for Alpaca (crypto universe BTC/USD,
ETH/USD by default). Deterministic signal/risk code; AI (heuristic or
OpenAI-compatible LLM) only reviews decisions, never in the hot loop, fails closed.

## Commands
- Run bot: `.venv/bin/python run.py`
- Tests: `.venv/bin/python -m pytest tests/ -q` (37 tests, synthetic bars, NO mocks)
- Backtest: `.venv/bin/python -m bot.backtest --symbols BTC/USD,ETH/USD --start YYYY-MM-DD --end YYYY-MM-DD`
- Live integration smoke (places real paper orders): `.venv/bin/python scripts/integration_smoke.py`

## Hard-won findings (do not regress)
- **Alpaca crypto: no bracket/OTOCO orders** and no fractional equity brackets.
  Crypto entries are GTC notional market orders; the position clock manages
  stop/TP. Equities use bracket orders with whole-share qty.
- **Timeframe is 1H (BAR_TIMEFRAME_MINUTES=60)**: on 5-min bars the
  notional-to-risk ratio was ~400x and fees/noise destroyed everything
  (-21.7%/90d, median 2 bars in trade). On 1H: +9.7%/6mo, DD 2.6%, Sharpe 2.66,
  PF 2.47 on BTC+ETH. Do not lower the timeframe without re-backtesting.
- **Event signals (MA crosses) can't pass consecutive-bar confirmation** —
  trend strategy is state-based: a cross opens TREND_ENTRY_WINDOW_BARS (3)
  bars during which LONG persists.
- **Meanrev regime filter must use lagged ADX** (MR_REGIME_LAG_BARS=3): a sharp
  dip itself pushes ADX over the threshold and would veto its own entry.
- alpaca-py: `TimeFrame(60, Minute)` is invalid — use `bot/alpaca_clients._timeframe()`.
- Risk sizing implies leverage on tight stops; notional capped at
  min(MAX_NOTIONAL_PCT equity, cash) in bot/risk.py.
- Backtest fill model: next-open entries, BT_SLIPPAGE_BPS=5, BT_FEE_BPS=10,
  stop-first-when-both intrabar (pessimistic). Indicator windows = last
  WARMUP_BARS (200), matching live exactly.
- 90-day 4-symbol test showed SOL/LTC negative while BTC/ETH profitable —
  universe stays majors-focused by design (AI universe review can add after warmup).

## Conventions
- No mocks in tests; synthetic OHLCV via tests/conftest.py make_df (accepts
  volume arrays). Empirically probe indicator values before hardcoding test
  expectations.
- All config via .env (never committed; .gitignore covers it).
- Backtest artifacts go to backtests/<run_id>/ (gitignored): config.json,
  data_fingerprint.json, summary.json, trades.csv, equity_curve.csv,
  report.md, notes.md — reports must carry the Alpaca hypothetical-performance
  disclosure (see .agents/skills/backtest/SKILL.md).
- **Channel strategy stop placement dominates results**: with the stop beyond
  the envelope (`CHANNEL_STOP_MODE=channel`), entries at pos<=0.25 imply
  ~0.1-0.3R per midpoint exit — negative expectancy after costs on 15-min
  bars. `CHANNEL_STOP_MODE=atr` (entry - mult*ATR) on 30-min bars cut channel
  losses ~20x in the 90-day SPY/QQQ/AAPL/MSFT backtest (-3174 -> -161).
- Options path: `asset_class=option` buys near-the-money 21-45 DTE calls/puts
  via `AlpacaGateway.pick_contract()`; monitor watches the *underlying* for
  the channel stop/TP and closes the option (long options are bounded-loss,
  no bracket). alpaca-py OptionContract has `size`, not `multiplier`.
