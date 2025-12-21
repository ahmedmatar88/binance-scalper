"""Profitability gate for strategy validation before live trading."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from loguru import logger

from .engine import BacktestResult
from .metrics import PerformanceMetrics
from .validation import WalkForwardResult


@dataclass
class ProfitabilityThresholds:
    """Minimum thresholds for strategy profitability."""

    # P&L requirements
    min_net_pnl: Decimal = Decimal("0")  # Must be profitable
    min_profit_factor: float = 1.2       # Gross profit / gross loss
    min_win_rate: float = 0.4            # 40% win rate

    # Risk-adjusted returns
    min_sharpe_ratio: float = 0.5        # Annualized Sharpe
    min_sortino_ratio: float = 0.5       # Annualized Sortino
    max_drawdown_pct: float = 20.0       # Maximum drawdown %

    # Trade statistics
    min_trades: int = 30                 # Minimum sample size
    min_avg_trade: Decimal = Decimal("0")  # Average trade must be positive
    max_consecutive_losses: int = 10     # Max losing streak

    # Walk-forward requirements
    min_robustness_score: float = 50.0   # Walk-forward robustness
    min_pnl_consistency: float = 50.0    # % of profitable windows
    min_efficiency_ratio: float = 50.0   # Test/train performance %

    # Expectancy
    min_expectancy: Decimal = Decimal("0")  # Expected value per trade


@dataclass
class GateCheckResult:
    """Result of a single gate check."""

    name: str
    passed: bool
    actual_value: str
    threshold: str
    message: str


@dataclass
class ProfitabilityGateResult:
    """Complete profitability gate validation result."""

    passed: bool
    total_checks: int = 0
    passed_checks: int = 0
    failed_checks: int = 0
    critical_failures: list[str] = None
    warnings: list[str] = None
    checks: list[GateCheckResult] = None
    recommendation: str = ""

    def __post_init__(self):
        if self.critical_failures is None:
            self.critical_failures = []
        if self.warnings is None:
            self.warnings = []
        if self.checks is None:
            self.checks = []


class ProfitabilityGate:
    """
    Enforces profitability requirements before live trading.

    Acts as a final checkpoint to ensure a strategy meets
    minimum performance thresholds across multiple dimensions:
    - Absolute profitability
    - Risk-adjusted returns
    - Statistical significance
    - Out-of-sample robustness
    """

    def __init__(
        self,
        thresholds: Optional[ProfitabilityThresholds] = None,
        strict_mode: bool = False,
    ) -> None:
        """
        Initialize profitability gate.

        Args:
            thresholds: Profitability thresholds (uses defaults if None)
            strict_mode: If True, all checks must pass; if False, only critical
        """
        self.thresholds = thresholds or ProfitabilityThresholds()
        self.strict_mode = strict_mode

        logger.info(
            "Initialized ProfitabilityGate",
            strict_mode=strict_mode,
            min_profit_factor=self.thresholds.min_profit_factor,
            min_sharpe=self.thresholds.min_sharpe_ratio,
        )

    def check_backtest(self, result: BacktestResult) -> ProfitabilityGateResult:
        """
        Check if backtest result meets profitability requirements.

        Args:
            result: BacktestResult from backtest engine

        Returns:
            ProfitabilityGateResult with pass/fail and details
        """
        checks = []

        # Net P&L check (critical)
        checks.append(self._check_net_pnl(result.net_pnl))

        # Profit factor check (critical)
        checks.append(self._check_profit_factor(result.profit_factor))

        # Win rate check
        checks.append(self._check_win_rate(result.win_rate))

        # Sharpe ratio check
        checks.append(self._check_sharpe(result.sharpe_ratio))

        # Sortino ratio check
        checks.append(self._check_sortino(result.sortino_ratio))

        # Max drawdown check (critical)
        checks.append(self._check_drawdown(result.max_drawdown_pct))

        # Minimum trades check (critical)
        checks.append(self._check_min_trades(result.total_trades))

        # Average trade check
        avg_trade = result.net_pnl / result.total_trades if result.total_trades > 0 else Decimal("0")
        checks.append(self._check_avg_trade(avg_trade))

        # Consecutive losses check
        checks.append(self._check_consecutive_losses(result.max_consecutive_losses))

        return self._compile_result(checks)

    def check_metrics(self, metrics: PerformanceMetrics) -> ProfitabilityGateResult:
        """
        Check if performance metrics meet profitability requirements.

        Args:
            metrics: PerformanceMetrics from performance calculator

        Returns:
            ProfitabilityGateResult
        """
        checks = []

        # Net P&L check (critical)
        checks.append(self._check_net_pnl(metrics.net_pnl))

        # Profit factor check (critical)
        checks.append(self._check_profit_factor(metrics.profit_factor))

        # Win rate check
        checks.append(self._check_win_rate(metrics.win_rate))

        # Sharpe ratio check
        checks.append(self._check_sharpe(metrics.sharpe_ratio))

        # Sortino ratio check
        checks.append(self._check_sortino(metrics.sortino_ratio))

        # Max drawdown check (critical)
        checks.append(self._check_drawdown(metrics.max_drawdown_pct))

        # Minimum trades check (critical)
        checks.append(self._check_min_trades(metrics.total_trades))

        # Average trade check
        checks.append(self._check_avg_trade(metrics.avg_trade))

        # Consecutive losses check
        checks.append(self._check_consecutive_losses(metrics.max_consecutive_losses))

        # Expectancy check
        checks.append(self._check_expectancy(metrics.expectancy))

        return self._compile_result(checks)

    def check_walk_forward(self, result: WalkForwardResult) -> ProfitabilityGateResult:
        """
        Check if walk-forward result meets robustness requirements.

        Args:
            result: WalkForwardResult from walk-forward validator

        Returns:
            ProfitabilityGateResult
        """
        checks = []

        # Robustness score check (critical)
        checks.append(GateCheckResult(
            name="robustness_score",
            passed=result.robustness_score >= self.thresholds.min_robustness_score,
            actual_value=f"{result.robustness_score:.1f}",
            threshold=f">= {self.thresholds.min_robustness_score}",
            message="Walk-forward robustness score",
        ))

        # P&L consistency check (critical)
        checks.append(GateCheckResult(
            name="pnl_consistency",
            passed=result.pnl_consistency >= self.thresholds.min_pnl_consistency,
            actual_value=f"{result.pnl_consistency:.1f}%",
            threshold=f">= {self.thresholds.min_pnl_consistency}%",
            message="Percentage of profitable windows",
        ))

        # Efficiency ratio check
        checks.append(GateCheckResult(
            name="efficiency_ratio",
            passed=result.efficiency_ratio >= self.thresholds.min_efficiency_ratio,
            actual_value=f"{result.efficiency_ratio:.1f}%",
            threshold=f">= {self.thresholds.min_efficiency_ratio}%",
            message="Out-of-sample vs in-sample performance",
        ))

        # Combined profit factor
        checks.append(GateCheckResult(
            name="combined_profit_factor",
            passed=result.combined_profit_factor >= self.thresholds.min_profit_factor,
            actual_value=f"{result.combined_profit_factor:.2f}",
            threshold=f">= {self.thresholds.min_profit_factor}",
            message="Combined walk-forward profit factor",
        ))

        # Combined net P&L
        checks.append(GateCheckResult(
            name="combined_net_pnl",
            passed=result.combined_net_pnl > 0,
            actual_value=f"{float(result.combined_net_pnl):.2f}",
            threshold="> 0",
            message="Combined net P&L across all windows",
        ))

        return self._compile_result(checks)

    def check_all(
        self,
        backtest: Optional[BacktestResult] = None,
        metrics: Optional[PerformanceMetrics] = None,
        walk_forward: Optional[WalkForwardResult] = None,
    ) -> ProfitabilityGateResult:
        """
        Comprehensive check of all available results.

        Args:
            backtest: Backtest result
            metrics: Performance metrics
            walk_forward: Walk-forward result

        Returns:
            Combined ProfitabilityGateResult
        """
        all_checks = []

        if backtest:
            bt_result = self.check_backtest(backtest)
            all_checks.extend(bt_result.checks)

        if metrics:
            m_result = self.check_metrics(metrics)
            # Avoid duplicate checks
            existing_names = {c.name for c in all_checks}
            for check in m_result.checks:
                if check.name not in existing_names:
                    all_checks.append(check)

        if walk_forward:
            wf_result = self.check_walk_forward(walk_forward)
            all_checks.extend(wf_result.checks)

        return self._compile_result(all_checks)

    # Individual check methods

    def _check_net_pnl(self, net_pnl: Decimal) -> GateCheckResult:
        """Check net P&L threshold."""
        return GateCheckResult(
            name="net_pnl",
            passed=net_pnl >= self.thresholds.min_net_pnl,
            actual_value=f"{float(net_pnl):.2f}",
            threshold=f">= {float(self.thresholds.min_net_pnl)}",
            message="Net profit/loss (critical)",
        )

    def _check_profit_factor(self, pf: float) -> GateCheckResult:
        """Check profit factor threshold."""
        return GateCheckResult(
            name="profit_factor",
            passed=pf >= self.thresholds.min_profit_factor,
            actual_value=f"{pf:.2f}",
            threshold=f">= {self.thresholds.min_profit_factor}",
            message="Profit factor (critical)",
        )

    def _check_win_rate(self, wr: float) -> GateCheckResult:
        """Check win rate threshold."""
        return GateCheckResult(
            name="win_rate",
            passed=wr >= self.thresholds.min_win_rate,
            actual_value=f"{wr * 100:.1f}%",
            threshold=f">= {self.thresholds.min_win_rate * 100}%",
            message="Win rate",
        )

    def _check_sharpe(self, sharpe: float) -> GateCheckResult:
        """Check Sharpe ratio threshold."""
        return GateCheckResult(
            name="sharpe_ratio",
            passed=sharpe >= self.thresholds.min_sharpe_ratio,
            actual_value=f"{sharpe:.2f}",
            threshold=f">= {self.thresholds.min_sharpe_ratio}",
            message="Sharpe ratio",
        )

    def _check_sortino(self, sortino: float) -> GateCheckResult:
        """Check Sortino ratio threshold."""
        return GateCheckResult(
            name="sortino_ratio",
            passed=sortino >= self.thresholds.min_sortino_ratio,
            actual_value=f"{sortino:.2f}",
            threshold=f">= {self.thresholds.min_sortino_ratio}",
            message="Sortino ratio",
        )

    def _check_drawdown(self, dd_pct: float) -> GateCheckResult:
        """Check max drawdown threshold."""
        return GateCheckResult(
            name="max_drawdown",
            passed=dd_pct <= self.thresholds.max_drawdown_pct,
            actual_value=f"{dd_pct:.2f}%",
            threshold=f"<= {self.thresholds.max_drawdown_pct}%",
            message="Maximum drawdown (critical)",
        )

    def _check_min_trades(self, trades: int) -> GateCheckResult:
        """Check minimum trades threshold."""
        return GateCheckResult(
            name="min_trades",
            passed=trades >= self.thresholds.min_trades,
            actual_value=str(trades),
            threshold=f">= {self.thresholds.min_trades}",
            message="Minimum sample size (critical)",
        )

    def _check_avg_trade(self, avg: Decimal) -> GateCheckResult:
        """Check average trade threshold."""
        return GateCheckResult(
            name="avg_trade",
            passed=avg >= self.thresholds.min_avg_trade,
            actual_value=f"{float(avg):.4f}",
            threshold=f">= {float(self.thresholds.min_avg_trade)}",
            message="Average trade P&L",
        )

    def _check_consecutive_losses(self, losses: int) -> GateCheckResult:
        """Check consecutive losses threshold."""
        return GateCheckResult(
            name="consecutive_losses",
            passed=losses <= self.thresholds.max_consecutive_losses,
            actual_value=str(losses),
            threshold=f"<= {self.thresholds.max_consecutive_losses}",
            message="Maximum consecutive losses",
        )

    def _check_expectancy(self, expectancy: Decimal) -> GateCheckResult:
        """Check expectancy threshold."""
        return GateCheckResult(
            name="expectancy",
            passed=expectancy >= self.thresholds.min_expectancy,
            actual_value=f"{float(expectancy):.4f}",
            threshold=f">= {float(self.thresholds.min_expectancy)}",
            message="Trade expectancy",
        )

    def _compile_result(self, checks: list[GateCheckResult]) -> ProfitabilityGateResult:
        """Compile checks into final result."""
        critical_checks = {"net_pnl", "profit_factor", "max_drawdown", "min_trades",
                          "robustness_score", "pnl_consistency"}

        passed_checks = [c for c in checks if c.passed]
        failed_checks = [c for c in checks if not c.passed]

        critical_failures = [c.name for c in failed_checks if c.name in critical_checks]
        warnings = [c.name for c in failed_checks if c.name not in critical_checks]

        # In strict mode, all must pass; otherwise only critical
        if self.strict_mode:
            passed = len(failed_checks) == 0
        else:
            passed = len(critical_failures) == 0

        # Generate recommendation
        if passed and len(warnings) == 0:
            recommendation = "Strategy meets all profitability requirements. Proceed to paper trading."
        elif passed:
            recommendation = f"Strategy meets critical requirements but has {len(warnings)} warning(s). Review before proceeding."
        else:
            recommendation = f"Strategy FAILS profitability gate. {len(critical_failures)} critical failure(s). Do not proceed to live trading."

        return ProfitabilityGateResult(
            passed=passed,
            total_checks=len(checks),
            passed_checks=len(passed_checks),
            failed_checks=len(failed_checks),
            critical_failures=critical_failures,
            warnings=warnings,
            checks=checks,
            recommendation=recommendation,
        )

    def format_report(self, result: ProfitabilityGateResult) -> str:
        """Format gate result as readable report."""
        lines = [
            "=" * 60,
            "PROFITABILITY GATE REPORT",
            "=" * 60,
            "",
            f"Status: {'PASSED ✓' if result.passed else 'FAILED ✗'}",
            f"Checks: {result.passed_checks}/{result.total_checks} passed",
            "",
        ]

        if result.critical_failures:
            lines.append("CRITICAL FAILURES:")
            for name in result.critical_failures:
                check = next((c for c in result.checks if c.name == name), None)
                if check:
                    lines.append(f"  ✗ {check.message}")
                    lines.append(f"    Actual: {check.actual_value}, Required: {check.threshold}")
            lines.append("")

        if result.warnings:
            lines.append("WARNINGS:")
            for name in result.warnings:
                check = next((c for c in result.checks if c.name == name), None)
                if check:
                    lines.append(f"  ⚠ {check.message}")
                    lines.append(f"    Actual: {check.actual_value}, Required: {check.threshold}")
            lines.append("")

        lines.append("ALL CHECKS:")
        for check in result.checks:
            status = "✓" if check.passed else "✗"
            lines.append(f"  {status} {check.name}: {check.actual_value} ({check.threshold})")

        lines.extend([
            "",
            "-" * 60,
            f"RECOMMENDATION: {result.recommendation}",
            "=" * 60,
        ])

        return "\n".join(lines)


# Convenience function
def validate_strategy_profitability(
    backtest: Optional[BacktestResult] = None,
    walk_forward: Optional[WalkForwardResult] = None,
    thresholds: Optional[ProfitabilityThresholds] = None,
    strict: bool = False,
) -> tuple[bool, str]:
    """
    Quick validation of strategy profitability.

    Args:
        backtest: Backtest result
        walk_forward: Walk-forward result
        thresholds: Custom thresholds
        strict: Strict mode

    Returns:
        Tuple of (passed, report)
    """
    gate = ProfitabilityGate(thresholds=thresholds, strict_mode=strict)
    result = gate.check_all(backtest=backtest, walk_forward=walk_forward)
    report = gate.format_report(result)
    return result.passed, report
