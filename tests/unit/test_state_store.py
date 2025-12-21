"""Unit tests for StateStore."""

import pytest
from datetime import datetime, timedelta
from decimal import Decimal

from src.scalper.ops.state_store import StateStore
from src.scalper.domain.entities import (
    Fill,
    Order,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    RiskState,
    Trade,
)


class TestStateStoreSession:
    """Tests for session management."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_run_001")
        yield store
        store.close()

    def test_start_session(self, store):
        """Test starting a new session."""
        run_id = store.start_session(
            mode="PAPER",
            initial_capital=Decimal("10000"),
            config={"symbol": "BTCUSDT"},
        )

        assert run_id == "test_run_001"

        # Verify session stored
        session = store.get_active_session()
        assert session is not None
        assert session["mode"] == "PAPER"
        assert session["initial_capital"] == "10000"
        assert session["status"] == "active"

    def test_end_session(self, store):
        """Test ending a session."""
        store.start_session(
            mode="PAPER",
            initial_capital=Decimal("10000"),
        )

        store.end_session(
            final_capital=Decimal("10500"),
            status="completed",
        )

        # No active session
        session = store.get_active_session()
        assert session is None

        # Can get last session
        last = store.get_last_session()
        assert last is not None
        assert last["status"] == "completed"
        assert last["final_capital"] == "10500"

    def test_multiple_sessions(self, tmp_path):
        """Test multiple sessions."""
        store1 = StateStore(db_path=tmp_path / "test.db", run_id="run_001")
        store1.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        store1.end_session(final_capital=Decimal("10100"), status="completed")
        store1.close()

        store2 = StateStore(db_path=tmp_path / "test.db", run_id="run_002")
        store2.start_session(mode="PAPER", initial_capital=Decimal("10100"))

        # Should have new active session
        session = store2.get_active_session()
        assert session["run_id"] == "run_002"
        store2.close()


class TestStateStoreOrders:
    """Tests for order management."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store with session."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_orders")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    @pytest.fixture
    def sample_order(self):
        """Create sample order."""
        return Order(
            order_id="ORD001",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.1"),
            status=OrderStatus.NEW,
        )

    def test_save_order(self, store, sample_order):
        """Test saving an order."""
        store.save_order(sample_order)

        saved = store.get_order("ORD001")
        assert saved is not None
        assert saved["symbol"] == "BTCUSDT"
        assert saved["side"] == "BUY"
        assert saved["quantity"] == "0.1"
        assert saved["status"] == "NEW"

    def test_update_order_status(self, store, sample_order):
        """Test updating order status."""
        store.save_order(sample_order)

        store.update_order_status("ORD001", "FILLED")

        saved = store.get_order("ORD001")
        assert saved["status"] == "FILLED"

    def test_get_open_orders(self, store):
        """Test getting open orders."""
        # Create orders with different statuses
        for i, status in enumerate(["NEW", "FILLED", "PARTIALLY_FILLED", "CANCELED"]):
            order = Order(
                order_id=f"ORD{i:03d}",
                symbol="BTCUSDT",
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Decimal("0.1"),
                price=Decimal("50000"),
                status=OrderStatus[status] if hasattr(OrderStatus, status) else OrderStatus.NEW,
            )
            store.save_order(order)
            # Manually update status since we need different statuses
            store.update_order_status(f"ORD{i:03d}", status)

        open_orders = store.get_open_orders()
        # NEW and PARTIALLY_FILLED are open
        assert len(open_orders) == 2

    def test_get_open_orders_by_symbol(self, store, sample_order):
        """Test filtering open orders by symbol."""
        store.save_order(sample_order)

        # Different symbol
        order2 = Order(
            order_id="ORD002",
            symbol="ETHUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1.0"),
            status=OrderStatus.NEW,
        )
        store.save_order(order2)

        btc_orders = store.get_open_orders(symbol="BTCUSDT")
        assert len(btc_orders) == 1
        assert btc_orders[0]["symbol"] == "BTCUSDT"


