"""Order router for submitting orders to exchange."""

from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import uuid4

from loguru import logger

from ..domain.entities import Order, OrderIntent, OrderSide, OrderStatus, OrderType
from ..exchange.binance_rest import BinanceAPIError, BinanceRestClient
from ..ops.config import TradingMode
from ..ops.metrics import get_metrics


class OrderRouter:
    """
    Routes OrderIntents to exchange for execution.

    Responsibilities:
    - Convert OrderIntent to Order
    - Submit order via REST API
    - Handle order responses
    - Track order lifecycle
    """

    def __init__(
        self,
        rest_client: BinanceRestClient,
        mode: TradingMode,
        run_id: str = "",
    ) -> None:
        """
        Initialize order router.

        Args:
            rest_client: Binance REST client
            mode: Trading mode
            run_id: Current run ID for tracking
        """
        self.rest_client = rest_client
        self.mode = mode
        self.run_id = run_id or uuid4().hex[:8]
        self.metrics = get_metrics()

        # Order tracking
        self.pending_orders: dict[str, Order] = {}
        self.completed_orders: dict[str, Order] = {}

        logger.info(
            "Initialized OrderRouter",
            mode=mode.value,
            run_id=self.run_id,
        )

    def create_order_from_intent(self, intent: OrderIntent) -> Order:
        """
        Create Order entity from OrderIntent.

        Args:
            intent: Validated order intent

        Returns:
            Order ready for submission
        """
        client_order_id = f"scalper_{uuid4().hex[:16]}"

        order = Order(
            client_order_id=client_order_id,
            symbol=intent.symbol,
            side=intent.side,
            order_type=intent.order_type if isinstance(intent.order_type, OrderType) else OrderType(intent.order_type),
            quantity=intent.quantity,
            price=intent.price,
            stop_price=intent.stop_price,
            time_in_force=intent.time_in_force,
            status=OrderStatus.NEW,
            reason=intent.reason,
            run_id=self.run_id,
            metadata={
                **intent.metadata,
                "expected_edge_bps": intent.expected_edge_bps,
            },
        )

        return order

    async def submit_order(self, intent: OrderIntent) -> Order:
        """
        Submit order to exchange.

        Args:
            intent: Validated order intent

        Returns:
            Order with exchange response

        Raises:
            BinanceAPIError: If order submission fails
        """
        # Create order
        order = self.create_order_from_intent(intent)

        logger.info(
            "Submitting order",
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side.value,
            type=order.order_type.value,
            quantity=float(order.quantity),
            price=float(order.price) if order.price else None,
        )

        try:
            # Submit to exchange
            response = await self.rest_client.create_order(
                symbol=order.symbol,
                side=order.side,
                order_type=order.order_type,
                quantity=order.quantity,
                price=order.price,
                time_in_force=order.time_in_force if order.order_type != OrderType.MARKET else None,
                client_order_id=order.client_order_id,
            )

            # Update order with response
            order = self._update_order_from_response(order, response)

            # Track order
            if order.is_active:
                self.pending_orders[order.client_order_id] = order
            else:
                self.completed_orders[order.client_order_id] = order

            # Record metrics
            self.metrics.record_order_event(
                symbol=order.symbol,
                side=order.side.value,
                event="submitted",
            )

            logger.info(
                "Order submitted successfully",
                client_order_id=order.client_order_id,
                exchange_order_id=order.exchange_order_id,
                status=order.status.value,
                filled_qty=float(order.filled_quantity),
            )

            return order

        except BinanceAPIError as e:
            order.status = OrderStatus.REJECTED
            order.metadata["rejection_reason"] = str(e)
            order.metadata["rejection_code"] = e.code

            self.completed_orders[order.client_order_id] = order

            self.metrics.record_order_event(
                symbol=order.symbol,
                side=order.side.value,
                event="rejected",
            )

            logger.error(
                "Order rejected",
                client_order_id=order.client_order_id,
                error_code=e.code,
                error_msg=e.message,
            )

            raise

    def _update_order_from_response(self, order: Order, response: dict) -> Order:
        """
        Update order with exchange response.

        Args:
            order: Original order
            response: Exchange response

        Returns:
            Updated order
        """
        order.exchange_order_id = str(response.get("orderId", ""))
        order.status = OrderStatus(response.get("status", "NEW"))
        order.filled_quantity = Decimal(str(response.get("executedQty", "0")))
        order.remaining_quantity = order.quantity - order.filled_quantity
        order.updated_at = datetime.utcnow()

        if "transactTime" in response:
            order.transact_time = datetime.fromtimestamp(response["transactTime"] / 1000)

        return order

    async def cancel_order(self, order: Order) -> Order:
        """
        Cancel an active order.

        Args:
            order: Order to cancel

        Returns:
            Updated order with cancel status
        """
        if not order.is_active:
            logger.warning(
                "Cannot cancel non-active order",
                client_order_id=order.client_order_id,
                status=order.status.value,
            )
            return order

        logger.info(
            "Cancelling order",
            client_order_id=order.client_order_id,
            exchange_order_id=order.exchange_order_id,
        )

        try:
            response = await self.rest_client.cancel_order(
                symbol=order.symbol,
                order_id=int(order.exchange_order_id) if order.exchange_order_id else None,
                client_order_id=order.client_order_id,
            )

            order = self._update_order_from_response(order, response)

            # Move from pending to completed
            if order.client_order_id in self.pending_orders:
                del self.pending_orders[order.client_order_id]
            self.completed_orders[order.client_order_id] = order

            self.metrics.record_order_event(
                symbol=order.symbol,
                side=order.side.value,
                event="cancelled",
            )

            logger.info(
                "Order cancelled",
                client_order_id=order.client_order_id,
                status=order.status.value,
            )

            return order

        except BinanceAPIError as e:
            logger.error(
                "Failed to cancel order",
                client_order_id=order.client_order_id,
                error=str(e),
            )
            raise

    async def get_order_status(self, order: Order) -> Order:
        """
        Query order status from exchange.

        Args:
            order: Order to query

        Returns:
            Updated order
        """
        try:
            response = await self.rest_client.get_order(
                symbol=order.symbol,
                order_id=int(order.exchange_order_id) if order.exchange_order_id else None,
                client_order_id=order.client_order_id,
            )

            order = self._update_order_from_response(order, response)

            # Update tracking
            if order.is_terminal:
                if order.client_order_id in self.pending_orders:
                    del self.pending_orders[order.client_order_id]
                self.completed_orders[order.client_order_id] = order

            return order

        except BinanceAPIError as e:
            logger.error(
                "Failed to get order status",
                client_order_id=order.client_order_id,
                error=str(e),
            )
            raise

    def get_pending_orders(self) -> list[Order]:
        """Get all pending orders."""
        return list(self.pending_orders.values())

    def get_order_by_client_id(self, client_order_id: str) -> Optional[Order]:
        """Get order by client order ID."""
        return self.pending_orders.get(client_order_id) or self.completed_orders.get(client_order_id)

    def mark_order_filled(self, client_order_id: str) -> Optional[Order]:
        """
        Mark order as filled (called by FillProcessor).

        Args:
            client_order_id: Client order ID

        Returns:
            Updated order or None
        """
        order = self.pending_orders.get(client_order_id)
        if order:
            order.status = OrderStatus.FILLED
            order.filled_quantity = order.quantity
            order.remaining_quantity = Decimal("0")
            order.updated_at = datetime.utcnow()

            del self.pending_orders[client_order_id]
            self.completed_orders[client_order_id] = order

            return order
        return None
