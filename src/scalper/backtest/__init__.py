"""Backtesting module for strategy validation."""

from .engine import BacktestConfig, BacktestEngine, BacktestResult
from .gate import (
    GateCheckResult,
    ProfitabilityGate,
    ProfitabilityGateResult,
    ProfitabilityThresholds,
    validate_strategy_profitability,
)
from .metrics import (
    PerformanceCalculator,
    PerformanceMetrics,
    calculate_max_drawdown,
    calculate_profit_factor,
    calculate_win_rate,
)
from .slippage import (
    FillSimulator,
    LatencySimulator,
    SlippageConfig,
    SlippageModel,
    SlippageSimulator,
)
from .validation import (
    CrossValidationResult,
    KFoldValidator,
    WalkForwardResult,
    WalkForwardValidator,
    WalkForwardWindow,
)

__all__ = [
    "BacktestConfig",
    "BacktestEngine",
    "BacktestResult",
    "CrossValidationResult",
    "FillSimulator",
    "GateCheckResult",
    "KFoldValidator",
    "LatencySimulator",
    "PerformanceCalculator",
    "PerformanceMetrics",
    "ProfitabilityGate",
    "ProfitabilityGateResult",
    "ProfitabilityThresholds",
    "SlippageConfig",
    "SlippageModel",
    "SlippageSimulator",
    "WalkForwardResult",
    "WalkForwardValidator",
    "WalkForwardWindow",
    "calculate_max_drawdown",
    "calculate_profit_factor",
    "calculate_win_rate",
    "validate_strategy_profitability",
]