class TestStateStorePositions:
    """Tests for position management."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store with session."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_positions")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    @pytest.fixture
    def sample_position(self):
        """Create sample position."""
        return Position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("50000"),
            current_price=Decimal("50100"),
            entry_time=datetime.utcnow(),
        )

    def test_save_position(self, store, sample_position):
        """Test saving a position."""
        position_id = store.save_position(sample_position)

        assert position_id is not None
        assert position_id > 0

        positions = store.get_open_positions()
        assert len(positions) == 1
        assert positions[0]["symbol"] == "BTCUSDT"
        assert positions[0]["is_open"] == 1

    def test_close_position(self, store, sample_position):
        """Test closing a position."""
        position_id = store.save_position(sample_position)

        store.close_position(
            position_id=position_id,
            exit_price=Decimal("50200"),
            exit_fee=Decimal("0.5"),
            realized_pnl=Decimal("20"),
        )

        # No open positions
        open_positions = store.get_open_positions()
        assert len(open_positions) == 0

    def test_get_open_positions_by_symbol(self, store, sample_position):
        """Test filtering positions by symbol."""
        store.save_position(sample_position)

        # Add different symbol
        eth_position = Position(
            symbol="ETHUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("1.0"),
            entry_price=Decimal("3000"),
            current_price=Decimal("3010"),
            entry_time=datetime.utcnow(),
        )
        store.save_position(eth_position)

        btc_positions = store.get_open_positions(symbol="BTCUSDT")
        assert len(btc_positions) == 1
        assert btc_positions[0]["symbol"] == "BTCUSDT"


class TestStateStoreTrades:
    """Tests for trade management."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store with session."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_trades")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    @pytest.fixture
    def sample_trade(self):
        """Create sample trade."""
        return Trade(
            trade_id="TRD001",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("50000"),
            exit_price=Decimal("50200"),
            entry_time=datetime.utcnow() - timedelta(minutes=5),
            exit_time=datetime.utcnow(),
            gross_pnl=Decimal("20"),
            net_pnl=Decimal("19"),
            fees_paid=Decimal("1"),
        )

    def test_save_trade(self, store, sample_trade):
        """Test saving a trade."""
        store.save_trade(sample_trade)

        trades = store.get_trades()
        assert len(trades) == 1
        assert trades[0]["trade_id"] == "TRD001"
        assert trades[0]["net_pnl"] == "19"

    def test_get_session_trades(self, store, sample_trade):
        """Test getting all trades for session."""
        store.save_trade(sample_trade)

        # Add another trade
        trade2 = Trade(
            trade_id="TRD002",
            symbol="BTCUSDT",
            side=OrderSide.SELL,
            quantity=Decimal("0.1"),
            entry_price=Decimal("50300"),
            exit_price=Decimal("50100"),
            entry_time=datetime.utcnow() - timedelta(minutes=2),
            exit_time=datetime.utcnow(),
            gross_pnl=Decimal("-20"),
            net_pnl=Decimal("-21"),
            fees_paid=Decimal("1"),
        )
        store.save_trade(trade2)

        trades = store.get_session_trades()
        assert len(trades) == 2


