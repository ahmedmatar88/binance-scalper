"""Configuration management using pydantic-settings."""

from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Optional

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class TradingMode(str, Enum):
    """Trading mode enumeration."""

    BACKTEST = "backtest"
    PAPER = "paper"
    TESTNET = "testnet"
    LIVE = "live"


class BinanceConfig(BaseSettings):
    """Binance API configuration."""

    model_config = SettingsConfigDict(env_prefix="BINANCE_", case_sensitive=False)

    # API credentials
    api_key: str = Field(default="", description="Binance API key")
    api_secret: str = Field(default="", description="Binance API secret")

    # Base URLs
    rest_base_url: str = Field(
        default="https://api.binance.com",
        description="REST API base URL",
    )
    ws_base_url: str = Field(
        default="wss://stream.binance.com:9443/ws",
        description="WebSocket base URL",
    )

    # Testnet URLs (override when mode=testnet)
    testnet_rest_url: str = "https://testnet.binance.vision"
    testnet_ws_url: str = "wss://testnet.binance.vision/ws"

    # Rate limiting
    request_weight_limit: int = Field(default=6000, description="Request weight per minute")
    order_rate_limit: int = Field(default=100, description="Orders per 10 seconds")
    daily_order_limit: int = Field(default=200000, description="Orders per day")

    # Reconnection
    ws_reconnect_delay: float = Field(default=5.0, description="WebSocket reconnect delay (seconds)")
    max_reconnect_attempts: int = Field(default=10, description="Max reconnection attempts")

    # API timeout
    request_timeout: float = Field(default=10.0, description="HTTP request timeout (seconds)")

    def get_rest_url(self, mode: TradingMode) -> str:
        """Get REST URL based on trading mode."""
        if mode == TradingMode.TESTNET:
            return self.testnet_rest_url
        return self.rest_base_url

    def get_ws_url(self, mode: TradingMode) -> str:
        """Get WebSocket URL based on trading mode."""
        if mode == TradingMode.TESTNET:
            return self.testnet_ws_url
        return self.ws_base_url


class RiskConfig(BaseSettings):
    """Risk management configuration."""

    model_config = SettingsConfigDict(env_prefix="RISK_", case_sensitive=False)

    # Position sizing
    max_notional_per_trade: Decimal = Field(
        default=Decimal("200"), description="Max notional value per trade (USD)"
    )
    max_open_positions: int = Field(default=2, description="Max concurrent open positions")
    max_position_value_total: Decimal = Field(
        default=Decimal("400"), description="Max total position value (USD)"
    )

    # Daily limits
    max_daily_trades: int = Field(default=60, description="Max trades per day (kill switch)")
    max_daily_loss: Decimal = Field(
        default=Decimal("20"), description="Max daily loss (USD) before kill switch"
    )
    max_consecutive_losses: int = Field(
        default=5, description="Max consecutive losses before kill switch"
    )

    # Stop loss & take profit
    default_stop_loss_bps: float = Field(
        default=50.0, description="Default stop loss in basis points"
    )
    default_take_profit_bps: float = Field(
        default=30.0, description="Default take profit in basis points"
    )

    # Spread & slippage filters
    max_spread_bps: float = Field(
        default=10.0, description="Max allowed spread in basis points"
    )
    max_expected_slippage_bps: float = Field(
        default=5.0, description="Max expected slippage in basis points"
    )

    # Edge requirements
    min_expected_edge_bps: float = Field(
        default=20.0,
        description="Minimum expected edge (profit) in basis points after all costs",
    )

    # Circuit breaker thresholds
    circuit_breaker_api_errors: int = Field(
        default=10, description="API errors before circuit breaker trips"
    )
    circuit_breaker_window_seconds: int = Field(
        default=60, description="Time window for circuit breaker (seconds)"
    )
    circuit_breaker_slippage_violations: int = Field(
        default=3, description="Slippage violations before circuit breaker"
    )

    # Cooldown
    trade_cooldown_seconds: float = Field(
        default=5.0, description="Cooldown between trades (seconds)"
    )


