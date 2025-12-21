"""Tests for strategy module."""

from decimal import Decimal
from datetime import datetime

import pytest

from scalper.accounting.fee_model import FeeModel
from scalper.domain.entities import Fill, OrderSide, Position
from scalper.domain.events import EventType, MarketEvent
from scalper.ops.config import StrategyConfig
from scalper.strategy.base import BaseStrategy, Signal, StrategyState
from scalper.strategy.micro_momentum import MicroMomentumStrategy


@pytest.fixture
def strategy_config() -> StrategyConfig:
    """Create test strategy configuration."""
    return StrategyConfig(
        name="test_momentum",
        symbols=["BTCUSDT"],
        momentum_period=20,
        momentum_threshold=0.0002,
        volume_spike_threshold=1.5,
        ema_fast_period=10,
        ema_slow_period=30,
        signal_confidence_threshold=0.6,
    )


@pytest.fixture
def fee_model() -> FeeModel:
    """Create test fee model."""
    return FeeModel()


@pytest.fixture
def strategy(strategy_config: StrategyConfig, fee_model: FeeModel) -> MicroMomentumStrategy:
    """Create micro momentum strategy."""
    return MicroMomentumStrategy(
        symbol="BTCUSDT",
        config=strategy_config,
        fee_model=fee_model,
        max_notional=Decimal("200"),
    )


class TestSignal:
    """Test Signal dataclass."""

    def test_signal_is_valid(self) -> None:
        """Test valid signal."""
        signal = Signal(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            strength=0.7,
            expected_move_bps=50.0,
            reason="test_signal",
        )
        assert signal.is_valid

    def test_signal_invalid_strength(self) -> None:
        """Test signal with invalid strength."""
        signal = Signal(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            strength=0.0,  # Invalid
            expected_move_bps=50.0,
            reason="test_signal",
        )
        assert not signal.is_valid

    def test_signal_invalid_edge(self) -> None:
        """Test signal with invalid expected move."""
        signal = Signal(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            strength=0.7,
            expected_move_bps=0.0,  # Invalid
            reason="test_signal",
        )
        assert not signal.is_valid


class TestStrategyState:
    """Test StrategyState dataclass."""

    def test_add_price(self) -> None:
        """Test adding price to history."""
        state = StrategyState()

        for i in range(10):
            state.add_price(
                price=40000 + i,
                volume=100.0,
                timestamp=datetime.utcnow(),
            )

        assert len(state.prices) == 10
        assert len(state.volumes) == 10
        assert state.last_update is not None

    def test_add_price_max_history(self) -> None:
        """Test price history is limited."""
        state = StrategyState()

        for i in range(600):
            state.add_price(
                price=40000 + i,
                volume=100.0,
                timestamp=datetime.utcnow(),
                max_history=500,
            )

        assert len(state.prices) == 500


