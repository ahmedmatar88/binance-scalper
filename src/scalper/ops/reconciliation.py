"""State reconciliation on restart."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..domain.entities import OrderSide, OrderStatus, Position
from ..exchange.binance_rest import BinanceRestClient
from .state_store import StateStore


@dataclass
class ReconciliationResult:
    """Result of state reconciliation."""

    success: bool
    orders_reconciled: int = 0
    positions_reconciled: int = 0
    positions_closed: int = 0
    balance_verified: bool = False
    discrepancies: list = None
    warnings: list = None
    actions_taken: list = None

    def __post_init__(self):
        if self.discrepancies is None:
            self.discrepancies = []
        if self.warnings is None:
            self.warnings = []
        if self.actions_taken is None:
            self.actions_taken = []


class StateReconciler:
    """
    Reconciles local state with exchange state on restart.

    Handles:
    - Order status synchronization
    - Position reconciliation
    - Balance verification
    - Stale position cleanup
    """

    def __init__(
        self,
        state_store: StateStore,
        rest_client: BinanceRestClient,
        max_position_age_hours: float = 24.0,
    ) -> None:
        """
        Initialize reconciler.

        Args:
            state_store: State persistence store
            rest_client: Binance REST client
            max_position_age_hours: Max age for stale positions
        """
        self.state_store = state_store
        self.rest_client = rest_client
        self.max_position_age = timedelta(hours=max_position_age_hours)

        logger.info("Initialized StateReconciler")

    async def reconcile(
        self,
        symbols: list[str],
        close_stale_positions: bool = False,
        verify_balance: bool = True,
    ) -> ReconciliationResult:
        """
        Perform full state reconciliation.

        Args:
            symbols: Symbols to reconcile
            close_stale_positions: Whether to close stale positions
            verify_balance: Whether to verify balance with exchange

        Returns:
            ReconciliationResult with details
        """
        result = ReconciliationResult(success=True)

        try:
            # 1. Check for active session
            active_session = self.state_store.get_active_session()
            if active_session:
                logger.warning(
                    "Found active session from previous run",
                    run_id=active_session['run_id'],
                    start_time=active_session['start_time'],
                )
                result.warnings.append(f"Previous session {active_session['run_id']} was not properly closed")

            # 2. Reconcile orders
            orders_result = await self._reconcile_orders(symbols)
            result.orders_reconciled = orders_result['reconciled']
            result.discrepancies.extend(orders_result.get('discrepancies', []))
            result.actions_taken.extend(orders_result.get('actions', []))

            # 3. Reconcile positions
            positions_result = await self._reconcile_positions(symbols, close_stale_positions)
            result.positions_reconciled = positions_result['reconciled']
            result.positions_closed = positions_result.get('closed', 0)
            result.discrepancies.extend(positions_result.get('discrepancies', []))
            result.actions_taken.extend(positions_result.get('actions', []))

            # 4. Verify balances
            if verify_balance:
                balance_result = await self._verify_balances()
                result.balance_verified = balance_result['verified']
                result.discrepancies.extend(balance_result.get('discrepancies', []))

            logger.info(
                "Reconciliation complete",
                orders=result.orders_reconciled,
                positions=result.positions_reconciled,
                discrepancies=len(result.discrepancies),
            )

        except Exception as e:
            logger.error(f"Reconciliation failed: {e}")
            result.success = False
            result.discrepancies.append(f"Reconciliation error: {str(e)}")

        return result

    async def _reconcile_orders(self, symbols: list[str]) -> dict:
        """Reconcile open orders with exchange."""
        reconciled = 0
        discrepancies = []
        actions = []

        # Get local open orders
        local_orders = self.state_store.get_open_orders()

        for order in local_orders:
            symbol = order['symbol']
            order_id = order['order_id']

            try:
                # Query exchange for order status
                exchange_order = await self.rest_client.get_order(
                    symbol=symbol,
                    order_id=order.get('exchange_order_id') or order_id,
                )

                if exchange_order:
                    exchange_status = exchange_order.get('status', 'UNKNOWN')
                    local_status = order['status']

                    if exchange_status != local_status:
                        # Update local status
                        self.state_store.update_order_status(order_id, exchange_status)
                        actions.append(f"Updated order {order_id} status: {local_status} -> {exchange_status}")
                        discrepancies.append(f"Order {order_id} status mismatch: local={local_status}, exchange={exchange_status}")

                    reconciled += 1
                else:
                    # Order not found on exchange - mark as unknown
                    self.state_store.update_order_status(order_id, "UNKNOWN", "Not found on exchange")
                    discrepancies.append(f"Order {order_id} not found on exchange")

            except Exception as e:
                logger.warning(f"Failed to reconcile order {order_id}: {e}")
                discrepancies.append(f"Failed to reconcile order {order_id}: {str(e)}")

        return {
            'reconciled': reconciled,
            'discrepancies': discrepancies,
            'actions': actions,
        }

    async def _reconcile_positions(self, symbols: list[str], close_stale: bool) -> dict:
        """Reconcile positions with exchange balances."""
        reconciled = 0
        closed = 0
        discrepancies = []
        actions = []

        # Get local open positions
        local_positions = self.state_store.get_open_positions()

        for position in local_positions:
            symbol = position['symbol']
            base_asset = symbol.replace('USDT', '').replace('BUSD', '')

            try:
                # Get exchange balance for this asset
                balance = await self.rest_client.get_asset_balance(base_asset)
                exchange_qty = Decimal(str(balance.get('free', '0'))) + Decimal(str(balance.get('locked', '0')))
                local_qty = Decimal(position['quantity'])

                # Check for discrepancy
                if abs(exchange_qty - local_qty) > Decimal("0.00001"):
                    discrepancies.append(
                        f"Position {symbol} quantity mismatch: local={local_qty}, exchange={exchange_qty}"
                    )

                # Check if position is stale
                entry_time = datetime.fromisoformat(position['entry_time'])
                age = datetime.utcnow() - entry_time

                if age > self.max_position_age:
                    if close_stale:
                        # Close stale position
                        await self._close_stale_position(position)
                        closed += 1
                        actions.append(f"Closed stale position {symbol} (age: {age})")
                    else:
                        discrepancies.append(f"Stale position {symbol} (age: {age})")

                reconciled += 1

            except Exception as e:
                logger.warning(f"Failed to reconcile position {symbol}: {e}")
                discrepancies.append(f"Failed to reconcile position {symbol}: {str(e)}")

        return {
            'reconciled': reconciled,
            'closed': closed,
            'discrepancies': discrepancies,
            'actions': actions,
        }

    async def _close_stale_position(self, position: dict) -> None:
        """Close a stale position by market selling."""
        symbol = position['symbol']
        quantity = Decimal(position['quantity'])
        side = position['side']

        try:
            # Determine exit side
            exit_side = 'SELL' if side == 'BUY' else 'BUY'

            # Get current price
            ticker = await self.rest_client.get_ticker_price(symbol)
            current_price = Decimal(ticker['price'])

            # Place market order to close
            order = await self.rest_client.place_order(
                symbol=symbol,
                side=exit_side,
                order_type='MARKET',
                quantity=quantity,
            )

            if order:
                # Update local state
                exit_price = Decimal(order.get('avgPrice', str(current_price)))
                exit_fee = Decimal("0")  # Will be updated with fill info

                # Calculate P&L
                entry_price = Decimal(position['entry_price'])
                if side == 'BUY':
                    realized_pnl = (exit_price - entry_price) * quantity - exit_fee
                else:
                    realized_pnl = (entry_price - exit_price) * quantity - exit_fee

                self.state_store.close_position(
                    position_id=position['position_id'],
                    exit_price=exit_price,
                    exit_fee=exit_fee,
                    realized_pnl=realized_pnl,
                )

                logger.info(
                    "Closed stale position",
                    symbol=symbol,
                    quantity=float(quantity),
                    pnl=float(realized_pnl),
                )

        except Exception as e:
            logger.error(f"Failed to close stale position {symbol}: {e}")
            raise

    async def _verify_balances(self) -> dict:
        """Verify account balances."""
        verified = True
        discrepancies = []

        try:
            # Get account info
            account = await self.rest_client.get_account()

            if not account:
                return {'verified': False, 'discrepancies': ['Failed to fetch account info']}

            # Check USDT balance
            balances = account.get('balances', [])
            usdt_balance = next((b for b in balances if b['asset'] == 'USDT'), None)

            if usdt_balance:
                free = Decimal(usdt_balance['free'])
                locked = Decimal(usdt_balance['locked'])
                logger.info(f"USDT Balance: free={free}, locked={locked}")
            else:
                discrepancies.append("USDT balance not found")
                verified = False

            # Check if can trade
            can_trade = account.get('canTrade', False)
            if not can_trade:
                discrepancies.append("Account cannot trade")
                verified = False

        except Exception as e:
            verified = False
            discrepancies.append(f"Balance verification failed: {str(e)}")

        return {'verified': verified, 'discrepancies': discrepancies}

    async def recover_session(self, previous_run_id: str) -> Optional[dict]:
        """
        Recover state from a previous session.

        Args:
            previous_run_id: Previous session run ID

        Returns:
            Recovered session data or None
        """
        logger.info(f"Attempting to recover session {previous_run_id}")

        # Get session info
        conn = self.state_store._get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM sessions WHERE run_id = ?", (previous_run_id,))
        session = cursor.fetchone()

        if not session:
            logger.warning(f"Session {previous_run_id} not found")
            return None

        session_data = dict(session)

        # Get open positions from previous session
        cursor.execute("""
            SELECT * FROM positions
            WHERE run_id = ? AND is_open = 1
        """, (previous_run_id,))

        open_positions = [dict(row) for row in cursor.fetchall()]
        session_data['open_positions'] = open_positions

        # Get last risk state
        cursor.execute("""
            SELECT * FROM risk_state
            WHERE run_id = ?
            ORDER BY timestamp DESC
            LIMIT 1
        """, (previous_run_id,))

        risk_state = cursor.fetchone()
        if risk_state:
            session_data['last_risk_state'] = dict(risk_state)

        # Mark previous session as crashed
        cursor.execute("""
            UPDATE sessions
            SET status = 'crashed', end_time = ?
            WHERE run_id = ? AND status = 'active'
        """, (datetime.utcnow().isoformat(), previous_run_id))

        conn.commit()

        logger.info(
            f"Recovered session {previous_run_id}",
            open_positions=len(open_positions),
        )

        return session_data


async def reconcile_on_startup(
    state_store: StateStore,
    rest_client: BinanceRestClient,
    symbols: list[str],
    close_stale: bool = False,
) -> ReconciliationResult:
    """
    Convenience function for startup reconciliation.

    Args:
        state_store: State store instance
        rest_client: REST client instance
        symbols: Symbols to reconcile
        close_stale: Whether to close stale positions

    Returns:
        ReconciliationResult
    """
    reconciler = StateReconciler(state_store, rest_client)
    return await reconciler.reconcile(
        symbols=symbols,
        close_stale_positions=close_stale,
        verify_balance=True,
    )
