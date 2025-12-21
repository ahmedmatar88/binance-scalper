"""Unit tests for reconciliation module."""

import pytest
from datetime import datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

from src.scalper.ops.state_store import StateStore
from src.scalper.ops.reconciliation import (
    ReconciliationResult,
    StateReconciler,
    reconcile_on_startup,
)


class TestReconciliationResult:
    """Tests for ReconciliationResult dataclass."""

    def test_default_values(self):
        """Test default values."""
        result = ReconciliationResult(success=True)

        assert result.success is True
        assert result.orders_reconciled == 0
        assert result.positions_reconciled == 0
        assert result.positions_closed == 0
        assert result.balance_verified is False
        assert result.discrepancies == []
        assert result.warnings == []
        assert result.actions_taken == []

    def test_with_values(self):
        """Test with custom values."""
        result = ReconciliationResult(
            success=True,
            orders_reconciled=5,
            positions_reconciled=2,
            discrepancies=["test discrepancy"],
        )

        assert result.orders_reconciled == 5
        assert result.positions_reconciled == 2
        assert len(result.discrepancies) == 1


class TestStateReconciler:
    """Tests for StateReconciler class."""

    @pytest.fixture
    def mock_state_store(self, tmp_path):
        """Create mock state store."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_reconcile")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    @pytest.fixture
    def mock_rest_client(self):
        """Create mock REST client."""
        client = AsyncMock()

        # Mock account info
        client.get_account.return_value = {
            "canTrade": True,
            "balances": [
                {"asset": "USDT", "free": "10000.00", "locked": "0.00"},
                {"asset": "BTC", "free": "0.5", "locked": "0.0"},
            ],
        }

        # Mock ticker
        client.get_ticker_price.return_value = {"price": "50000.00"}

        # Mock asset balance
        client.get_asset_balance.return_value = {"free": "0.5", "locked": "0.0"}

        # Mock order query
        client.get_order.return_value = {"status": "FILLED", "orderId": "123"}

        return client

    @pytest.mark.asyncio
    async def test_reconcile_empty_state(self, mock_state_store, mock_rest_client):
        """Test reconciliation with no open orders/positions."""
        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,
            verify_balance=True,
        )

        assert result.success is True
        assert result.balance_verified is True
        assert result.orders_reconciled == 0
        assert result.positions_reconciled == 0

    @pytest.mark.asyncio
    async def test_reconcile_with_open_orders(self, mock_state_store, mock_rest_client):
        """Test reconciliation with open orders."""
        from src.scalper.domain.entities import Order, OrderSide, OrderStatus, OrderType

        # Create open order
        order = Order(
            order_id="TEST_ORD_001",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("0.1"),
            price=Decimal("45000"),
            status=OrderStatus.NEW,
        )
        mock_state_store.save_order(order)

        # Mock exchange returning FILLED status
        mock_rest_client.get_order.return_value = {
            "status": "FILLED",
            "orderId": "TEST_ORD_001",
        }

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,
            verify_balance=True,
        )

        assert result.success is True
        assert result.orders_reconciled == 1
        # Should have a discrepancy (status mismatch)
        assert len(result.discrepancies) >= 1

    @pytest.mark.asyncio
    async def test_reconcile_order_not_found(self, mock_state_store, mock_rest_client):
        """Test reconciliation when order not found on exchange."""
        from src.scalper.domain.entities import Order, OrderSide, OrderStatus, OrderType

        # Create open order
        order = Order(
            order_id="MISSING_ORD",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("0.1"),
            price=Decimal("45000"),
            status=OrderStatus.NEW,
        )
        mock_state_store.save_order(order)

        # Mock exchange returning None (order not found)
        mock_rest_client.get_order.return_value = None

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,
            verify_balance=False,
        )

        assert result.success is True
        # Should have discrepancy for missing order
        missing_disc = [d for d in result.discrepancies if "not found" in d.lower()]
        assert len(missing_disc) >= 1

    @pytest.mark.asyncio
    async def test_reconcile_stale_position(self, mock_state_store, mock_rest_client):
        """Test reconciliation with stale position detection."""
        from src.scalper.domain.entities import OrderSide, Position

        # Create stale position (older than max age)
        stale_position = Position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("50000"),
            current_price=Decimal("50000"),
            entry_time=datetime.utcnow() - timedelta(hours=48),  # 48 hours old
        )
        mock_state_store.save_position(stale_position)

        reconciler = StateReconciler(
            mock_state_store,
            mock_rest_client,
            max_position_age_hours=24.0,  # 24 hour limit
        )

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,  # Don't close, just detect
            verify_balance=False,
        )

        assert result.success is True
        assert result.positions_reconciled == 1
        # Should have stale position warning
        stale_disc = [d for d in result.discrepancies if "stale" in d.lower()]
        assert len(stale_disc) >= 1

    @pytest.mark.asyncio
    async def test_balance_verification_failure(self, mock_state_store, mock_rest_client):
        """Test balance verification when account cannot trade."""
        mock_rest_client.get_account.return_value = {
            "canTrade": False,
            "balances": [],
        }

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,
            verify_balance=True,
        )

        assert result.success is True
        assert result.balance_verified is False
        # Should have cannot trade discrepancy
        assert any("cannot trade" in d.lower() for d in result.discrepancies)

    @pytest.mark.asyncio
    async def test_recover_session(self, mock_state_store, mock_rest_client):
        """Test session recovery."""
        # End current session
        mock_state_store.end_session(Decimal("10000"), "completed")

        # Start new session
        old_run_id = mock_state_store.run_id
        mock_state_store.run_id = "new_session"
        mock_state_store.start_session(mode="PAPER", initial_capital=Decimal("10000"))

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        # Try to recover old session
        recovered = await reconciler.recover_session(old_run_id)

        assert recovered is not None
        assert recovered["run_id"] == old_run_id


class TestReconcileOnStartup:
    """Tests for reconcile_on_startup convenience function."""

    @pytest.mark.asyncio
    async def test_convenience_function(self, tmp_path):
        """Test the convenience function."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_startup")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))

        mock_client = AsyncMock()
        mock_client.get_account.return_value = {
            "canTrade": True,
            "balances": [{"asset": "USDT", "free": "10000", "locked": "0"}],
        }

        result = await reconcile_on_startup(
            state_store=store,
            rest_client=mock_client,
            symbols=["BTCUSDT"],
            close_stale=False,
        )

        assert result.success is True
        store.close()


