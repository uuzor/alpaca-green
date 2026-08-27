"""Env-driven configuration. A single ENV switch selects sandbox/paper vs live URLs;
nothing environment-specific is hardcoded elsewhere."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _get(key: str, default: str) -> str:
    v = os.environ.get(key, "").strip()
    return v if v else default


@dataclass(frozen=True)
class Config:
    env: str
    api_key: str
    api_secret: str
    base_url: str
    data_url: str

    asset_class: str            # "crypto" | "stock"
    bar_timeframe_minutes: int
    warmup_bars: int

    # clocks (seconds/minutes per spec §7)
    signal_poll_seconds: int
    position_check_seconds: int
    crypto_stop_check_seconds: int   # bot-managed stops need a faster cadence
    universe_idle_minutes: int
    universe_review_cooldown_minutes: int
    swap_cooldown_minutes: int

    universe_start: tuple[str, ...]
    universe_max: int
    candidates: tuple[str, ...]

    # signal confirmation
    confirm_bars: int

    # risk engine
    risk_per_trade_pct: float
    daily_loss_circuit_pct: float
    max_total_risk_pct: float
    max_notional_pct: float
    max_cost_pct_of_risk: float  # cap: round-trip cost <= this % of the risk budget
    signal_cooldown_minutes: int
    min_notional_usd: float
    enable_shorts: bool

    # momentum strategy (EMA cross + ATR stop)
    trend_fast: int
    trend_slow: int
    adx_period: int             # used as the ATR period
    trend_stop_atr_mult: float
    trend_tp_r: float
    trend_entry_window: int     # bars after a cross during which entry stays valid
    time_stop_hours: float      # exit if not at TP before this, as R decays

    # execution cost model (bps of notional, per side)
    slippage_bps: float
    fee_bps_crypto: float       # Alpaca crypto commission ~25bps
    fee_bps_stock: float        # commission-free equities

    # AI gate
    ai_provider: str            # "heuristic" | "openai"
    ai_base_url: str
    ai_api_key: str
    ai_model: str
    ai_timeout_seconds: int

    cmc_api_key: str

    state_path: str
    log_path: str

    @property
    def paper(self) -> bool:
        return "paper" in self.base_url or "sandbox" in self.base_url


def load_config(env_path: str = ".env") -> Config:
    from dotenv import load_dotenv
    load_dotenv(env_path)

    env = _get("ENV", "paper")
    default_base = "https://paper-api.alpaca.markets" if env in ("paper", "sandbox") else "https://api.alpaca.markets"

    return Config(
        env=env,
        api_key=_get("APCA_API_KEY_ID", ""),
        api_secret=_get("APCA_API_SECRET_KEY", ""),
        base_url=_get("APCA_API_BASE_URL", default_base),
        data_url=_get("APCA_API_DATA_URL", "https://data.alpaca.markets"),

        asset_class=_get("ASSET_CLASS", "crypto"),
        bar_timeframe_minutes=int(_get("BAR_TIMEFRAME_MINUTES", "60")),
        warmup_bars=int(_get("WARMUP_BARS", "200")),

        signal_poll_seconds=int(_get("SIGNAL_POLL_SECONDS", "60")),
        position_check_seconds=int(_get("POSITION_CHECK_SECONDS", "600")),
        crypto_stop_check_seconds=int(_get("CRYPTO_STOP_CHECK_SECONDS", "60")),
        universe_idle_minutes=int(_get("UNIVERSE_IDLE_MINUTES", "60")),
        universe_review_cooldown_minutes=int(_get("UNIVERSE_REVIEW_COOLDOWN_MINUTES", "60")),
        swap_cooldown_minutes=int(_get("SWAP_COOLDOWN_MINUTES", "120")),

        universe_start=tuple(s.strip() for s in _get(
            "UNIVERSE_START",
            "BTC/USD,ETH/USD" if _get("ASSET_CLASS", "crypto") == "crypto" else "SPY,QQQ,AAPL,MSFT",
        ).split(",") if s.strip()),
        universe_max=int(_get("UNIVERSE_MAX", "5")),
        candidates=tuple(s.strip() for s in _get(
            "UNIVERSE_CANDIDATES",
            "SOL/USD,LTC/USD,LINK/USD,DOGE/USD,AVAX/USD,AAVE/USD,UNI/USD,XRP/USD"
            if _get("ASSET_CLASS", "crypto") == "crypto"
            else "NVDA,AMD,JPM,WMT",
        ).split(",") if s.strip()),

        confirm_bars=int(_get("CONFIRM_BARS", "2")),

        risk_per_trade_pct=float(_get("RISK_PER_TRADE_PCT", "1.0")),
        daily_loss_circuit_pct=float(_get("DAILY_LOSS_CIRCUIT_PCT", "3.0")),
        max_total_risk_pct=float(_get("MAX_TOTAL_RISK_PCT", "3.0")),
        max_notional_pct=float(_get("MAX_NOTIONAL_PCT", "95.0")),
        max_cost_pct_of_risk=float(_get("MAX_COST_PCT_OF_RISK", "10.0")),
        signal_cooldown_minutes=int(_get("SIGNAL_COOLDOWN_MINUTES", "30")),
        min_notional_usd=float(_get("MIN_NOTIONAL_USD", "10")),
        enable_shorts=_get("ENABLE_SHORTS", "false").lower() == "true",

        trend_fast=int(_get("TREND_FAST_MA", "20")),
        trend_slow=int(_get("TREND_SLOW_MA", "100")),
        adx_period=int(_get("ADX_PERIOD", "14")),
        trend_stop_atr_mult=float(_get("TREND_STOP_ATR_MULT", "1.5")),
        trend_tp_r=float(_get("TREND_TP_R", "2.0")),
        trend_entry_window=int(_get("TREND_ENTRY_WINDOW_BARS", "3")),
        time_stop_hours=float(_get("TIME_STOP_HOURS", "12.0")),

        slippage_bps=float(_get("SLIPPAGE_BPS", "5.0")),
        fee_bps_crypto=float(_get("FEE_BPS_CRYPTO", "25.0")),
        fee_bps_stock=float(_get("FEE_BPS_STOCK", "0.0")),

        ai_provider=_get("AI_GATE_PROVIDER", "heuristic"),
        ai_base_url=_get("AI_GATE_BASE_URL", "https://api.openai.com/v1"),
        ai_api_key=_get("AI_GATE_API_KEY", ""),
        ai_model=_get("AI_GATE_MODEL", "gpt-4o-mini"),
        ai_timeout_seconds=int(_get("AI_GATE_TIMEOUT_SECONDS", "20")),

        cmc_api_key=_get("CMC_API_KEY", ""),

        state_path=_get("STATE_PATH", "state/state.json"),
        log_path=_get("LOG_PATH", "logs/bot.log"),
    )
