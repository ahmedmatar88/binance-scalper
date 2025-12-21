"""Tests for execution module."""

from decimal import Decimal
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scalper.accounting.fee_model import FeeModel
from scalper.accounting.pnl_tracker import PnLTracker
from scalper.domain.entities import Fill, Order, OrderIntent, OrderSide, OrderStatus, OrderType, Position
from scalper.execution.paper_executor import PaperExecutor
from scalper.execution.position_manager import PositionManager
from scalper.ops.config import ExecutionConfig
from scalper.risk.kill_switch import KillSwitch
from scalper.ops.config import RiskConfig


@pytest.fixture
def fee_model() -> FeeModel:
    """Create test fee model."""
    return FeeModel()


@pytest.fixture
def pnl_tracker(fee_model: FeeModel) -> PnLTracker:
    """Create test P&L tracker."""
    return PnLTracker(fee_model=fee_model)


@pytest.fixture
def execution_config() -> ExecutionConfig:
    """Create test execution config."""
    return ExecutionConfig(
        paper_fill_delay_ms=0,  # No delay for tests
        paper_slippage_bps=2.0,
    )


@pytest.fixture
def risk_config() -> RiskConfig:
    """Create test risk config."""
    return RiskConfig()


@pytest.fixture
def kill_switch(risk_config: RiskConfig) -> KillSwitch:
    """Create test kill switch."""
    return KillSwitch(risk_config=risk_config)


@pytest.fixture
def paper_executor(
    fee_model: FeeModel,
    pnl_tracker: PnLTracker,
    execution_config: ExecutionConfig,
) -> PaperExecutor:
    """Create paper executor."""
    return PaperExecutor(
        fee_model=fee_model,
        pnl_tracker=pnl_tracker,
        config=execution_config,
        initial_capital=Decimal("1000"),
    )


@pytest.fixture
def position_manager(
    pnl_tracker: PnLTracker,
    kill_switch: KillSwitch,
) -> PositionManager:
    """Create position manager."""
    return PositionManager(
        pnl_tracker=pnl_tracker,
        kill_switch=kill_switch,
    )


class TestPaperExecutor:
    """Test PaperExecutor."""

    def test_initialization(self, paper_executor: PaperExecutor) -> None:
        """Test paper executor initialization."""
        assert paper_executor.initial_capital == Decimal("1000")
        assert paper_executor.available_capital == Decimal("1000")
        assert len(paper_executor.positions) == 0

    def test_update_price(self, paper_executor: PaperExecutor) -> None:
        """Test price update."""
        paper_executor.update_price(
            symbol="BTCUSDT",
            bid=Decimal("40000"),
            ask=Decimal("40002"),
        )

        assert "BTCUSDT" in paper_executor.current_prices
        assert paper_executor.current_prices["BTCUSDT"]["bid"] == Decimal("40000")
        assert paper_executor.current_prices["BTCUSDT"]["ask"] == Decimal("40002")

    @pytest.mark.asyncio
    async def test_execute_buy_order(self, paper_executor: PaperExecutor) -> None:
        """Test executing buy order."""
        # Set price
        paper_executor.update_price(
            symbol="BTCUSDT",
            bid=Decimal("40000"),
            ask=Decimal("40002"),
        )

        # Create intent
        intent = OrderIntent(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
            expected_edge_bps=30.0,
            reason="test_buy",
        )

        # Execute
        fill = await paper_executor.execute(intent)

        assert fill is not None
        assert fill.symbol == "BTCUSDT"
        assert fill.side == OrderSide.BUY
        assert fill.quantity == Decimal("0.01")
        assert fill.fee_amount > 0

        # Check capital reduced
        assert paper_executor.available_capital < Decimal("1000")

    @pytest.mark.asyncio
    async def test_execute_sell_order(self, paper_executor: PaperExecutor) -> None:
        """Test executing sell order (after a buy)."""
        # Set price
        paper_executor.update_price(
            symbol="BTCUSDT",
            bid=Decimal("40000"),
            ask=Decimal("40002"),
        )

        # Buy first
        buy_intent = OrderIntent(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
        )
        await paper_executor.execute(buy_intent)

        # Now sell
        sell_intent = OrderIntent(
            symbol="BTCUSDT",
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
        )
        fill = await paper_executor.execute(sell_intent)

        assert fill is not None
        assert fill.side == OrderSide.SELL

    @pytest.mark.asyncio
    async def test_execute_insufficient_capital(
        self, paper_executor: PaperExecutor
    ) -> None:
        """Test order rejection due to insufficient capital."""
        paper_executor.available_capital = Decimal("100")  # Low capital

        paper_executor.update_price(
            symbol="BTCUSDT",
            bid=Decimal("40000"),
            ask=Decimal("40002"),
        )

        # Try to buy more than we can afford
        intent = OrderIntent(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),  # 400 USDT worth
        )

        fill = await paper_executor.execute(intent)
        assert fill is None

    @pytest.mark.asyncio
    async def test_execute_no_price_data(
        self, paper_executor: PaperExecutor
    ) -> None:
        """Test order when no price data available."""
        intent = OrderIntent(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.01"),
        )

        fill = await paper_executor.execute(intent)
        assert fill is None

    def test_get_position(self, paper_executor: PaperExecutor) -> None:
        """Test getting position."""
        # No position initially
        assert paper_executor.get_position("BTCUSDT") is None

    def test_get_equity(self, paper_executor: PaperExecutor) -> None:
        """Test equity calculation."""
        assert paper_executor.get_equity() == Decimal("1000")

    def test_reset(self, paper_executor: PaperExecutor) -> None:
        """Test reset."""
        paper_executor.available_capital = Decimal("500")
        paper_executor.positions["BTCUSDT"] = Position(symbol="BTCUSDT")

        paper_executor.reset()

        assert paper_executor.available_capital == Decimal("1000")
        assert len(paper_executor.positions) == 0

    def test_fill_callback(self, paper_executor: PaperExecutor) -> None:
        """Test fill callback registration."""
        callback = MagicMock()
        paper_executor.register_fill_callback(callback)

        assert callback in paper_executor.fill_callbacks


