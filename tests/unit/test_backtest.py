"""Unit tests for backtest module."""

import pytest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from src.scalper.backtest.slippage import (
    FillSimulator,
    LatencySimulator,
    SlippageConfig,
    SlippageModel,
    SlippageSimulator,
)
from src.scalper.backtest.metrics import (
    PerformanceCalculator,
    PerformanceMetrics,
    calculate_profit_factor,
    calculate_win_rate,
    calculate_max_drawdown,
)
from src.scalper.backtest.gate import (
    ProfitabilityGate,
    ProfitabilityThresholds,
    ProfitabilityGateResult,
)
from src.scalper.backtest.engine import BacktestConfig, BacktestResult


# =============================================================================
# Slippage Simulator Tests
# =============================================================================


class TestSlippageSimulator:
    """Tests for SlippageSimulator."""

    def test_no_slippage_model(self):
        """Test no slippage model returns zero."""
        config = SlippageConfig(model=SlippageModel.NONE)
        simulator = SlippageSimulator(config=config)

        slippage = simulator.calculate_slippage(
            side="BUY",
            quantity=Decimal("1.0"),
            price=Decimal("50000"),
            spread_bps=2.0,
        )

        assert slippage == Decimal("0")

    def test_fixed_slippage_model(self):
        """Test fixed slippage model."""
        config = SlippageConfig(
            model=SlippageModel.FIXED,
            fixed_slippage_bps=5.0,
        )
        simulator = SlippageSimulator(config=config)

        slippage = simulator.calculate_slippage(
            side="BUY",
            quantity=Decimal("1.0"),
            price=Decimal("50000"),
            spread_bps=2.0,
        )

        # 5 bps of 50000 = 25
        expected = Decimal("50000") * Decimal("5.0") / Decimal("10000")
        assert slippage == expected

    def test_get_fill_price_buy(self):
        """Test fill price calculation for buy order."""
        config = SlippageConfig(
            model=SlippageModel.FIXED,
            fixed_slippage_bps=10.0,
        )
        simulator = SlippageSimulator(config=config)

        fill_price = simulator.get_fill_price(
            side="BUY",
            reference_price=Decimal("50000"),
            quantity=Decimal("1.0"),
            spread_bps=2.0,
        )

        # Buy: pay more
        assert fill_price > Decimal("50000")

    def test_get_fill_price_sell(self):
        """Test fill price calculation for sell order."""
        config = SlippageConfig(
            model=SlippageModel.FIXED,
            fixed_slippage_bps=10.0,
        )
        simulator = SlippageSimulator(config=config)

        fill_price = simulator.get_fill_price(
            side="SELL",
            reference_price=Decimal("50000"),
            quantity=Decimal("1.0"),
            spread_bps=2.0,
        )

        # Sell: receive less
        assert fill_price < Decimal("50000")

    def test_volume_impact_model(self):
        """Test volume impact slippage model."""
        config = SlippageConfig(
            model=SlippageModel.VOLUME_IMPACT,
            base_impact_bps=2.0,
            volume_coefficient=0.1,
        )
        simulator = SlippageSimulator(config=config)

        # Small order relative to volume
        small_slippage = simulator.calculate_slippage(
            side="BUY",
            quantity=Decimal("1.0"),
            price=Decimal("50000"),
            spread_bps=2.0,
            avg_volume=Decimal("1000"),
        )

        # Large order relative to volume
        large_slippage = simulator.calculate_slippage(
            side="BUY",
            quantity=Decimal("100"),
            price=Decimal("50000"),
            spread_bps=2.0,
            avg_volume=Decimal("100"),
        )

        # Large orders should have more slippage
        assert large_slippage > small_slippage


class TestLatencySimulator:
    """Tests for LatencySimulator."""

    def test_latency_within_bounds(self):
        """Test latency is within bounds."""
        simulator = LatencySimulator(
            base_latency_ms=50.0,
            max_latency_ms=500.0,
        )

        for _ in range(100):
            latency = simulator.get_latency_ms()
            assert 10.0 <= latency <= 500.0


class TestFillSimulator:
    """Tests for FillSimulator."""

    def test_simulate_fill_complete(self):
        """Test complete fill simulation."""
        simulator = FillSimulator()

        result = simulator.simulate_fill(
            side="BUY",
            quantity=Decimal("1.0"),
            reference_price=Decimal("50000"),
            spread_bps=2.0,
            fee_rate=Decimal("0.001"),
        )

        assert "fill_price" in result
        assert "notional" in result
        assert "fee" in result
        assert "slippage_cost" in result
        assert result["side"] == "BUY"


# =============================================================================
# Performance Metrics Tests
# =============================================================================