class StrategyConfig(BaseSettings):
    """Strategy configuration."""

    model_config = SettingsConfigDict(env_prefix="STRATEGY_", case_sensitive=False)

    # Strategy selection
    name: str = Field(default="micro_momentum", description="Strategy name")

    # Symbols
    symbols: list[str] = Field(
        default=["BTCUSDT", "ETHUSDT"], description="Trading symbols"
    )

    # Micro-momentum parameters
    momentum_period: int = Field(default=20, description="Momentum lookback period (ticks)")
    momentum_threshold: float = Field(
        default=0.0002, description="Momentum threshold for entry (0.02%)"
    )
    volume_spike_threshold: float = Field(
        default=1.5, description="Volume spike threshold (multiplier)"
    )

    # Feature parameters
    ema_fast_period: int = Field(default=10, description="Fast EMA period")
    ema_slow_period: int = Field(default=30, description="Slow EMA period")
    atr_period: int = Field(default=14, description="ATR period for volatility")

    # Signal parameters
    signal_confidence_threshold: float = Field(
        default=0.6, description="Minimum signal confidence (0-1)"
    )


class ExecutionConfig(BaseSettings):
    """Execution configuration."""

    model_config = SettingsConfigDict(env_prefix="EXECUTION_", case_sensitive=False)

    # Order type
    use_market_orders: bool = Field(
        default=True, description="Use MARKET orders (True) or aggressive LIMIT (False)"
    )
    limit_order_aggression_bps: float = Field(
        default=2.0,
        description="How far to cross spread with LIMIT orders (basis points)",
    )

    # Order lifecycle
    order_timeout_seconds: float = Field(
        default=30.0, description="Order timeout before cancel (seconds)"
    )
    enable_oco: bool = Field(
        default=False, description="Enable OCO orders (not widely supported on spot)"
    )

    # Fill simulation (paper mode)
    paper_fill_delay_ms: float = Field(
        default=50.0, description="Simulated fill delay in paper mode (ms)"
    )
    paper_slippage_bps: float = Field(
        default=2.0, description="Simulated slippage in paper mode (bps)"
    )


class BacktestConfig(BaseSettings):
    """Backtest configuration."""

    model_config = SettingsConfigDict(env_prefix="BACKTEST_", case_sensitive=False)

    # Data paths
    data_dir: Path = Field(default=Path("data"), description="Historical data directory")

    # Backtest period
    start_date: Optional[str] = Field(default=None, description="Start date (YYYY-MM-DD)")
    end_date: Optional[str] = Field(default=None, description="End date (YYYY-MM-DD)")

    # Initial capital
    initial_capital: Decimal = Field(default=Decimal("1000"), description="Initial capital (USD)")

    # Slippage model
    base_slippage_bps: float = Field(default=2.0, description="Base slippage (bps)")
    slippage_impact_coefficient: float = Field(
        default=0.1, description="Slippage impact from order size"
    )

    # Execution simulation
    fill_latency_ms: float = Field(default=100.0, description="Simulated fill latency (ms)")

    # Walk-forward
    walk_forward_train_days: int = Field(default=30, description="Walk-forward train period (days)")
    walk_forward_test_days: int = Field(default=7, description="Walk-forward test period (days)")