class TestReconcilerEdgeCases:
    """Edge case tests for reconciler."""

    @pytest.fixture
    def mock_state_store(self, tmp_path):
        """Create mock state store."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_edge")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    @pytest.fixture
    def mock_rest_client(self):
        """Create mock REST client."""
        return AsyncMock()

    @pytest.mark.asyncio
    async def test_reconcile_api_error(self, mock_state_store, mock_rest_client):
        """Test reconciliation when API returns error."""
        mock_rest_client.get_account.side_effect = Exception("API Error")

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,
            verify_balance=True,
        )

        # Should handle error gracefully
        assert result.success is False
        assert len(result.discrepancies) >= 1

    @pytest.mark.asyncio
    async def test_reconcile_multiple_symbols(self, mock_state_store, mock_rest_client):
        """Test reconciliation with multiple symbols."""
        mock_rest_client.get_account.return_value = {
            "canTrade": True,
            "balances": [
                {"asset": "USDT", "free": "10000", "locked": "0"},
                {"asset": "BTC", "free": "0.5", "locked": "0"},
                {"asset": "ETH", "free": "5.0", "locked": "0"},
            ],
        }

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT", "ETHUSDT"],
            close_stale_positions=False,
            verify_balance=True,
        )

        assert result.success is True
        assert result.balance_verified is True

    @pytest.mark.asyncio
    async def test_active_session_warning(self, mock_state_store, mock_rest_client):
        """Test warning when active session found."""
        # Create second store instance (simulates restart)
        mock_rest_client.get_account.return_value = {
            "canTrade": True,
            "balances": [{"asset": "USDT", "free": "10000", "locked": "0"}],
        }

        reconciler = StateReconciler(mock_state_store, mock_rest_client)

        result = await reconciler.reconcile(
            symbols=["BTCUSDT"],
            close_stale_positions=False,
            verify_balance=True,
        )

        # Should complete successfully even with active session
        assert result.success is True
