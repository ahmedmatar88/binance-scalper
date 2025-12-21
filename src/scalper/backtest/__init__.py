"""Backtesting module for strategy validation."""

from .engine import BacktestConfig, BacktestEngine, BacktestResult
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

__all__ = [
    "BacktestConfig",
    "BacktestEngine",
    "BacktestResult",
    "FillSimulator",
    "LatencySimulator",
    "PerformanceCalculator",
    "PerformanceMetrics",
    "SlippageConfig",
    "SlippageModel",
    "SlippageSimulator",
    "calculate_max_drawdown",
    "calculate_profit_factor",
    "calculate_win_rate",
]
