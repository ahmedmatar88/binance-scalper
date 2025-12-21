"""Walk-forward validation for strategy robustness testing."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Callable, Optional, Type

from loguru import logger

from ..data.storage import DataStorage
from ..strategy.base import BaseStrategy
from .engine import BacktestConfig, BacktestEngine, BacktestResult
from .metrics import PerformanceCalculator, PerformanceMetrics


@dataclass
class WalkForwardWindow:
    """A single walk-forward window."""

    window_id: int
    train_start: datetime
    train_end: datetime
    test_start: datetime
    test_end: datetime
    train_result: Optional[BacktestResult] = None
    test_result: Optional[BacktestResult] = None

    @property
    def train_duration(self) -> timedelta:
        return self.train_end - self.train_start

    @property
    def test_duration(self) -> timedelta:
        return self.test_end - self.test_start


@dataclass
class WalkForwardResult:
    """Complete walk-forward validation result."""

    # Summary
    total_windows: int = 0
    successful_windows: int = 0
    failed_windows: int = 0

    # Aggregate test performance
    combined_net_pnl: Decimal = Decimal("0")
    combined_trades: int = 0
    combined_win_rate: float = 0.0
    combined_profit_factor: float = 0.0

    # Consistency metrics
    pnl_consistency: float = 0.0  # % of windows profitable
    efficiency_ratio: float = 0.0  # Test performance / Train performance

    # Risk metrics
    worst_window_pnl: Decimal = Decimal("0")
    best_window_pnl: Decimal = Decimal("0")
    avg_window_pnl: Decimal = Decimal("0")
    pnl_std_dev: float = 0.0

    # Detailed results
    windows: list[WalkForwardWindow] = field(default_factory=list)

    # Robustness score (0-100)
    robustness_score: float = 0.0

    def is_robust(self, min_score: float = 60.0) -> bool:
        """Check if strategy passes robustness threshold."""
        return self.robustness_score >= min_score


class WalkForwardValidator:
    """
    Walk-forward validation for out-of-sample testing.

    Walk-forward analysis divides historical data into multiple
    train/test windows to validate strategy performance is not
    due to overfitting.

    Process:
    1. Divide data into N overlapping windows
    2. For each window:
       a. Train on in-sample period
       b. Test on out-of-sample period
    3. Aggregate out-of-sample performance
    4. Calculate robustness metrics
    """

    def __init__(
        self,
        strategy_factory: Callable[..., BaseStrategy],
        backtest_config: BacktestConfig,
        data_storage: Optional[DataStorage] = None,
    ) -> None:
        """
        Initialize walk-forward validator.

        Args:
            strategy_factory: Factory function to create strategy instances
            backtest_config: Configuration for backtests
            data_storage: Data storage for loading klines
        """
        self.strategy_factory = strategy_factory
        self.backtest_config = backtest_config
        self.data_storage = data_storage or DataStorage()
        self.performance_calc = PerformanceCalculator()

        logger.info("Initialized WalkForwardValidator")

    async def validate(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
        train_ratio: float = 0.7,
        num_windows: int = 5,
        step_forward: bool = True,
        progress_callback: Optional[Callable[[int, int], None]] = None,
    ) -> WalkForwardResult:
        """
        Run walk-forward validation.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Overall start time
            end_time: Overall end time
            train_ratio: Ratio of window for training (0.7 = 70% train, 30% test)
            num_windows: Number of walk-forward windows
            step_forward: If True, windows step forward; if False, anchored
            progress_callback: Optional progress callback

        Returns:
            WalkForwardResult with aggregate metrics
        """
        logger.info(
            "Starting walk-forward validation",
            symbol=symbol,
            interval=interval,
            windows=num_windows,
            train_ratio=train_ratio,
        )

        # Generate windows
        windows = self._generate_windows(
            start_time=start_time,
            end_time=end_time,
            train_ratio=train_ratio,
            num_windows=num_windows,
            step_forward=step_forward,
        )

        # Load full data set
        all_klines = self.data_storage.load_klines(
            symbol=symbol,
            interval=interval,
            start_time=start_time,
            end_time=end_time,
        )

        if not all_klines:
            raise ValueError(f"No data found for {symbol} {interval}")

        logger.info(f"Loaded {len(all_klines)} klines for validation")

        # Run each window
        result = WalkForwardResult(total_windows=len(windows))

        for i, window in enumerate(windows):
            if progress_callback:
                progress_callback(i, len(windows))

            try:
                # Filter klines for this window
                train_klines = self._filter_klines(
                    all_klines, window.train_start, window.train_end
                )
                test_klines = self._filter_klines(
                    all_klines, window.test_start, window.test_end
                )

                # Run train backtest
                train_strategy = self.strategy_factory(symbol=symbol)
                train_engine = BacktestEngine(
                    strategy=train_strategy,
                    config=self.backtest_config,
                    data_storage=self.data_storage,
                )
                window.train_result = await train_engine.run(
                    symbol=symbol,
                    interval=interval,
                    start_time=window.train_start,
                    end_time=window.train_end,
                    klines=train_klines,
                )

                # Run test backtest with fresh strategy
                test_strategy = self.strategy_factory(symbol=symbol)
                test_engine = BacktestEngine(
                    strategy=test_strategy,
                    config=self.backtest_config,
                    data_storage=self.data_storage,
                )
                window.test_result = await test_engine.run(
                    symbol=symbol,
                    interval=interval,
                    start_time=window.test_start,
                    end_time=window.test_end,
                    klines=test_klines,
                )

                result.successful_windows += 1

                logger.debug(
                    f"Window {i + 1}/{len(windows)} complete",
                    train_pnl=float(window.train_result.net_pnl),
                    test_pnl=float(window.test_result.net_pnl),
                )

            except Exception as e:
                logger.error(f"Window {i + 1} failed: {e}")
                result.failed_windows += 1

            result.windows.append(window)

        # Calculate aggregate metrics
        self._calculate_aggregate_metrics(result)

        logger.info(
            "Walk-forward validation complete",
            robustness_score=result.robustness_score,
            pnl_consistency=result.pnl_consistency,
            combined_pnl=float(result.combined_net_pnl),
        )

        return result

    def _generate_windows(
        self,
        start_time: datetime,
        end_time: datetime,
        train_ratio: float,
        num_windows: int,
        step_forward: bool,
    ) -> list[WalkForwardWindow]:
        """Generate walk-forward windows."""
        total_duration = end_time - start_time
        windows = []

        if step_forward:
            # Rolling windows
            window_duration = total_duration / num_windows
            train_duration = window_duration * train_ratio
            test_duration = window_duration * (1 - train_ratio)

            for i in range(num_windows):
                window_start = start_time + (window_duration * i)
                train_end = window_start + train_duration
                test_end = window_start + window_duration

                windows.append(WalkForwardWindow(
                    window_id=i,
                    train_start=window_start,
                    train_end=train_end,
                    test_start=train_end,
                    test_end=test_end,
                ))
        else:
            # Anchored windows (expanding train period)
            step_size = total_duration * (1 - train_ratio) / num_windows

            for i in range(num_windows):
                train_end = start_time + (total_duration * train_ratio) + (step_size * i)
                test_start = train_end
                test_end = test_start + step_size

                if test_end > end_time:
                    test_end = end_time

                windows.append(WalkForwardWindow(
                    window_id=i,
                    train_start=start_time,  # Anchored to start
                    train_end=train_end,
                    test_start=test_start,
                    test_end=test_end,
                ))

        return windows

    def _filter_klines(
        self,
        klines: list[dict],
        start: datetime,
        end: datetime,
    ) -> list[dict]:
        """Filter klines to a time range."""
        return [
            k for k in klines
            if start <= k["open_time"] < end
        ]

    def _calculate_aggregate_metrics(self, result: WalkForwardResult) -> None:
        """Calculate aggregate walk-forward metrics."""
        test_pnls = []
        train_pnls = []
        test_trades = 0
        test_wins = 0

        for window in result.windows:
            if window.test_result:
                pnl = window.test_result.net_pnl
                test_pnls.append(pnl)
                result.combined_net_pnl += pnl
                test_trades += window.test_result.total_trades
                test_wins += window.test_result.winning_trades

            if window.train_result:
                train_pnls.append(window.train_result.net_pnl)

        if not test_pnls:
            return

        result.combined_trades = test_trades

        # Combined win rate
        if test_trades > 0:
            result.combined_win_rate = test_wins / test_trades

        # P&L statistics
        result.worst_window_pnl = min(test_pnls)
        result.best_window_pnl = max(test_pnls)
        result.avg_window_pnl = sum(test_pnls, Decimal("0")) / len(test_pnls)

        # P&L standard deviation
        if len(test_pnls) > 1:
            mean = float(result.avg_window_pnl)
            variance = sum((float(p) - mean) ** 2 for p in test_pnls) / (len(test_pnls) - 1)
            result.pnl_std_dev = variance ** 0.5

        # P&L consistency (% of profitable windows)
        profitable_windows = sum(1 for p in test_pnls if p > 0)
        result.pnl_consistency = profitable_windows / len(test_pnls) * 100

        # Efficiency ratio (test performance vs train performance)
        if train_pnls and sum(train_pnls, Decimal("0")) > 0:
            result.efficiency_ratio = float(
                sum(test_pnls, Decimal("0")) / sum(train_pnls, Decimal("0"))
            ) * 100

        # Combined profit factor
        gross_profit = sum(float(p) for p in test_pnls if p > 0)
        gross_loss = abs(sum(float(p) for p in test_pnls if p < 0))
        if gross_loss > 0:
            result.combined_profit_factor = gross_profit / gross_loss

        # Robustness score (0-100)
        result.robustness_score = self._calculate_robustness_score(result)

    def _calculate_robustness_score(self, result: WalkForwardResult) -> float:
        """
        Calculate overall robustness score.

        Factors:
        - P&L consistency (30%)
        - Efficiency ratio (25%)
        - Profit factor (20%)
        - Win rate (15%)
        - Volatility (10%)
        """
        score = 0.0

        # P&L consistency (0-30 points)
        # 100% consistency = 30 points
        score += min(result.pnl_consistency, 100) * 0.3

        # Efficiency ratio (0-25 points)
        # 100% efficiency = 25 points, cap at 150%
        eff = min(result.efficiency_ratio, 150)
        score += (eff / 150) * 25

        # Profit factor (0-20 points)
        # PF of 2.0 = 20 points
        pf = min(result.combined_profit_factor, 3.0)
        score += (pf / 3.0) * 20

        # Win rate (0-15 points)
        # 60% win rate = 15 points
        wr = min(result.combined_win_rate, 0.7)
        score += (wr / 0.7) * 15

        # Low volatility bonus (0-10 points)
        # Lower std dev = better
        if result.pnl_std_dev > 0 and float(result.avg_window_pnl) > 0:
            cv = result.pnl_std_dev / float(result.avg_window_pnl)  # Coefficient of variation
            if cv < 1:
                score += (1 - cv) * 10

        return min(score, 100.0)


@dataclass
class CrossValidationResult:
    """Result from k-fold cross validation."""

    folds: int = 0
    avg_net_pnl: Decimal = Decimal("0")
    avg_win_rate: float = 0.0
    avg_profit_factor: float = 0.0
    pnl_std_dev: float = 0.0
    fold_results: list = field(default_factory=list)

    def is_consistent(self, max_cv: float = 0.5) -> bool:
        """Check if results are consistent (low coefficient of variation)."""
        if float(self.avg_net_pnl) == 0:
            return False
        cv = self.pnl_std_dev / abs(float(self.avg_net_pnl))
        return cv < max_cv


class KFoldValidator:
    """
    K-fold cross-validation for strategy testing.

    Divides data into K equal folds, using each fold as
    test data once while training on the remaining K-1 folds.
    """

    def __init__(
        self,
        strategy_factory: Callable[..., BaseStrategy],
        backtest_config: BacktestConfig,
        data_storage: Optional[DataStorage] = None,
    ) -> None:
        """Initialize k-fold validator."""
        self.strategy_factory = strategy_factory
        self.backtest_config = backtest_config
        self.data_storage = data_storage or DataStorage()

    async def validate(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: datetime,
        k_folds: int = 5,
    ) -> CrossValidationResult:
        """
        Run k-fold cross validation.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Start time
            end_time: End time
            k_folds: Number of folds

        Returns:
            CrossValidationResult
        """
        logger.info(f"Starting {k_folds}-fold cross validation")

        # Load data
        all_klines = self.data_storage.load_klines(
            symbol=symbol,
            interval=interval,
            start_time=start_time,
            end_time=end_time,
        )

        if not all_klines:
            raise ValueError(f"No data found for {symbol}")

        # Divide into folds
        fold_size = len(all_klines) // k_folds
        fold_results = []

        for i in range(k_folds):
            # Test fold
            test_start = i * fold_size
            test_end = test_start + fold_size if i < k_folds - 1 else len(all_klines)
            test_klines = all_klines[test_start:test_end]

            if not test_klines:
                continue

            # Create strategy and run backtest
            strategy = self.strategy_factory(symbol=symbol)
            engine = BacktestEngine(
                strategy=strategy,
                config=self.backtest_config,
                data_storage=self.data_storage,
            )

            result = await engine.run(
                symbol=symbol,
                interval=interval,
                start_time=test_klines[0]["open_time"],
                end_time=test_klines[-1]["close_time"],
                klines=test_klines,
            )

            fold_results.append(result)
            logger.debug(f"Fold {i + 1}/{k_folds}: PnL = {float(result.net_pnl):.2f}")

        # Aggregate results
        return self._aggregate_fold_results(fold_results, k_folds)

    def _aggregate_fold_results(
        self,
        fold_results: list[BacktestResult],
        k_folds: int,
    ) -> CrossValidationResult:
        """Aggregate fold results."""
        result = CrossValidationResult(folds=k_folds)

        if not fold_results:
            return result

        pnls = [r.net_pnl for r in fold_results]
        win_rates = [r.win_rate for r in fold_results]
        profit_factors = [r.profit_factor for r in fold_results]

        result.avg_net_pnl = sum(pnls, Decimal("0")) / len(pnls)
        result.avg_win_rate = sum(win_rates) / len(win_rates)
        result.avg_profit_factor = sum(profit_factors) / len(profit_factors)

        # P&L standard deviation
        if len(pnls) > 1:
            mean = float(result.avg_net_pnl)
            variance = sum((float(p) - mean) ** 2 for p in pnls) / (len(pnls) - 1)
            result.pnl_std_dev = variance ** 0.5

        result.fold_results = [
            {
                "fold": i,
                "net_pnl": float(r.net_pnl),
                "win_rate": r.win_rate,
                "profit_factor": r.profit_factor,
                "trades": r.total_trades,
            }
            for i, r in enumerate(fold_results)
        ]

        return result