class TestPerformanceCalculator:
    """Tests for PerformanceCalculator."""

    @pytest.fixture
    def sample_trades(self):
        """Sample trades for testing."""
        return [
            {"net_pnl": Decimal("100"), "gross_pnl": Decimal("110"), "fees": Decimal("10")},
            {"net_pnl": Decimal("-50"), "gross_pnl": Decimal("-45"), "fees": Decimal("5")},
            {"net_pnl": Decimal("75"), "gross_pnl": Decimal("80"), "fees": Decimal("5")},
            {"net_pnl": Decimal("-25"), "gross_pnl": Decimal("-22"), "fees": Decimal("3")},
            {"net_pnl": Decimal("150"), "gross_pnl": Decimal("160"), "fees": Decimal("10")},
        ]

    @pytest.fixture
    def sample_equity_curve(self):
        """Sample equity curve for testing."""
        base_time = datetime(2024, 1, 1)
        return [
            {"time": base_time, "equity": 10000},
            {"time": base_time + timedelta(hours=1), "equity": 10100},
            {"time": base_time + timedelta(hours=2), "equity": 10050},
            {"time": base_time + timedelta(hours=3), "equity": 10125},
            {"time": base_time + timedelta(hours=4), "equity": 10100},
            {"time": base_time + timedelta(hours=5), "equity": 10250},
        ]

    def test_calculate_basic_stats(self, sample_trades):
        """Test basic trade statistics calculation."""
        calc = PerformanceCalculator()
        metrics = calc.calculate(
            trades=sample_trades,
            equity_curve=[],
            initial_capital=Decimal("10000"),
        )

        assert metrics.total_trades == 5
        assert metrics.winning_trades == 3
        assert metrics.losing_trades == 2
        assert metrics.win_rate == 0.6

    def test_calculate_pnl_metrics(self, sample_trades):
        """Test P&L metrics calculation."""
        calc = PerformanceCalculator()
        metrics = calc.calculate(
            trades=sample_trades,
            equity_curve=[],
            initial_capital=Decimal("10000"),
        )

        assert metrics.net_pnl == Decimal("250")  # 100 - 50 + 75 - 25 + 150
        assert metrics.profit_factor > 0

    def test_calculate_drawdown(self, sample_equity_curve):
        """Test max drawdown calculation."""
        calc = PerformanceCalculator()
        metrics = calc.calculate(
            trades=[{"net_pnl": Decimal("100")}],
            equity_curve=sample_equity_curve,
            initial_capital=Decimal("10000"),
        )

        # Should detect some drawdown
        assert metrics.max_drawdown >= Decimal("0")


class TestQuickMetricFunctions:
    """Tests for quick metric calculation functions."""

    def test_calculate_profit_factor(self):
        """Test profit factor calculation."""
        trades = [
            {"net_pnl": Decimal("100")},
            {"net_pnl": Decimal("-50")},
            {"net_pnl": Decimal("75")},
        ]

        pf = calculate_profit_factor(trades)
        # Profit = 175, Loss = 50, PF = 3.5
        assert pf == pytest.approx(3.5)

    def test_calculate_win_rate(self):
        """Test win rate calculation."""
        trades = [
            {"net_pnl": Decimal("100")},
            {"net_pnl": Decimal("-50")},
            {"net_pnl": Decimal("75")},
            {"net_pnl": Decimal("-25")},
        ]

        wr = calculate_win_rate(trades)
        assert wr == 0.5

    def test_calculate_max_drawdown(self):
        """Test max drawdown calculation."""
        equity = [
            {"equity": 10000},
            {"equity": 10500},  # Peak
            {"equity": 10000},  # -500 DD (4.76%)
            {"equity": 10250},
        ]

        dd, dd_pct = calculate_max_drawdown(equity)
        assert dd == 500
        assert dd_pct == pytest.approx(4.76, rel=0.01)


# =============================================================================
# Profitability Gate Tests
# =============================================================================