class TestStateStoreRiskState:
    """Tests for risk state management."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store with session."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_risk")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    def test_save_risk_state(self, store):
        """Test saving risk state."""
        risk_state = RiskState(run_id="test_risk")
        risk_state.daily_pnl = Decimal("100")
        risk_state.daily_trades = 5
        risk_state.consecutive_losses = 1

        store.save_risk_state(risk_state)

        saved = store.get_latest_risk_state()
        assert saved is not None
        assert saved["daily_pnl"] == "100"
        assert saved["daily_trades"] == 5
        assert saved["consecutive_losses"] == 1

    def test_multiple_risk_states(self, store):
        """Test saving multiple risk state snapshots."""
        for i in range(3):
            risk_state = RiskState(run_id="test_risk")
            risk_state.daily_pnl = Decimal(str(100 * (i + 1)))
            risk_state.daily_trades = i + 1
            store.save_risk_state(risk_state)

        # Should get latest
        latest = store.get_latest_risk_state()
        assert latest["daily_pnl"] == "300"
        assert latest["daily_trades"] == 3


class TestStateStoreStats:
    """Tests for session statistics."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store with trades."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_stats")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))

        # Add some trades
        trades = [
            Trade(
                trade_id="TRD001",
                symbol="BTCUSDT",
                side=OrderSide.BUY,
                quantity=Decimal("0.1"),
                entry_price=Decimal("50000"),
                exit_price=Decimal("50200"),
                entry_time=datetime.utcnow(),
                exit_time=datetime.utcnow(),
                gross_pnl=Decimal("20"),
                net_pnl=Decimal("19"),
                fees_paid=Decimal("1"),
            ),
            Trade(
                trade_id="TRD002",
                symbol="BTCUSDT",
                side=OrderSide.BUY,
                quantity=Decimal("0.1"),
                entry_price=Decimal("50000"),
                exit_price=Decimal("49800"),
                entry_time=datetime.utcnow(),
                exit_time=datetime.utcnow(),
                gross_pnl=Decimal("-20"),
                net_pnl=Decimal("-21"),
                fees_paid=Decimal("1"),
            ),
            Trade(
                trade_id="TRD003",
                symbol="BTCUSDT",
                side=OrderSide.BUY,
                quantity=Decimal("0.1"),
                entry_price=Decimal("50000"),
                exit_price=Decimal("50100"),
                entry_time=datetime.utcnow(),
                exit_time=datetime.utcnow(),
                gross_pnl=Decimal("10"),
                net_pnl=Decimal("9"),
                fees_paid=Decimal("1"),
            ),
        ]

        for trade in trades:
            store.save_trade(trade)

        yield store
        store.close()

    def test_session_stats(self, store):
        """Test getting session statistics."""
        stats = store.get_session_stats()

        assert stats["total_trades"] == 3
        assert stats["winning_trades"] == 2
        assert stats["losing_trades"] == 1
        assert stats["net_pnl"] == pytest.approx(7.0)  # 19 - 21 + 9
        assert stats["total_fees"] == pytest.approx(3.0)
        assert stats["win_rate"] == pytest.approx(0.667, rel=0.01)


class TestStateStoreAuditLog:
    """Tests for audit logging."""

    @pytest.fixture
    def store(self, tmp_path):
        """Create temporary state store with session."""
        store = StateStore(db_path=tmp_path / "test.db", run_id="test_audit")
        store.start_session(mode="PAPER", initial_capital=Decimal("10000"))
        yield store
        store.close()

    def test_audit_log_created(self, store):
        """Test that audit log entries are created."""
        # Save an order (should create audit entry)
        order = Order(
            order_id="ORD001",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.1"),
            status=OrderStatus.NEW,
        )
        store.save_order(order)

        # Get audit log
        log = store.get_audit_log()
        assert len(log) >= 1

        # Should have ORDER_SAVE entry
        order_entries = [e for e in log if "ORDER" in e["event_type"]]
        assert len(order_entries) >= 1

    def test_filter_audit_log(self, store):
        """Test filtering audit log by event type."""
        # Create various entries
        order = Order(
            order_id="ORD001",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.1"),
            status=OrderStatus.NEW,
        )
        store.save_order(order)

        position = Position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.1"),
            entry_price=Decimal("50000"),
            current_price=Decimal("50000"),
            entry_time=datetime.utcnow(),
        )
        store.save_position(position)

        # Filter for ORDER events
        order_log = store.get_audit_log(event_type="ORDER")
        assert all("ORDER" in e["event_type"] for e in order_log)

        # Filter for POSITION events
        position_log = store.get_audit_log(event_type="POSITION")
        assert all("POSITION" in e["event_type"] for e in position_log)