class Config(BaseSettings):
    """Main application configuration."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "binance-scalper"
    run_id: str = Field(default_factory=lambda: __import__("uuid").uuid4().hex[:8])

    # Trading mode
    mode: TradingMode = Field(default=TradingMode.PAPER, description="Trading mode")

    # Live trading safety gates
    live_trading_enabled: bool = Field(
        default=False, description="CRITICAL: Enable live trading (default False)"
    )
    live_acknowledge_risk: bool = Field(
        default=False, description="CRITICAL: Acknowledge trading risk (default False)"
    )
    live_micro_size_mode: bool = Field(
        default=True, description="Start with micro sizes in live mode"
    )
    live_micro_notional: Decimal = Field(
        default=Decimal("25"), description="Micro size notional (USD)"
    )
    live_micro_trades_required: int = Field(
        default=10, description="Micro trades before scaling up"
    )

    # Fee configuration
    maker_fee_rate: Decimal = Field(default=Decimal("0.001"), description="Maker fee rate (0.1%)")
    taker_fee_rate: Decimal = Field(default=Decimal("0.001"), description="Taker fee rate (0.1%)")
    bnb_discount_enabled: bool = Field(default=False, description="BNB fee discount enabled")
    bnb_discount_rate: Decimal = Field(
        default=Decimal("0.00075"), description="Fee rate with BNB discount (0.075%)"
    )

    # Profitability gates
    gate_backtest_min_profit_factor: float = Field(
        default=1.5, description="Min profit factor to pass backtest gate"
    )
    gate_backtest_min_trades: int = Field(
        default=30, description="Min trades in backtest to be statistically valid"
    )
    gate_paper_min_trades: int = Field(
        default=20, description="Min trades in paper mode before live"
    )
    gate_paper_min_win_rate: float = Field(
        default=0.45, description="Min win rate in paper mode (0-1)"
    )
    gate_paper_min_net_pnl: Decimal = Field(
        default=Decimal("0"), description="Min net P&L in paper mode"
    )

    # Storage
    database_url: str = Field(
        default="sqlite:///data/scalper.db", description="Database URL"
    )
    trade_blotter_path: Path = Field(
        default=Path("data/trades.csv"), description="Trade blotter CSV path"
    )

    # Logging
    log_level: str = Field(default="INFO", description="Log level")
    log_json: bool = Field(default=True, description="Use JSON structured logging")
    log_file: Optional[Path] = Field(default=Path("logs/scalper.log"), description="Log file path")

    # Metrics
    metrics_enabled: bool = Field(default=True, description="Enable Prometheus metrics")
    metrics_port: int = Field(default=8000, description="Prometheus metrics port")

    # Sub-configs
    binance: BinanceConfig = Field(default_factory=BinanceConfig)
    risk: RiskConfig = Field(default_factory=RiskConfig)
    strategy: StrategyConfig = Field(default_factory=StrategyConfig)
    execution: ExecutionConfig = Field(default_factory=ExecutionConfig)
    backtest: BacktestConfig = Field(default_factory=BacktestConfig)

    @field_validator("mode", mode="before")
    @classmethod
    def validate_mode(cls, v: str) -> str:
        """Validate and normalize trading mode."""
        return v.lower()

    def validate_live_mode(self) -> tuple[bool, list[str]]:
        """
        Validate that live mode safety gates are satisfied.

        Returns:
            (is_valid, error_messages)
        """
        if self.mode != TradingMode.LIVE:
            return True, []

        errors = []

        if not self.live_trading_enabled:
            errors.append("LIVE_TRADING_ENABLED must be true for live mode")

        if not self.live_acknowledge_risk:
            errors.append("LIVE_ACKNOWLEDGE_RISK must be true (you acknowledge trading risk)")

        if not self.binance.api_key:
            errors.append("BINANCE_API_KEY is required for live mode")

        if not self.binance.api_secret:
            errors.append("BINANCE_API_SECRET is required for live mode")

        return len(errors) == 0, errors

    def get_effective_fee_rate(self) -> Decimal:
        """Get effective fee rate (considering BNB discount)."""
        if self.bnb_discount_enabled:
            return self.bnb_discount_rate
        # We're taker-focused
        return self.taker_fee_rate

    def get_total_roundtrip_fee_bps(self) -> float:
        """Get total round-trip fee in basis points."""
        fee_rate = self.get_effective_fee_rate()
        # Buy + Sell
        return float(fee_rate * 2 * 10000)


# Global config instance
_config: Optional[Config] = None


def get_config() -> Config:
    """Get global configuration instance."""
    global _config
    if _config is None:
        _config = Config()
    return _config