class TestProfitabilityGate:
    """Tests for ProfitabilityGate."""

    @pytest.fixture
    def good_backtest_result(self):
        """Create a passing backtest result."""
        return BacktestResult(
            run_id="test",
            symbol="BTCUSDT",
            interval="1m",
            start_time=datetime(2024, 1, 1),
            end_time=datetime(2024, 1, 31),
            duration=timedelta(days=30),
            initial_capital=Decimal("10000"),
            final_capital=Decimal("11000"),
            peak_capital=Decimal("11200"),
            min_capital=Decimal("9800"),
            total_trades=50,
            winning_trades=30,
            losing_trades=20,
            net_pnl=Decimal("1000"),
            gross_pnl=Decimal("1100"),
            total_fees=Decimal("100"),
            win_rate=0.6,
            profit_factor=2.0,
            sharpe_ratio=1.5,
            sortino_ratio=2.0,
            max_drawdown=Decimal("200"),
            max_drawdown_pct=2.0,
            max_consecutive_losses=3,
        )

    @pytest.fixture
    def bad_backtest_result(self):
        """Create a failing backtest result."""
        return BacktestResult(
            run_id="test",
            symbol="BTCUSDT",
            interval="1m",
            start_time=datetime(2024, 1, 1),
            end_time=datetime(2024, 1, 31),
            duration=timedelta(days=30),
            initial_capital=Decimal("10000"),
            final_capital=Decimal("9000"),
            peak_capital=Decimal("10100"),
            min_capital=Decimal("8500"),
            total_trades=20,
            winning_trades=8,
            losing_trades=12,
            net_pnl=Decimal("-1000"),
            gross_pnl=Decimal("-900"),
            total_fees=Decimal("100"),
            win_rate=0.4,
            profit_factor=0.7,
            sharpe_ratio=-0.5,
            sortino_ratio=-0.3,
            max_drawdown=Decimal("1500"),
            max_drawdown_pct=15.0,
            max_consecutive_losses=6,
        )

    def test_gate_passes_good_result(self, good_backtest_result):
        """Test gate passes a good backtest result."""
        gate = ProfitabilityGate()
        result = gate.check_backtest(good_backtest_result)

        assert result.passed is True
        assert len(result.critical_failures) == 0

    def test_gate_fails_bad_result(self, bad_backtest_result):
        """Test gate fails a bad backtest result."""
        gate = ProfitabilityGate()
        result = gate.check_backtest(bad_backtest_result)

        assert result.passed is False
        assert len(result.critical_failures) > 0
        assert "net_pnl" in result.critical_failures

    def test_custom_thresholds(self, good_backtest_result):
        """Test gate with custom thresholds."""
        # Set very high thresholds
        thresholds = ProfitabilityThresholds(
            min_profit_factor=5.0,
            min_sharpe_ratio=3.0,
        )
        gate = ProfitabilityGate(thresholds=thresholds)
        result = gate.check_backtest(good_backtest_result)

        # Should fail with strict thresholds
        assert result.passed is False

    def test_strict_mode(self, good_backtest_result):
        """Test strict mode requires all checks to pass."""
        # Modify result to fail a non-critical check
        good_backtest_result.win_rate = 0.35  # Below threshold

        gate = ProfitabilityGate(strict_mode=True)
        result = gate.check_backtest(good_backtest_result)

        # Strict mode should fail
        assert result.passed is False

        # Non-strict mode should pass
        gate_lenient = ProfitabilityGate(strict_mode=False)
        result_lenient = gate_lenient.check_backtest(good_backtest_result)
        assert result_lenient.passed is True  # Only critical checks matter

    def test_format_report(self, good_backtest_result):
        """Test report formatting."""
        gate = ProfitabilityGate()
        result = gate.check_backtest(good_backtest_result)
        report = gate.format_report(result)

        assert "PROFITABILITY GATE REPORT" in report
        assert "PASSED" in report
        assert "profit_factor" in report


# =============================================================================
# Backtest Config Tests
# =============================================================================


class TestBacktestConfig:
    """Tests for BacktestConfig."""

    def test_default_config(self):
        """Test default configuration values."""
        config = BacktestConfig()

        assert config.initial_capital == Decimal("10000")
        assert config.taker_fee_rate == Decimal("0.001")
        assert config.max_daily_trades == 100

    def test_custom_config(self):
        """Test custom configuration values."""
        config = BacktestConfig(
            initial_capital=Decimal("50000"),
            taker_fee_rate=Decimal("0.0005"),
            max_daily_trades=50,
        )

        assert config.initial_capital == Decimal("50000")
        assert config.taker_fee_rate == Decimal("0.0005")
        assert config.max_daily_trades == 50


# =============================================================================
# Backtest Result Tests
# =============================================================================


class TestBacktestResult:
    """Tests for BacktestResult."""

    def test_return_pct(self):
        """Test return percentage calculation."""
        result = BacktestResult(
            run_id="test",
            symbol="BTCUSDT",
            interval="1m",
            start_time=datetime(2024, 1, 1),
            end_time=datetime(2024, 1, 31),
            duration=timedelta(days=30),
            initial_capital=Decimal("10000"),
            final_capital=Decimal("11000"),
            peak_capital=Decimal("11000"),
            min_capital=Decimal("10000"),
        )

        assert result.return_pct() == 10.0

    def test_annualized_return(self):
        """Test annualized return calculation."""
        result = BacktestResult(
            run_id="test",
            symbol="BTCUSDT",
            interval="1m",
            start_time=datetime(2024, 1, 1),
            end_time=datetime(2024, 12, 31),
            duration=timedelta(days=365),
            initial_capital=Decimal("10000"),
            final_capital=Decimal("12000"),
            peak_capital=Decimal("12000"),
            min_capital=Decimal("10000"),
        )

        # 20% annual return
        assert result.annualized_return() == pytest.approx(20.0, rel=0.01)
