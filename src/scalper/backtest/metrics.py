"""Performance metrics calculator for backtest analysis."""

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from loguru import logger


@dataclass
class PerformanceMetrics:
    """Comprehensive trading performance metrics."""

    # Basic statistics
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    breakeven_trades: int = 0

    # P&L metrics
    gross_profit: Decimal = Decimal("0")
    gross_loss: Decimal = Decimal("0")
    net_pnl: Decimal = Decimal("0")
    total_fees: Decimal = Decimal("0")
    total_slippage: Decimal = Decimal("0")

    # Averages
    avg_win: Decimal = Decimal("0")
    avg_loss: Decimal = Decimal("0")
    avg_trade: Decimal = Decimal("0")
    avg_win_loss_ratio: float = 0.0

    # Extremes
    largest_win: Decimal = Decimal("0")
    largest_loss: Decimal = Decimal("0")
    max_consecutive_wins: int = 0
    max_consecutive_losses: int = 0

    # Rates
    win_rate: float = 0.0
    profit_factor: float = 0.0
    expectancy: Decimal = Decimal("0")
    expectancy_pct: float = 0.0

    # Risk metrics
    max_drawdown: Decimal = Decimal("0")
    max_drawdown_pct: float = 0.0
    max_drawdown_duration: timedelta = timedelta(0)
    recovery_factor: float = 0.0
    ulcer_index: float = 0.0

    # Risk-adjusted returns
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    calmar_ratio: float = 0.0
    information_ratio: float = 0.0
    omega_ratio: float = 0.0

    # Return metrics
    total_return: float = 0.0
    annualized_return: float = 0.0
    volatility: float = 0.0
    downside_volatility: float = 0.0

    # Time metrics
    avg_trade_duration: timedelta = timedelta(0)
    avg_bars_in_trade: float = 0.0
    exposure_time_pct: float = 0.0

    # Monthly/periodic returns
    monthly_returns: list = field(default_factory=list)
    best_month: float = 0.0
    worst_month: float = 0.0
    positive_months: int = 0
    negative_months: int = 0


