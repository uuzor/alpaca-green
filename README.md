# AI-Gated Dual-Strategy Trading Bot

Paper-trading bot for Alpaca. Deterministic code decides **when** to look at the
market; an AI gate only reviews specific decisions (trade validation and
universe review) and is never in the hot loop. If the AI gate errors, the trade
is rejected - never executed blindly.

## Architecture

Three independent clocks (bot/main.py):

- Signal clock (SIGNAL_POLL_SECONDS, 60s): runs both strategies on completed
  bars; confirmed entries flow risk engine -> AI gate -> execution.
- Position clock (POSITION_CHECK_SECONDS, 600s; 60s while bot-managed crypto
  stops are open): reconciles state; manages stop-loss/take-profit for crypto.
- Universe clock: after UNIVERSE_IDLE_MINUTES with no executed trade, runs the
  AI-gated universe review (rate-limited).

## Strategies (regime-split, both always evaluated)

- Trend following: EMA fast/slow cross opens a TREND_ENTRY_WINDOW_BARS entry
  window (state-based, so consecutive-bar confirmation can engage). Filters:
  ADX above threshold (rising at the cross bar) and cross-bar volume >=
  TREND_VOL_MULT x its average. Stop = entry - 1.5*ATR, TP = 2R. FLAT on
  bearish cross.
- Mean reversion: RSI(14) < oversold AND close below the lower Bollinger band
  (20, 2 sigma), only in a range-bound regime judged on *lagged* ADX (the dip
  itself must not flip the regime). Stop = entry - 1*ATR, TP = max(mid band,
  1.5R). FLAT when price reverts to the mid band.

Every entry requires the signal to persist for CONFIRM_BARS (2) consecutive
bars, filtering single-bar noise.

## Risk engine

- Position size derived from stop distance: risk exactly RISK_PER_TRADE_PCT
  (1%) of equity per trade.
- Total open risk capped at MAX_TOTAL_RISK_PCT (3%) across all tokens.
- Notional capped at min(MAX_NOTIONAL_PCT of equity, cash) - never levers.
- Daily loss circuit breaker at DAILY_LOSS_CIRCUIT_PCT (3%): no new entries
  until the next UTC day; existing positions keep their stops.
- Cooldowns per (token, strategy), minimum-notional check, one position per token.

## Execution paths (platform constraints, verified live)

- Stocks: bracket orders (entry + resting stop-loss + take-profit on Alpaca),
  whole-share qty. Protection survives bot downtime.
- Crypto: Alpaca rejects bracket orders for crypto and fractional equity
  brackets, so entries are simple GTC notional orders and the position clock
  manages stop/TP.
- Deterministic client_order_id on every order for idempotent retries.

## AI gate (bot/ai_gate.py)

- validate_trade: approves/rejects each confirmed, risk-checked entry with
  indicator snapshot + last bar + risk context.
- universe_review: after idle timeout, reviews the 2-token universe against
  candidates and may keep / replace / add (cap 5; new tokens start cold and
  warm up before trading).
- Providers: heuristic (deterministic, default), openai_compatible, ollama,
  alpaca. Optional CoinMarketCap tool when CMC_API_KEY is set.

## Backtesting (bot/backtest.py)

The basis of the app: the same strategy, confirmation, risk-engine, and
heuristic AI-gate code the live bot runs, replayed bar-by-bar over historical
Alpaca market data with an explicit fill model (next-open entries, configurable
slippage + per-side fee, pessimistic stop-first intrabar rule). Indicator
windows match live exactly.

    python -m bot.backtest --symbols BTC/USD,ETH/USD --start 2026-05-25 --end 2026-08-23

Each run writes a reproducible artifact bundle to backtests/<run_id>/:
config.json (strategy params + fill model, no secrets), data_fingerprint.json,
summary.json, trades.csv, equity_curve.csv, report.md, notes.md. Every report
carries the required hypothetical-performance disclosure.

## Configuration

Everything lives in .env (defaults documented there). Keys:
APCA_API_KEY_ID, APCA_API_SECRET_KEY, APCA_API_BASE_URL, APCA_API_DATA_URL.
Strategy knobs: TREND_FAST_MA, TREND_SLOW_MA, ADX_TREND_MIN, TREND_VOL_MULT,
TREND_ENTRY_WINDOW_BARS, RSI_OVERSOLD, BB_PERIOD, BB_STD, MR_REGIME_LAG_BARS,
CONFIRM_BARS, risk limits, and BT_SLIPPAGE_BPS / BT_FEE_BPS for the fill model.

## Running

    pip install -r requirements.txt
    python run.py

State persists in state/state.json (survives restarts); logs in logs/bot.log.

## Testing

    python -m pytest tests/ -q             # 37 tests, synthetic bars, no mocks
    python scripts/integration_smoke.py    # live paper end-to-end run

## Disclosure

Backtests are hypothetical historical simulations and do not represent actual
trading performance; results do not guarantee future results. Paper trading is
a simulated environment and involves no real money. See
https://alpaca.markets/disclosures.