class TestMicroMomentumStrategy:
    """Test MicroMomentumStrategy."""

    def test_initialization(self, strategy: MicroMomentumStrategy) -> None:
        """Test strategy initialization."""
        assert strategy.symbol == "BTCUSDT"
        assert strategy.name == "micro_momentum"
        assert strategy.is_active

    def test_activate_deactivate(self, strategy: MicroMomentumStrategy) -> None:
        """Test strategy activation."""
        assert strategy.is_active

        strategy.deactivate()
        assert not strategy.is_active

        strategy.activate()
        assert strategy.is_active

    def test_update_order_book(self, strategy: MicroMomentumStrategy) -> None:
        """Test order book update."""
        strategy.update_order_book(
            best_bid=Decimal("40000"),
            best_ask=Decimal("40002"),
            bid_volume=Decimal("1.0"),
            ask_volume=Decimal("0.5"),
        )

        assert strategy.state.best_bid == Decimal("40000")
        assert strategy.state.best_ask == Decimal("40002")
        assert strategy.state.spread_bps > 0

    def test_get_mid_price(self, strategy: MicroMomentumStrategy) -> None:
        """Test mid price calculation."""
        strategy.update_order_book(
            best_bid=Decimal("40000"),
            best_ask=Decimal("40002"),
        )

        mid = strategy.get_mid_price()
        assert mid == Decimal("40001")

    def test_calculate_quantity(self, strategy: MicroMomentumStrategy) -> None:
        """Test quantity calculation."""
        quantity = strategy.calculate_quantity(
            price=Decimal("40000"),
            available_capital=Decimal("200"),
        )

        # 200 / 40000 = 0.005
        assert quantity == Decimal("0.00500000")

    def test_calculate_quantity_respects_max_notional(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test quantity respects max notional."""
        quantity = strategy.calculate_quantity(
            price=Decimal("40000"),
            available_capital=Decimal("1000"),  # More than max
        )

        # Should use max_notional (200) / 40000 = 0.005
        assert quantity == Decimal("0.00500000")

    @pytest.mark.asyncio
    async def test_on_market_event_not_enough_history(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test that strategy needs enough price history."""
        event = MarketEvent(
            event_type=EventType.MARKET_TICK,
            symbol="BTCUSDT",
            bid_price=Decimal("40000"),
            ask_price=Decimal("40002"),
            bid_quantity=Decimal("1.0"),
            ask_quantity=Decimal("0.5"),
        )

        # Without enough history, should return None
        intent = await strategy.on_market_event(event)
        assert intent is None

    @pytest.mark.asyncio
    async def test_on_market_event_wrong_symbol(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test strategy ignores wrong symbol."""
        event = MarketEvent(
            event_type=EventType.MARKET_TICK,
            symbol="ETHUSDT",  # Wrong symbol
            bid_price=Decimal("3000"),
            ask_price=Decimal("3001"),
        )

        intent = await strategy.on_market_event(event)
        assert intent is None

    @pytest.mark.asyncio
    async def test_on_market_event_inactive(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test inactive strategy returns None."""
        strategy.deactivate()

        event = MarketEvent(
            event_type=EventType.MARKET_TICK,
            symbol="BTCUSDT",
            bid_price=Decimal("40000"),
            ask_price=Decimal("40002"),
        )

        intent = await strategy.on_market_event(event)
        assert intent is None

    def test_calculate_expected_edge(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test edge calculation."""
        signal = Signal(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            strength=0.8,
            expected_move_bps=50.0,
            reason="test",
        )

        edge = strategy.calculate_expected_edge(signal, spread_bps=5.0)

        # Edge = (expected_move * strength) - fees - slippage
        # = (50 * 0.8) - 20 - ~7 = ~13 bps
        assert edge > 0

    @pytest.mark.asyncio
    async def test_on_fill_entry(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test on_fill for entry."""
        fill = Fill(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            price=Decimal("40000"),
            quantity=Decimal("0.005"),
            quote_quantity=Decimal("200"),
            fee_amount=Decimal("0.000005"),
            fee_asset="BTC",
        )

        position = Position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.005"),
            entry_price=Decimal("40000"),
        )

        intent = await strategy.on_fill(fill, position)

        # Entry fill shouldn't generate exit
        assert intent is None
        assert strategy.current_position == position

    def test_create_order_intent(
        self, strategy: MicroMomentumStrategy
    ) -> None:
        """Test order intent creation."""
        intent = strategy.create_order_intent(
            side=OrderSide.BUY,
            quantity=Decimal("0.005"),
            expected_edge_bps=30.0,
            reason="bullish_momentum",
        )

        assert intent.symbol == "BTCUSDT"
        assert intent.side == OrderSide.BUY
        assert intent.quantity == Decimal("0.005")
        assert intent.expected_edge_bps == 30.0
        assert intent.metadata.get("strategy") == "micro_momentum"

    def test_reset_state(self, strategy: MicroMomentumStrategy) -> None:
        """Test state reset."""
        # Add some state
        strategy.state.add_price(40000, 100, datetime.utcnow())
        strategy.state.momentum = 0.01

        # Reset
        strategy.reset_state()

        assert len(strategy.state.prices) == 0
        assert strategy.state.momentum == 0.0