class PerformanceCalculator:
    """
    Calculates comprehensive performance metrics from trade data.

    Features:
    - Risk-adjusted return metrics (Sharpe, Sortino, Calmar)
    - Drawdown analysis
    - Win/loss statistics
    - Expectancy calculation
    - Monthly return analysis
    """

    def __init__(
        self,
        risk_free_rate: float = 0.0,
        periods_per_year: int = 252,
    ) -> None:
        """
        Initialize performance calculator.

        Args:
            risk_free_rate: Annual risk-free rate for Sharpe/Sortino
            periods_per_year: Trading periods per year (252 for daily)
        """
        self.risk_free_rate = risk_free_rate
        self.periods_per_year = periods_per_year

    def calculate(
        self,
        trades: list,
        equity_curve: list[dict],
        initial_capital: Decimal,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
    ) -> PerformanceMetrics:
        """
        Calculate comprehensive performance metrics.

        Args:
            trades: List of Trade objects or dicts
            equity_curve: List of equity curve points
            initial_capital: Initial capital
            start_time: Backtest start time
            end_time: Backtest end time

        Returns:
            PerformanceMetrics with all calculated values
        """
        metrics = PerformanceMetrics()

        if not trades:
            return metrics

        # Basic trade statistics
        self._calculate_trade_stats(metrics, trades)

        # P&L metrics
        self._calculate_pnl_metrics(metrics, trades)

        # Streaks
        self._calculate_streaks(metrics, trades)

        # Expectancy
        self._calculate_expectancy(metrics)

        # Drawdown analysis
        if equity_curve:
            self._calculate_drawdown_metrics(metrics, equity_curve, initial_capital)

        # Risk-adjusted returns
        self._calculate_risk_adjusted_returns(metrics, trades, equity_curve, initial_capital)

        # Time metrics
        self._calculate_time_metrics(metrics, trades, equity_curve, start_time, end_time)

        # Monthly returns
        if equity_curve:
            self._calculate_monthly_returns(metrics, equity_curve)

        return metrics

    def _calculate_trade_stats(self, metrics: PerformanceMetrics, trades: list) -> None:
        """Calculate basic trade statistics."""
        metrics.total_trades = len(trades)

        for trade in trades:
            pnl = self._get_pnl(trade)
            if pnl > 0:
                metrics.winning_trades += 1
            elif pnl < 0:
                metrics.losing_trades += 1
            else:
                metrics.breakeven_trades += 1

        if metrics.total_trades > 0:
            metrics.win_rate = metrics.winning_trades / metrics.total_trades

    def _calculate_pnl_metrics(self, metrics: PerformanceMetrics, trades: list) -> None:
        """Calculate P&L metrics."""
        wins = []
        losses = []

        for trade in trades:
            pnl = self._get_pnl(trade)
            gross_pnl = self._get_gross_pnl(trade)
            fees = self._get_fees(trade)
            slippage = self._get_slippage(trade)

            metrics.total_fees += fees
            metrics.total_slippage += slippage

            if pnl > 0:
                metrics.gross_profit += gross_pnl
                wins.append(pnl)
            elif pnl < 0:
                metrics.gross_loss += abs(gross_pnl)
                losses.append(abs(pnl))

        # Net P&L
        metrics.net_pnl = metrics.gross_profit - metrics.gross_loss - metrics.total_fees

        # Averages
        if wins:
            metrics.avg_win = sum(wins, Decimal("0")) / len(wins)
            metrics.largest_win = max(wins)
        if losses:
            metrics.avg_loss = sum(losses, Decimal("0")) / len(losses)
            metrics.largest_loss = max(losses)

        if metrics.total_trades > 0:
            metrics.avg_trade = metrics.net_pnl / metrics.total_trades

        # Win/loss ratio
        if metrics.avg_loss > 0:
            metrics.avg_win_loss_ratio = float(metrics.avg_win / metrics.avg_loss)

        # Profit factor
        if metrics.gross_loss > 0:
            metrics.profit_factor = float(metrics.gross_profit / metrics.gross_loss)

    def _calculate_streaks(self, metrics: PerformanceMetrics, trades: list) -> None:
        """Calculate win/loss streaks."""
        current_wins = 0
        current_losses = 0
        max_wins = 0
        max_losses = 0

        for trade in trades:
            pnl = self._get_pnl(trade)
            if pnl > 0:
                current_wins += 1
                current_losses = 0
                max_wins = max(max_wins, current_wins)
            elif pnl < 0:
                current_losses += 1
                current_wins = 0
                max_losses = max(max_losses, current_losses)
            else:
                current_wins = 0
                current_losses = 0

        metrics.max_consecutive_wins = max_wins
        metrics.max_consecutive_losses = max_losses

    def _calculate_expectancy(self, metrics: PerformanceMetrics) -> None:
        """Calculate trade expectancy."""
        if metrics.total_trades == 0:
            return

        # Expectancy = (Win% × Avg Win) - (Loss% × Avg Loss)
        win_pct = metrics.win_rate
        loss_pct = 1 - win_pct

        metrics.expectancy = (
            Decimal(str(win_pct)) * metrics.avg_win -
            Decimal(str(loss_pct)) * metrics.avg_loss
        )

        # Expectancy as percentage of avg trade size
        if metrics.avg_trade != 0:
            metrics.expectancy_pct = float(metrics.expectancy / abs(metrics.avg_trade) * 100)

    def _calculate_drawdown_metrics(
        self,
        metrics: PerformanceMetrics,
        equity_curve: list[dict],
        initial_capital: Decimal,
    ) -> None:
        """Calculate drawdown metrics."""
        if not equity_curve:
            return

        peak = equity_curve[0].get("equity", float(initial_capital))
        max_dd = 0.0
        max_dd_pct = 0.0
        dd_start_idx = 0
        max_dd_duration = 0
        current_dd_duration = 0

        squared_dd_sum = 0.0  # For Ulcer Index

        for i, point in enumerate(equity_curve):
            equity = point.get("equity", float(initial_capital))

            if equity > peak:
                peak = equity
                current_dd_duration = 0
                dd_start_idx = i
            else:
                dd = peak - equity
                dd_pct = (dd / peak * 100) if peak > 0 else 0

                if dd > max_dd:
                    max_dd = dd
                    max_dd_pct = dd_pct

                current_dd_duration = i - dd_start_idx
                max_dd_duration = max(max_dd_duration, current_dd_duration)

                # For Ulcer Index
                squared_dd_sum += dd_pct ** 2

        metrics.max_drawdown = Decimal(str(max_dd))
        metrics.max_drawdown_pct = max_dd_pct

        # Ulcer Index (root mean square of drawdowns)
        if len(equity_curve) > 0:
            metrics.ulcer_index = math.sqrt(squared_dd_sum / len(equity_curve))

        # Recovery Factor = Net Profit / Max Drawdown
        if max_dd > 0:
            metrics.recovery_factor = float(metrics.net_pnl) / max_dd

    def _calculate_risk_adjusted_returns(
        self,
        metrics: PerformanceMetrics,
        trades: list,
        equity_curve: list[dict],
        initial_capital: Decimal,
    ) -> None:
        """Calculate risk-adjusted return metrics."""
        if len(trades) < 2:
            return

        # Calculate returns series
        returns = [float(self._get_pnl(t) / initial_capital) for t in trades]

        avg_return = sum(returns) / len(returns)
        metrics.total_return = sum(returns) * 100

        # Standard deviation (volatility)
        variance = sum((r - avg_return) ** 2 for r in returns) / (len(returns) - 1)
        std_dev = math.sqrt(variance)
        metrics.volatility = std_dev * math.sqrt(self.periods_per_year) * 100

        # Downside deviation (for Sortino)
        negative_returns = [r for r in returns if r < 0]
        if negative_returns:
            downside_variance = sum(r ** 2 for r in negative_returns) / len(negative_returns)
            downside_std = math.sqrt(downside_variance)
            metrics.downside_volatility = downside_std * math.sqrt(self.periods_per_year) * 100
        else:
            downside_std = 0.001  # Prevent division by zero

        # Sharpe Ratio
        excess_return = avg_return - self.risk_free_rate / self.periods_per_year
        if std_dev > 0:
            metrics.sharpe_ratio = excess_return / std_dev * math.sqrt(self.periods_per_year)

        # Sortino Ratio
        if downside_std > 0:
            metrics.sortino_ratio = excess_return / downside_std * math.sqrt(self.periods_per_year)

        # Calmar Ratio
        if metrics.max_drawdown_pct > 0:
            metrics.calmar_ratio = metrics.total_return / metrics.max_drawdown_pct

        # Omega Ratio (threshold = 0)
        gains = sum(r for r in returns if r > 0)
        losses = abs(sum(r for r in returns if r < 0))
        if losses > 0:
            metrics.omega_ratio = gains / losses

    def _calculate_time_metrics(
        self,
        metrics: PerformanceMetrics,
        trades: list,
        equity_curve: list[dict],
        start_time: Optional[datetime],
        end_time: Optional[datetime],
    ) -> None:
        """Calculate time-based metrics."""
        if not trades:
            return

        # Average trade duration
        durations = []
        bars_held = []

        for trade in trades:
            entry = self._get_entry_time(trade)
            exit_time = self._get_exit_time(trade)
            if entry and exit_time:
                durations.append(exit_time - entry)

            held = self._get_bars_held(trade)
            if held:
                bars_held.append(held)

        if durations:
            total_duration = sum(durations, timedelta())
            metrics.avg_trade_duration = total_duration / len(durations)

        if bars_held:
            metrics.avg_bars_in_trade = sum(bars_held) / len(bars_held)

        # Exposure time (percentage of time in market)
        if equity_curve and len(equity_curve) > 1:
            in_position = sum(1 for p in equity_curve if p.get("position_value", 0) > 0)
            metrics.exposure_time_pct = in_position / len(equity_curve) * 100

        # Annualized return
        if start_time and end_time:
            duration = end_time - start_time
            if duration.days > 0:
                years = duration.days / 365.0
                if metrics.total_return != 0:
                    total_mult = 1 + metrics.total_return / 100
                    if total_mult > 0:
                        metrics.annualized_return = (total_mult ** (1 / years) - 1) * 100

    def _calculate_monthly_returns(
        self,
        metrics: PerformanceMetrics,
        equity_curve: list[dict],
    ) -> None:
        """Calculate monthly return statistics."""
        if len(equity_curve) < 2:
            return

        # Group by month
        monthly_data = {}
        for point in equity_curve:
            time = point.get("time")
            if time:
                month_key = time.strftime("%Y-%m")
                if month_key not in monthly_data:
                    monthly_data[month_key] = {"start": point["equity"], "end": point["equity"]}
                else:
                    monthly_data[month_key]["end"] = point["equity"]

        # Calculate monthly returns
        monthly_returns = []
        for month, data in monthly_data.items():
            if data["start"] > 0:
                ret = (data["end"] - data["start"]) / data["start"] * 100
                monthly_returns.append({"month": month, "return": ret})

        metrics.monthly_returns = monthly_returns

        if monthly_returns:
            returns_only = [m["return"] for m in monthly_returns]
            metrics.best_month = max(returns_only)
            metrics.worst_month = min(returns_only)
            metrics.positive_months = len([r for r in returns_only if r > 0])
            metrics.negative_months = len([r for r in returns_only if r < 0])

    # Helper methods for accessing trade data

    def _get_pnl(self, trade) -> Decimal:
        """Get net P&L from trade."""
        if hasattr(trade, "net_pnl"):
            return trade.net_pnl
        elif isinstance(trade, dict):
            return Decimal(str(trade.get("net_pnl", 0)))
        return Decimal("0")

    def _get_gross_pnl(self, trade) -> Decimal:
        """Get gross P&L from trade."""
        if hasattr(trade, "gross_pnl"):
            return trade.gross_pnl
        elif isinstance(trade, dict):
            return Decimal(str(trade.get("gross_pnl", 0)))
        return Decimal("0")

    def _get_fees(self, trade) -> Decimal:
        """Get fees from trade."""
        if hasattr(trade, "fees_paid"):
            return trade.fees_paid
        elif isinstance(trade, dict):
            return Decimal(str(trade.get("fees", trade.get("fees_paid", 0))))
        return Decimal("0")

    def _get_slippage(self, trade) -> Decimal:
        """Get slippage from trade."""
        if hasattr(trade, "slippage_cost"):
            return trade.slippage_cost
        elif isinstance(trade, dict):
            return Decimal(str(trade.get("slippage_cost", 0)))
        return Decimal("0")

    def _get_entry_time(self, trade) -> Optional[datetime]:
        """Get entry time from trade."""
        if hasattr(trade, "entry_time"):
            return trade.entry_time
        elif isinstance(trade, dict):
            entry = trade.get("entry_time")
            if isinstance(entry, str):
                return datetime.fromisoformat(entry)
            return entry
        return None

    def _get_exit_time(self, trade) -> Optional[datetime]:
        """Get exit time from trade."""
        if hasattr(trade, "exit_time"):
            return trade.exit_time
        elif isinstance(trade, dict):
            exit_t = trade.get("exit_time")
            if isinstance(exit_t, str):
                return datetime.fromisoformat(exit_t)
            return exit_t
        return None

    def _get_bars_held(self, trade) -> Optional[int]:
        """Get bars held from trade."""
        if hasattr(trade, "bars_held"):
            return trade.bars_held
        elif isinstance(trade, dict):
            return trade.get("bars_held")
        return None