class TestPositionManager:
    """Test PositionManager."""

    def test_initialization(self, position_manager: PositionManager) -> None:
        """Test position manager initialization."""
        assert len(position_manager.positions) == 0
        assert len(position_manager.trades) == 0

    def test_open_position(self, position_manager: PositionManager) -> None:
        """Test opening a position."""
        position = position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
            strategy_name="test_strategy",
        )

        assert position.symbol == "BTCUSDT"
        assert position.side == OrderSide.BUY
        assert position.quantity == Decimal("0.01")
        assert position.entry_price == Decimal("40000")
        assert position.is_open

    def test_add_to_position(self, position_manager: PositionManager) -> None:
        """Test adding to existing position."""
        # Open initial position
        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )

        # Add more
        position = position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("41000"),
        )

        assert position.quantity == Decimal("0.02")
        # Average entry price: (0.01 * 40000 + 0.01 * 41000) / 0.02 = 40500
        assert position.entry_price == Decimal("40500")

    def test_get_position(self, position_manager: PositionManager) -> None:
        """Test getting position."""
        assert position_manager.get_position("BTCUSDT") is None

        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )

        position = position_manager.get_position("BTCUSDT")
        assert position is not None
        assert position.symbol == "BTCUSDT"

    def test_get_all_positions(self, position_manager: PositionManager) -> None:
        """Test getting all positions."""
        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )
        position_manager.open_position(
            symbol="ETHUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("3000"),
        )

        positions = position_manager.get_all_positions()
        assert len(positions) == 2

    def test_get_total_exposure(self, position_manager: PositionManager) -> None:
        """Test total exposure calculation."""
        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )

        # Update current price
        position_manager.update_position_price("BTCUSDT", Decimal("40000"))

        exposure = position_manager.get_total_exposure()
        assert exposure == Decimal("400")  # 0.01 * 40000

    def test_update_position_price(self, position_manager: PositionManager) -> None:
        """Test updating position price."""
        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )

        # Price goes up
        position = position_manager.update_position_price("BTCUSDT", Decimal("41000"))

        assert position is not None
        assert position.current_price == Decimal("41000")
        assert position.unrealized_pnl > 0

    def test_close_position(self, position_manager: PositionManager) -> None:
        """Test closing a position."""
        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )

        trade = position_manager.close_position(
            symbol="BTCUSDT",
            exit_price=Decimal("41000"),
            reason="take_profit",
        )

        assert trade is not None
        assert trade.symbol == "BTCUSDT"
        assert position_manager.get_position("BTCUSDT") is None
        assert len(position_manager.trades) == 1

    def test_flatten_all(self, position_manager: PositionManager) -> None:
        """Test flatten all positions."""
        position_manager.open_position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
            entry_price=Decimal("40000"),
        )
        position_manager.open_position(
            symbol="ETHUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("3000"),
        )

        symbols = position_manager.flatten_all()
        assert "BTCUSDT" in symbols
        assert "ETHUSDT" in symbols

    def test_get_session_metrics(self, position_manager: PositionManager) -> None:
        """Test session metrics."""
        metrics = position_manager.get_session_metrics()

        assert "total_trades" in metrics
        assert "win_rate" in metrics
        assert "net_pnl" in metrics
