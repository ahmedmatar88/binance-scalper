"""Tests for risk checker."""

from decimal import Decimal

import pytest

from scalper.accounting.fee_model import FeeModel
from scalper.domain.entities import OrderIntent, OrderSide, Position, RiskState
from scalper.ops.config import RiskConfig
from scalper.risk.pre_trade_checks import PreTradeChecker, RiskCheckResult


@pytest.fixture
def risk_config() -> RiskConfig:
    """Create test risk configuration."""
    return RiskConfig(
        max_notional_per_trade=Decimal("200"),
        max_open_positions=2,
        max_position_value_total=Decimal("400"),
        max_daily_trades=60,
        max_daily_loss=Decimal("20"),
        max_consecutive_losses=5,
        max_spread_bps=10.0,
        min_expected_edge_bps=20.0,
    )


@pytest.fixture
def fee_model() -> FeeModel:
    """Create test fee model."""
    return FeeModel()


@pytest.fixture
def checker(risk_config: RiskConfig, fee_model: FeeModel) -> PreTradeChecker:
    """Create pre-trade checker."""
    return PreTradeChecker(risk_config=risk_config, fee_model=fee_model)


@pytest.fixture
def risk_state() -> RiskState:
    """Create clean risk state."""
    return RiskState(run_id="test123")


@pytest.fixture
def order_intent() -> OrderIntent:
    """Create sample order intent."""
    return OrderIntent(
        symbol="BTCUSDT",
        side=OrderSide.BUY,
        order_type="MARKET",
        quantity=Decimal("0.005"),
        expected_edge_bps=50.0,  # Must exceed fees (20) + slippage (~14) + buffer (5)
    )


@pytest.mark.asyncio
class TestPreTradeChecker:
    """Test PreTradeChecker."""

    async def test_valid_order_passes(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test valid order passes all checks."""
        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=5.0,
            current_price=Decimal("40000"),
        )

        assert result.passed
        assert result.reason == "All checks passed"

    async def test_kill_switch_blocks_trading(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test kill switch blocks trading."""
        # Trip kill switch
        risk_state.daily_loss_limit_hit = True

        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=5.0,
            current_price=Decimal("40000"),
        )

        assert not result.passed
        assert "Trading blocked" in result.reason

    async def test_daily_trade_limit_blocks(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test daily trade limit blocks new trades."""
        # Reach daily limit
        risk_state.daily_trades_count = 60

        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=5.0,
            current_price=Decimal("40000"),
        )

        assert not result.passed
        assert "Daily trade limit" in result.reason

    async def test_max_positions_limit(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test max positions limit."""
        # Create 2 open positions (max is 2)
        position1 = Position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.01"),
        )
        position2 = Position(
            symbol="ETHUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
        )

        # Try to open a third position
        order_intent.symbol = "SOLUSDT"

        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[position1, position2],
            current_spread_bps=5.0,
            current_price=Decimal("100"),
        )

        assert not result.passed
        assert "Max positions limit" in result.reason

    async def test_notional_limit(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test notional limit per trade."""
        # Try to trade too large
        order_intent.quantity = Decimal("0.01")  # At $40k, this is $400 (over $200 limit)

        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=5.0,
            current_price=Decimal("40000"),
        )

        assert not result.passed
        assert "Notional" in result.reason

    async def test_spread_filter(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test spread filter rejects wide spreads."""
        # Spread too wide (11 bps > 10 bps max)
        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=11.0,
            current_price=Decimal("40000"),
        )

        assert not result.passed
        assert "Spread too wide" in result.reason

    async def test_edge_requirement(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test minimum edge requirement."""
        # Low expected edge
        order_intent.expected_edge_bps = 10.0  # Too low

        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=5.0,
            current_price=Decimal("40000"),
        )

        # Should fail due to insufficient edge
        assert not result.passed
        assert "Expected edge" in result.reason

    async def test_edge_requirement_passes_with_high_edge(
        self,
        checker: PreTradeChecker,
        order_intent: OrderIntent,
        risk_state: RiskState,
    ) -> None:
        """Test edge requirement passes with sufficient edge."""
        # High expected edge
        order_intent.expected_edge_bps = 100.0  # Plenty of edge

        result = await checker.check_order_intent(
            intent=order_intent,
            risk_state=risk_state,
            open_positions=[],
            current_spread_bps=5.0,
            current_price=Decimal("40000"),
        )

        assert result.passed
        assert result.expected_edge_bps == 100.0