def calculate_profit_factor(trades: list) -> float:
    """Quick profit factor calculation."""
    gross_profit = Decimal("0")
    gross_loss = Decimal("0")

    for trade in trades:
        if hasattr(trade, "net_pnl"):
            pnl = trade.net_pnl
        else:
            pnl = Decimal(str(trade.get("net_pnl", 0)))

        if pnl > 0:
            gross_profit += pnl
        else:
            gross_loss += abs(pnl)

    if gross_loss > 0:
        return float(gross_profit / gross_loss)
    return float("inf") if gross_profit > 0 else 0.0


def calculate_win_rate(trades: list) -> float:
    """Quick win rate calculation."""
    if not trades:
        return 0.0

    winners = 0
    for trade in trades:
        if hasattr(trade, "net_pnl"):
            pnl = trade.net_pnl
        else:
            pnl = Decimal(str(trade.get("net_pnl", 0)))

        if pnl > 0:
            winners += 1

    return winners / len(trades)


def calculate_max_drawdown(equity_curve: list[dict]) -> tuple[float, float]:
    """Quick max drawdown calculation."""
    if not equity_curve:
        return 0.0, 0.0

    peak = equity_curve[0].get("equity", 0)
    max_dd = 0.0
    max_dd_pct = 0.0

    for point in equity_curve:
        equity = point.get("equity", 0)
        peak = max(peak, equity)

        if peak > 0:
            dd = peak - equity
            dd_pct = dd / peak * 100

            if dd > max_dd:
                max_dd = dd
                max_dd_pct = dd_pct

    return max_dd, max_dd_pct
