"""Profitability gate validator - enforce thresholds before live trading."""

from dataclasses import dataclass
from typing import Optional

from loguru import logger

from ..backtest.performance import PerformanceMetrics
from ..ops.config import Config


@dataclass
class GateResult:
    """Result of gate validation."""

    passed: bool
    gate_name: str
    reasons: list[str]

    @property
    def reason(self) -> str:
        """Get single reason string."""
        return "; ".join(self.reasons) if self.reasons else "All checks passed"


class GateValidator:
    """
    Validate backtest/paper results against profitability gates.

    Gates enforce minimum thresholds before allowing live trading:
    - Backtest gate: Profit factor, min trades, positive P&L
    - Paper gate: Win rate, min trades, positive P&L

    This prevents live trading with unproven strategies.
    """

    def __init__(self, config: Config) -> None:
        """
        Initialize gate validator.

        Args:
            config: Application configuration
        """
        self.config = config

        # Backtest gate thresholds
        self.backtest_min_profit_factor = config.gate_backtest_min_profit_factor
        self.backtest_min_trades = config.gate_backtest_min_trades

        # Paper gate thresholds
        self.paper_min_trades = config.gate_paper_min_trades
        self.paper_min_win_rate = config.gate_paper_min_win_rate
        self.paper_min_net_pnl = float(config.gate_paper_min_net_pnl)

    def validate_backtest(self, metrics: PerformanceMetrics) -> GateResult:
        """
        Validate backtest results against gate.

        Args:
            metrics: Backtest performance metrics

        Returns:
            GateResult with pass/fail and reasons
        """
        logger.info("Validating backtest gate")

        reasons = []

        # Check 1: Minimum trades
        if metrics.total_trades < self.backtest_min_trades:
            reasons.append(
                f"Insufficient trades: {metrics.total_trades} < {self.backtest_min_trades} required"
            )

        # Check 2: Profit factor
        if metrics.profit_factor < self.backtest_min_profit_factor:
            reasons.append(
                f"Low profit factor: {metrics.profit_factor:.2f} < {self.backtest_min_profit_factor} required"
            )

        # Check 3: Positive net P&L
        if metrics.net_pnl <= 0:
            reasons.append(f"Negative P&L: ${metrics.net_pnl:.2f}")

        # Check 4: Win rate sanity check (at least 30%)
        if metrics.win_rate < 0.30:
            reasons.append(
                f"Low win rate: {metrics.win_rate:.1%} < 30% minimum"
            )

        passed = len(reasons) == 0

        if passed:
            logger.info("✅ Backtest gate PASSED")
        else:
            logger.warning(f"❌ Backtest gate FAILED: {'; '.join(reasons)}")

        return GateResult(
            passed=passed,
            gate_name="backtest",
            reasons=reasons,
        )

    def validate_paper(self, metrics: PerformanceMetrics) -> GateResult:
        """
        Validate paper trading results against gate.

        Args:
            metrics: Paper trading performance metrics

        Returns:
            GateResult with pass/fail and reasons
        """
        logger.info("Validating paper trading gate")

        reasons = []

        # Check 1: Minimum trades
        if metrics.total_trades < self.paper_min_trades:
            reasons.append(
                f"Insufficient trades: {metrics.total_trades} < {self.paper_min_trades} required"
            )

        # Check 2: Win rate
        if metrics.win_rate < self.paper_min_win_rate:
            reasons.append(
                f"Low win rate: {metrics.win_rate:.1%} < {self.paper_min_win_rate:.1%} required"
            )

        # Check 3: Net P&L
        if metrics.net_pnl < self.paper_min_net_pnl:
            reasons.append(
                f"Negative P&L: ${metrics.net_pnl:.2f} < ${self.paper_min_net_pnl:.2f} required"
            )

        # Check 4: Profit factor sanity (at least 1.0)
        if metrics.profit_factor < 1.0:
            reasons.append(
                f"Profit factor < 1.0: {metrics.profit_factor:.2f}"
            )

        passed = len(reasons) == 0

        if passed:
            logger.info("✅ Paper trading gate PASSED")
        else:
            logger.warning(f"❌ Paper trading gate FAILED: {'; '.join(reasons)}")

        return GateResult(
            passed=passed,
            gate_name="paper",
            reasons=reasons,
        )

    def generate_report(
        self,
        backtest_result: Optional[GateResult] = None,
        paper_result: Optional[GateResult] = None,
    ) -> str:
        """
        Generate profitability gate report.

        Args:
            backtest_result: Backtest gate result
            paper_result: Paper gate result

        Returns:
            Formatted report string
        """
        lines = []
        lines.append("=" * 60)
        lines.append("PROFITABILITY GATES VALIDATION REPORT")
        lines.append("=" * 60)
        lines.append("")

        if backtest_result:
            lines.append("BACKTEST GATE")
            lines.append("-" * 60)
            status = "✅ PASSED" if backtest_result.passed else "❌ FAILED"
            lines.append(f"Status: {status}")
            if backtest_result.reasons:
                lines.append("Reasons:")
                for reason in backtest_result.reasons:
                    lines.append(f"  • {reason}")
            lines.append("")

        if paper_result:
            lines.append("PAPER TRADING GATE")
            lines.append("-" * 60)
            status = "✅ PASSED" if paper_result.passed else "❌ FAILED"
            lines.append(f"Status: {status}")
            if paper_result.reasons:
                lines.append("Reasons:")
                for reason in paper_result.reasons:
                    lines.append(f"  • {reason}")
            lines.append("")

        # Overall verdict
        lines.append("OVERALL VERDICT")
        lines.append("-" * 60)

        if backtest_result and paper_result:
            if backtest_result.passed and paper_result.passed:
                lines.append("✅ ALL GATES PASSED - Ready for live trading")
                lines.append("")
                lines.append("⚠️  IMPORTANT REMINDERS:")
                lines.append("  • Start with micro-size mode")
                lines.append("  • Monitor closely during first sessions")
                lines.append("  • Set appropriate daily loss limits")
                lines.append("  • You are solely responsible for any losses")
            else:
                lines.append("❌ GATES FAILED - Live trading NOT recommended")
                lines.append("")
                lines.append("Required actions:")
                if not backtest_result.passed:
                    lines.append("  • Improve backtest performance")
                if not paper_result.passed:
                    lines.append("  • Run more paper trading")
                lines.append("  • Tune strategy parameters")
                lines.append("  • Re-validate before live trading")
        elif backtest_result:
            if backtest_result.passed:
                lines.append("✅ Backtest gate passed")
                lines.append("Next step: Run paper trading")
            else:
                lines.append("❌ Backtest gate failed")
                lines.append("Fix backtest issues before paper trading")
        elif paper_result:
            if paper_result.passed:
                lines.append("✅ Paper trading gate passed")
                lines.append("Prerequisite: Ensure backtest also passed")
            else:
                lines.append("❌ Paper trading gate failed")
                lines.append("Continue paper trading until passing")

        lines.append("")
        lines.append("=" * 60)

        return "\n".join(lines)
