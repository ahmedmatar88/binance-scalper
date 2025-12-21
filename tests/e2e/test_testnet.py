"""
End-to-end tests against Binance Testnet.

These tests require:
1. Valid testnet API credentials set as environment variables:
   - BINANCE_TESTNET_API_KEY
   - BINANCE_TESTNET_API_SECRET
2. Network access to testnet.binance.vision

Run with: pytest tests/e2e/test_testnet.py -v --testnet

Note: These tests place real orders on testnet (fake money).
"""

import asyncio
import os
from datetime import datetime
from decimal import Decimal

import pytest

# Skip all tests if credentials not available
pytestmark = pytest.mark.skipif(
    not os.environ.get("BINANCE_TESTNET_API_KEY"),
    reason="Testnet API credentials not configured"
)


class TestnetConfig:
    """Configuration for testnet testing."""

    API_KEY = os.environ.get("BINANCE_TESTNET_API_KEY", "")
    API_SECRET = os.environ.get("BINANCE_TESTNET_API_SECRET", "")
    REST_URL = "https://testnet.binance.vision"
    WS_URL = "wss://testnet.binance.vision/ws"
    TEST_SYMBOL = "BTCUSDT"
    TEST_QUANTITY = Decimal("0.001")  # Small quantity for testing


@pytest.fixture
def event_loop():
    """Create event loop for async tests."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
async def rest_client():
    """Create REST client for testnet."""
    from src.scalper.exchange.binance_rest import BinanceRestClient
    from src.scalper.ops.config import TradingMode

    client = BinanceRestClient(
        api_key=TestnetConfig.API_KEY,
        api_secret=TestnetConfig.API_SECRET,
        mode=TradingMode.TESTNET,
    )
    yield client
    await client.close()


@pytest.fixture
async def state_store(tmp_path):
    """Create temporary state store."""
    from src.scalper.ops.state_store import StateStore

    store = StateStore(db_path=tmp_path / "test_state.db", run_id="e2e_test")
    yield store
    store.close()


class TestConnectivity:
    """Test basic connectivity to testnet."""

    @pytest.mark.asyncio
    async def test_ping(self, rest_client):
        """Test ping to testnet."""
        result = await rest_client.ping()
        assert result is True

    @pytest.mark.asyncio
    async def test_server_time(self, rest_client):
        """Test getting server time."""
        result = await rest_client.get_server_time()
        assert "serverTime" in result
        assert result["serverTime"] > 0

    @pytest.mark.asyncio
    async def test_exchange_info(self, rest_client):
        """Test getting exchange info."""
        result = await rest_client.get_exchange_info()
        assert "symbols" in result
        assert len(result["symbols"]) > 0

        # Check our test symbol exists
        symbols = [s["symbol"] for s in result["symbols"]]
        assert TestnetConfig.TEST_SYMBOL in symbols


class TestAccountOperations:
    """Test account-related operations."""

    @pytest.mark.asyncio
    async def test_get_account(self, rest_client):
        """Test getting account info."""
        result = await rest_client.get_account()
        assert result is not None
        assert "balances" in result
        assert "canTrade" in result

    @pytest.mark.asyncio
    async def test_get_balances(self, rest_client):
        """Test getting account balances."""
        result = await rest_client.get_account()
        balances = result.get("balances", [])

        # Should have some balances
        assert len(balances) > 0

        # Find USDT balance
        usdt = next((b for b in balances if b["asset"] == "USDT"), None)
        assert usdt is not None
        assert "free" in usdt
        assert "locked" in usdt

    @pytest.mark.asyncio
    async def test_get_asset_balance(self, rest_client):
        """Test getting specific asset balance."""
        result = await rest_client.get_asset_balance("USDT")
        assert result is not None
        assert "free" in result
        assert "locked" in result


class TestMarketData:
    """Test market data operations."""

    @pytest.mark.asyncio
    async def test_get_ticker_price(self, rest_client):
        """Test getting ticker price."""
        result = await rest_client.get_ticker_price(TestnetConfig.TEST_SYMBOL)
        assert result is not None
        assert "price" in result
        assert float(result["price"]) > 0

    @pytest.mark.asyncio
    async def test_get_order_book(self, rest_client):
        """Test getting order book."""
        result = await rest_client.get_order_book(TestnetConfig.TEST_SYMBOL, limit=5)
        assert result is not None
        assert "bids" in result
        assert "asks" in result
        assert len(result["bids"]) > 0
        assert len(result["asks"]) > 0

    @pytest.mark.asyncio
    async def test_get_klines(self, rest_client):
        """Test getting klines."""
        result = await rest_client.get_klines(
            symbol=TestnetConfig.TEST_SYMBOL,
            interval="1m",
            limit=10,
        )
        assert result is not None
        assert len(result) == 10

        # Check kline structure
        kline = result[0]
        assert len(kline) >= 12  # Standard kline has 12 elements


class TestOrderOperations:
    """Test order placement and management."""

    @pytest.mark.asyncio
    async def test_place_and_cancel_limit_order(self, rest_client):
        """Test placing and canceling a limit order."""
        # Get current price
        ticker = await rest_client.get_ticker_price(TestnetConfig.TEST_SYMBOL)
        current_price = Decimal(ticker["price"])

        # Place limit order far from current price (won't fill)
        limit_price = current_price * Decimal("0.5")  # 50% below

        order = await rest_client.place_order(
            symbol=TestnetConfig.TEST_SYMBOL,
            side="BUY",
            order_type="LIMIT",
            quantity=TestnetConfig.TEST_QUANTITY,
            price=limit_price,
            time_in_force="GTC",
        )

        assert order is not None
        assert order.get("status") in ["NEW", "PENDING"]
        order_id = order["orderId"]

        # Cancel the order
        cancel_result = await rest_client.cancel_order(
            symbol=TestnetConfig.TEST_SYMBOL,
            order_id=order_id,
        )

        assert cancel_result is not None
        assert cancel_result.get("status") == "CANCELED"

    @pytest.mark.asyncio
    async def test_get_open_orders(self, rest_client):
        """Test getting open orders."""
        result = await rest_client.get_open_orders(TestnetConfig.TEST_SYMBOL)
        assert result is not None
        assert isinstance(result, list)

    @pytest.mark.asyncio
    async def test_get_order_history(self, rest_client):
        """Test getting order history."""
        result = await rest_client.get_all_orders(
            symbol=TestnetConfig.TEST_SYMBOL,
            limit=10,
        )
        assert result is not None
        assert isinstance(result, list)


class TestMarketOrderFlow:
    """Test full market order flow."""

    @pytest.mark.asyncio
    async def test_market_buy_and_sell(self, rest_client):
        """Test market buy followed by market sell."""
        symbol = TestnetConfig.TEST_SYMBOL
        quantity = TestnetConfig.TEST_QUANTITY

        # Check we have enough balance
        account = await rest_client.get_account()
        usdt = next((b for b in account["balances"] if b["asset"] == "USDT"), None)
        assert usdt is not None
        free_usdt = Decimal(usdt["free"])

        ticker = await rest_client.get_ticker_price(symbol)
        price = Decimal(ticker["price"])
        required = quantity * price * Decimal("1.1")  # 10% buffer

        if free_usdt < required:
            pytest.skip(f"Insufficient USDT balance: {free_usdt} < {required}")

        # Place market buy
        buy_order = await rest_client.place_order(
            symbol=symbol,
            side="BUY",
            order_type="MARKET",
            quantity=quantity,
        )

        assert buy_order is not None
        assert buy_order.get("status") == "FILLED"
        buy_price = Decimal(buy_order.get("fills", [{}])[0].get("price", "0"))

        # Wait a moment
        await asyncio.sleep(1)

        # Place market sell
        sell_order = await rest_client.place_order(
            symbol=symbol,
            side="SELL",
            order_type="MARKET",
            quantity=quantity,
        )

        assert sell_order is not None
        assert sell_order.get("status") == "FILLED"
        sell_price = Decimal(sell_order.get("fills", [{}])[0].get("price", "0"))

        # Log the round trip
        pnl = (sell_price - buy_price) * quantity
        print(f"\nRound trip: Buy @ {buy_price}, Sell @ {sell_price}, P&L: {pnl}")


class TestStateStore:
    """Test state store integration."""

    @pytest.mark.asyncio
    async def test_session_lifecycle(self, state_store):
        """Test session start and end."""
        # Start session
        run_id = state_store.start_session(
            mode="TESTNET",
            initial_capital=Decimal("10000"),
            config={"test": True},
        )

        assert run_id is not None

        # Check session exists
        session = state_store.get_active_session()
        assert session is not None
        assert session["run_id"] == run_id
        assert session["status"] == "active"

        # End session
        state_store.end_session(
            final_capital=Decimal("10050"),
            status="completed",
        )

        # Check session ended
        session = state_store.get_active_session()
        assert session is None

    @pytest.mark.asyncio
    async def test_order_persistence(self, state_store):
        """Test order persistence."""
        from src.scalper.domain.entities import Order, OrderSide, OrderStatus, OrderType

        # Create order
        order = Order(
            order_id="TEST123",
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("0.001"),
            status=OrderStatus.NEW,
        )

        # Save order
        state_store.save_order(order)

        # Retrieve order
        saved = state_store.get_order("TEST123")
        assert saved is not None
        assert saved["symbol"] == "BTCUSDT"
        assert saved["quantity"] == "0.001"

        # Update status
        state_store.update_order_status("TEST123", "FILLED")

        # Check update
        updated = state_store.get_order("TEST123")
        assert updated["status"] == "FILLED"

    @pytest.mark.asyncio
    async def test_position_persistence(self, state_store):
        """Test position persistence."""
        from src.scalper.domain.entities import OrderSide, Position

        # Create position
        position = Position(
            symbol="BTCUSDT",
            side=OrderSide.BUY,
            quantity=Decimal("0.001"),
            entry_price=Decimal("50000"),
            current_price=Decimal("50100"),
            entry_time=datetime.utcnow(),
        )

        # Save position
        position_id = state_store.save_position(position)
        assert position_id is not None

        # Get open positions
        open_positions = state_store.get_open_positions()
        assert len(open_positions) >= 1

        # Close position
        state_store.close_position(
            position_id=position_id,
            exit_price=Decimal("50100"),
            exit_fee=Decimal("0.05"),
            realized_pnl=Decimal("0.1"),
        )

        # Check closed
        open_positions = state_store.get_open_positions()
        open_ids = [p["position_id"] for p in open_positions]
        assert position_id not in open_ids


class TestReconciliation:
    """Test reconciliation on restart."""

    @pytest.mark.asyncio
    async def test_reconcile_balances(self, rest_client, state_store):
        """Test balance reconciliation."""
        from src.scalper.ops.reconciliation import StateReconciler

        reconciler = StateReconciler(state_store, rest_client)

        result = await reconciler.reconcile(
            symbols=[TestnetConfig.TEST_SYMBOL],
            close_stale_positions=False,
            verify_balance=True,
        )

        assert result.success is True
        assert result.balance_verified is True

    @pytest.mark.asyncio
    async def test_reconcile_orders(self, rest_client, state_store):
        """Test order reconciliation."""
        from src.scalper.ops.reconciliation import StateReconciler

        reconciler = StateReconciler(state_store, rest_client)

        result = await reconciler.reconcile(
            symbols=[TestnetConfig.TEST_SYMBOL],
            close_stale_positions=False,
            verify_balance=False,
        )

        assert result.success is True
        # Orders reconciled should be 0 if no open orders
        assert result.orders_reconciled >= 0


class TestFullTradingCycle:
    """Test complete trading cycle end-to-end."""

    @pytest.mark.asyncio
    async def test_complete_trading_cycle(self, rest_client, state_store):
        """Test a complete trading cycle: signal -> order -> fill -> position -> close."""
        from src.scalper.domain.entities import (
            Fill,
            Order,
            OrderSide,
            OrderStatus,
            OrderType,
            Position,
            Trade,
        )

        symbol = TestnetConfig.TEST_SYMBOL
        quantity = TestnetConfig.TEST_QUANTITY

        # 1. Start session
        state_store.start_session(
            mode="TESTNET",
            initial_capital=Decimal("10000"),
        )

        # 2. Check balance
        account = await rest_client.get_account()
        usdt = next((b for b in account["balances"] if b["asset"] == "USDT"), None)
        free_usdt = Decimal(usdt["free"])

        ticker = await rest_client.get_ticker_price(symbol)
        price = Decimal(ticker["price"])
        required = quantity * price * Decimal("1.1")

        if free_usdt < required:
            pytest.skip(f"Insufficient balance: {free_usdt} < {required}")

        # 3. Create and place entry order
        entry_order = Order(
            order_id=f"E2E_ENTRY_{datetime.utcnow().timestamp()}",
            symbol=symbol,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=quantity,
            status=OrderStatus.NEW,
        )
        state_store.save_order(entry_order)

        # Place on exchange
        exchange_order = await rest_client.place_order(
            symbol=symbol,
            side="BUY",
            order_type="MARKET",
            quantity=quantity,
        )

        assert exchange_order["status"] == "FILLED"
        entry_price = Decimal(exchange_order["fills"][0]["price"])
        entry_fee = sum(Decimal(f["commission"]) for f in exchange_order["fills"])

        # Update order status
        entry_order.status = OrderStatus.FILLED
        entry_order.avg_fill_price = entry_price
        state_store.save_order(entry_order)

        # 4. Create position
        position = Position(
            symbol=symbol,
            side=OrderSide.BUY,
            quantity=quantity,
            entry_price=entry_price,
            current_price=entry_price,
            entry_time=datetime.utcnow(),
            entry_fee=entry_fee,
        )
        position_id = state_store.save_position(position)

        # 5. Wait and update position
        await asyncio.sleep(2)
        new_ticker = await rest_client.get_ticker_price(symbol)
        position.current_price = Decimal(new_ticker["price"])
        position.unrealized_pnl = (position.current_price - entry_price) * quantity
        state_store.save_position(position)

        # 6. Create and place exit order
        exit_order = Order(
            order_id=f"E2E_EXIT_{datetime.utcnow().timestamp()}",
            symbol=symbol,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=quantity,
            status=OrderStatus.NEW,
        )
        state_store.save_order(exit_order)

        exit_exchange_order = await rest_client.place_order(
            symbol=symbol,
            side="SELL",
            order_type="MARKET",
            quantity=quantity,
        )

        assert exit_exchange_order["status"] == "FILLED"
        exit_price = Decimal(exit_exchange_order["fills"][0]["price"])
        exit_fee = sum(Decimal(f["commission"]) for f in exit_exchange_order["fills"])

        # Update order
        exit_order.status = OrderStatus.FILLED
        exit_order.avg_fill_price = exit_price
        state_store.save_order(exit_order)

        # 7. Close position
        gross_pnl = (exit_price - entry_price) * quantity
        total_fees = entry_fee + exit_fee
        net_pnl = gross_pnl - total_fees

        state_store.close_position(
            position_id=position_id,
            exit_price=exit_price,
            exit_fee=exit_fee,
            realized_pnl=net_pnl,
        )

        # 8. Create trade record
        trade = Trade(
            trade_id=f"E2E_TRADE_{datetime.utcnow().timestamp()}",
            symbol=symbol,
            side=OrderSide.BUY,
            quantity=quantity,
            entry_price=entry_price,
            exit_price=exit_price,
            entry_time=position.entry_time,
            exit_time=datetime.utcnow(),
            gross_pnl=gross_pnl,
            net_pnl=net_pnl,
            fees_paid=total_fees,
        )
        state_store.save_trade(trade)

        # 9. Verify session stats
        stats = state_store.get_session_stats()
        assert stats["total_trades"] >= 1
        assert stats["open_positions"] == 0

        # 10. End session
        state_store.end_session(
            final_capital=Decimal("10000") + net_pnl,
            status="completed",
        )

        print(f"\nComplete trading cycle:")
        print(f"  Entry: {entry_price}")
        print(f"  Exit: {exit_price}")
        print(f"  Gross P&L: {gross_pnl}")
        print(f"  Fees: {total_fees}")
        print(f"  Net P&L: {net_pnl}")
