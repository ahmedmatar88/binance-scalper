"""Performance reporter - calculate backtest metrics."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

import numpy as np
import pandas as pd

from ..domain.entities import Trade


@dataclass
class PerformanceMetrics:
    """Backtest performance metrics."""

    # Trade statistics
    total_trades: int
    winning_trades: int
    losing_trades: int
    win_rate: float

    # P&L metrics
    total_pnl: float
    total_fees: float
    gross_pnl: float
    net_pnl: float

    # Win/Loss metrics
    avg_win: float
    avg_loss: float
    largest_win: float
    largest_loss: float
    profit_factor: float

    # Risk metrics
    max_drawdown: float
    max_drawdown_pct: float
    sharpe_ratio: Optional[float]
    sortino_ratio: Optional[float]

    # Additional metrics
    avg_hold_time_seconds: float
    total_return_pct: float
    trades_per_day: float


class PerformanceReporter:
    """
    Calculate comprehensive backtest performance metrics.

    Metrics include:
    - Win rate, profit factor, avg win/loss
    - Sharpe ratio, Sortino ratio
    - Max drawdown, max adverse excursion
    - Return statistics
    """

    def __init__(self, initial_capital: Decimal) -> None:
        """
        Initialize performance reporter.

        Args:
            initial_capital: Starting capital
        """
        self.initial_capital = float(initial_capital)

    def calculate_metrics(self, trades: list[Trade]) -> PerformanceMetrics:
        """
        Calculate all performance metrics from trade list.

        Args:
            trades: List of completed trades

        Returns:
            PerformanceMetrics object
        """
        if not trades:
            return self._empty_metrics()

        # Basic trade stats
        total_trades = len(trades)
        winners = [t for t in trades if t.is_winner]
        losers = [t for t in trades if not t.is_winner]

        winning_trades = len(winners)
        losing_trades = len(losers)
        win_rate = winning_trades / total_trades if total_trades > 0 else 0.0

        # P&L metrics
        total_pnl = sum(float(t.net_pnl) for t in trades)
        total_fees = sum(float(t.fees_paid) for t in trades)
        gross_pnl = sum(float(t.gross_pnl) for t in trades)
        net_pnl = total_pnl

        # Win/Loss metrics
        wins = [float(t.net_pnl) for t in winners]
        losses = [abs(float(t.net_pnl)) for t in losers]

        avg_win = np.mean(wins) if wins else 0.0
        avg_loss = np.mean(losses) if losses else 0.0
        largest_win = max(wins) if wins else 0.0
        largest_loss = max(losses) if losses else 0.0

        # Profit factor
        total_wins = sum(wins)
        total_losses = sum(losses)
        profit_factor = total_wins / total_losses if total_losses > 0 else float("inf")

        # Drawdown metrics
        equity_curve = self._calculate_equity_curve(trades)
        max_dd, max_dd_pct = self._calculate_max_drawdown(equity_curve)

        # Risk-adjusted returns
        returns = [float(t.net_pnl) / self.initial_capital for t in trades]
        sharpe = self._calculate_sharpe_ratio(returns)
        sortino = self._calculate_sortino_ratio(returns)

        # Time metrics
        hold_times = [t.hold_duration_seconds for t in trades]
        avg_hold_time = np.mean(hold_times) if hold_times else 0.0

        # Calculate duration in days
        if len(trades) >= 2:
            duration_days = (trades[-1].exit_time - trades[0].entry_time).total_seconds() / 86400
            trades_per_day = total_trades / duration_days if duration_days > 0 else 0.0
        else:
            trades_per_day = 0.0

        # Total return
        total_return_pct = (net_pnl / self.initial_capital) * 100

        return PerformanceMetrics(
            total_trades=total_trades,
            winning_trades=winning_trades,
            losing_trades=losing_trades,
            win_rate=win_rate,
            total_pnl=total_pnl,
            total_fees=total_fees,
            gross_pnl=gross_pnl,
            net_pnl=net_pnl,
            avg_win=avg_win,
            avg_loss=avg_loss,
            largest_win=largest_win,
            largest_loss=largest_loss,
            profit_factor=profit_factor,
            max_drawdown=max_dd,
            max_drawdown_pct=max_dd_pct,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            avg_hold_time_seconds=avg_hold_time,
            total_return_pct=total_return_pct,
            trades_per_day=trades_per_day,
        )

    def _calculate_equity_curve(self, trades: list[Trade]) -> list[float]:
        """Calculate cumulative equity curve."""
        equity = self.initial_capital
        curve = [equity]

        for trade in trades:
            equity += float(trade.net_pnl)
            curve.append(equity)

        return curve

    def _calculate_max_drawdown(self, equity_curve: list[float]) -> tuple[float, float]:
        """
        Calculate maximum drawdown.

        Returns:
            (max_drawdown_absolute, max_drawdown_percent)
        """
        if len(equity_curve) < 2:
            return 0.0, 0.0

        peak = equity_curve[0]
        max_dd = 0.0
        max_dd_pct = 0.0

        for equity in equity_curve:
            if equity > peak:
                peak = equity

            dd = peak - equity
            dd_pct = (dd / peak * 100) if peak > 0 else 0.0

            if dd > max_dd:
                max_dd = dd
                max_dd_pct = dd_pct

        return max_dd, max_dd_pct

    def _calculate_sharpe_ratio(
        self, returns: list[float], risk_free_rate: float = 0.0
    ) -> Optional[float]:
        """Calculate Sharpe ratio."""
        if len(returns) < 2:
            return None

        mean_return = np.mean(returns)
        std_return = np.std(returns, ddof=1)

        if std_return == 0:
            return None

        # Annualized Sharpe (assuming 252 trading days)
        sharpe = (mean_return - risk_free_rate) / std_return * np.sqrt(252)

        return float(sharpe)

    def _calculate_sortino_ratio(
        self, returns: list[float], risk_free_rate: float = 0.0
    ) -> Optional[float]:
        """Calculate Sortino ratio (downside deviation only)."""
        if len(returns) < 2:
            return None

        mean_return = np.mean(returns)

        # Calculate downside deviation (only negative returns)
        downside_returns = [r for r in returns if r < 0]
        if not downside_returns:
            return None

        downside_std = np.std(downside_returns, ddof=1)

        if downside_std == 0:
            return None

        # Annualized Sortino
        sortino = (mean_return - risk_free_rate) / downside_std * np.sqrt(252)

        return float(sortino)

    def _empty_metrics(self) -> PerformanceMetrics:
        """Return empty metrics when no trades."""
        return PerformanceMetrics(
            total_trades=0,
            winning_trades=0,
            losing_trades=0,
            win_rate=0.0,
            total_pnl=0.0,
            total_fees=0.0,
            gross_pnl=0.0,
            net_pnl=0.0,
            avg_win=0.0,
            avg_loss=0.0,
            largest_win=0.0,
            largest_loss=0.0,
            profit_factor=0.0,
            max_drawdown=0.0,
            max_drawdown_pct=0.0,
            sharpe_ratio=None,
            sortino_ratio=None,
            avg_hold_time_seconds=0.0,
            total_return_pct=0.0,
            trades_per_day=0.0,
        )

    def generate_report(self, metrics: PerformanceMetrics) -> str:
        """
        Generate formatted text report.

        Args:
            metrics: Performance metrics

        Returns:
            Formatted report string
        """
        report = []
        report.append("=" * 60)
        report.append("BACKTEST PERFORMANCE REPORT")
        report.append("=" * 60)
        report.append("")

        report.append("TRADE STATISTICS")
        report.append("-" * 60)
        report.append(f"Total Trades:        {metrics.total_trades}")
        report.append(f"Winning Trades:      {metrics.winning_trades}")
        report.append(f"Losing Trades:       {metrics.losing_trades}")
        report.append(f"Win Rate:            {metrics.win_rate:.2%}")
        report.append(f"Trades/Day:          {metrics.trades_per_day:.1f}")
        report.append("")

        report.append("P&L METRICS")
        report.append("-" * 60)
        report.append(f"Gross P&L:           ${metrics.gross_pnl:,.2f}")
        report.append(f"Total Fees:          ${metrics.total_fees:,.2f}")
        report.append(f"Net P&L:             ${metrics.net_pnl:,.2f}")
        report.append(f"Total Return:        {metrics.total_return_pct:.2f}%")
        report.append("")

        report.append("WIN/LOSS ANALYSIS")
        report.append("-" * 60)
        report.append(f"Average Win:         ${metrics.avg_win:.2f}")
        report.append(f"Average Loss:        ${metrics.avg_loss:.2f}")
        report.append(f"Largest Win:         ${metrics.largest_win:.2f}")
        report.append(f"Largest Loss:        ${metrics.largest_loss:.2f}")
        report.append(f"Profit Factor:       {metrics.profit_factor:.2f}")
        report.append("")

        report.append("RISK METRICS")
        report.append("-" * 60)
        report.append(f"Max Drawdown:        ${metrics.max_drawdown:.2f} ({metrics.max_drawdown_pct:.2f}%)")
        if metrics.sharpe_ratio:
            report.append(f"Sharpe Ratio:        {metrics.sharpe_ratio:.2f}")
        if metrics.sortino_ratio:
            report.append(f"Sortino Ratio:       {metrics.sortino_ratio:.2f}")
        report.append(f"Avg Hold Time:       {metrics.avg_hold_time_seconds / 60:.1f} minutes")
        report.append("")

        report.append("=" * 60)

        return "\n".join(report)
