"""Fill processor - processes execution reports from user data stream."""

from datetime import datetime
from decimal import Decimal
from typing import Callable, Optional

from loguru import logger

from ..accounting.pnl_tracker import PnLTracker
from ..domain.entities import Fill, Order, OrderSide, OrderStatus
from ..ops.metrics import MetricsCollector


class FillProcessor:
    """
    Fill processor - handles execution reports from WebSocket user data stream.

    Responsibilities:
    1. Parse execution reports from Binance
    2. Create Fill entities
    3. Update Order state
    4. Update P&L tracking
    5. Emit fill events to callbacks
    """

    def __init__(
        self,
        pnl_tracker: PnLTracker,
        metrics: Optional[MetricsCollector] = None,
        on_fill_callback: Optional[Callable[[Fill, Order], None]] = None,
    ) -> None:
        """
        Initialize fill processor.

        Args:
            pnl_tracker: P&L tracker
            metrics: Metrics collector
            on_fill_callback: Callback to invoke on fill (async)
        """
        self.pnl_tracker = pnl_tracker
        self.metrics = metrics or MetricsCollector()
        self.on_fill_callback = on_fill_callback

        # Track orders by client_order_id
        self.orders: dict[str, Order] = {}

    def register_order(self, order: Order) -> None:
        """Register order for tracking."""
        self.orders[order.client_order_id] = order
        logger.debug(
            f"Order registered: {order.client_order_id}",
            extra={"client_order_id": order.client_order_id},
        )

    async def process_execution_report(self, report: dict) -> Optional[Fill]:
        """
        Process execution report from user data stream.

        Binance execution report format:
        {
          "e": "executionReport",
          "E": 1499405658658,  // Event time
          "s": "ETHBTC",       // Symbol
          "c": "client_order_id",
          "S": "BUY",          // Side
          "o": "MARKET",       // Order type
          "q": "1.00000000",   // Order quantity
          "p": "0.10264410",   // Order price
          "X": "FILLED",       // Order status
          "i": 4293153,        // Order ID
          "l": "0.50000000",   // Last executed quantity
          "z": "1.00000000",   // Cumulative filled quantity
          "L": "0.10264410",   // Last executed price
          "n": "0.00002055",   // Commission amount
          "N": "BTC",          // Commission asset
          "T": 1499405658657,  // Transaction time
          "t": 12345,          // Trade ID
          "w": true,           // Is on book
          "m": false,          // Is maker
        }

        Args:
            report: Execution report dict from WebSocket

        Returns:
            Fill entity if execution occurred, None if just status update
        """
        if report.get("e") != "executionReport":
            return None

        client_order_id = report.get("c")
        symbol = report.get("s")
        order_status = report.get("X")

        logger.info(
            f"Execution report: {symbol} {order_status}",
            extra={
                "symbol": symbol,
                "client_order_id": client_order_id,
                "status": order_status,
            },
        )

        # Find tracked order
        order = self.orders.get(client_order_id)

        if not order:
            logger.warning(
                f"Received execution report for unknown order: {client_order_id}"
            )
            # Create order from report (best effort)
            order = self._create_order_from_report(report)
            self.orders[client_order_id] = order

        # Update order status
        order.status = OrderStatus(order_status)
        order.exchange_order_id = str(report.get("i"))
        order.filled_quantity = Decimal(str(report.get("z", "0")))
        order.remaining_quantity = order.quantity - order.filled_quantity
        order.updated_at = datetime.utcnow()

        # Check if this is a fill (partial or full)
        last_executed_qty = Decimal(str(report.get("l", "0")))

        if last_executed_qty > Decimal("0"):
            # Create Fill entity
            fill = self._create_fill_from_report(report, order)

            # Update P&L tracker
            self.pnl_tracker.process_fill(fill)

            # Update metrics
            self.metrics.trades_total.labels(
                symbol=symbol, side=order.side.value
            ).inc()

            # Callback
            if self.on_fill_callback:
                await self.on_fill_callback(fill, order)

            logger.info(
                f"Fill processed: {symbol} {order.side.value} {last_executed_qty} @ {fill.price}",
                extra={
                    "fill_id": fill.fill_id,
                    "quantity": str(last_executed_qty),
                    "price": str(fill.price),
                    "fee": str(fill.fee_amount),
                },
            )

            return fill

        return None

    def _create_fill_from_report(self, report: dict, order: Order) -> Fill:
        """
        Create Fill entity from execution report.

        Args:
            report: Execution report
            order: Associated order

        Returns:
            Fill entity
        """
        last_executed_qty = Decimal(str(report.get("l", "0")))
        last_executed_price = Decimal(str(report.get("L", "0")))
        commission = Decimal(str(report.get("n", "0")))
        commission_asset = report.get("N", "")

        return Fill(
            trade_id=str(report.get("t", "")),
            order_id=str(report.get("i", "")),
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            price=last_executed_price,
            quantity=last_executed_qty,
            quote_quantity=last_executed_qty * last_executed_price,
            fee_amount=commission,
            fee_asset=commission_asset,
            commission=commission,
            commission_asset=commission_asset,
            timestamp=datetime.fromtimestamp(report.get("E", 0) / 1000),
            transact_time=datetime.fromtimestamp(report.get("T", 0) / 1000),
            is_buyer=(order.side == OrderSide.BUY),
            is_maker=report.get("m", False),
            run_id=order.run_id,
        )

    def _create_order_from_report(self, report: dict) -> Order:
        """
        Create Order entity from execution report (when order not tracked).

        Args:
            report: Execution report

        Returns:
            Order entity (best effort)
        """
        return Order(
            client_order_id=report.get("c", ""),
            exchange_order_id=str(report.get("i", "")),
            symbol=report.get("s", ""),
            side=OrderSide(report.get("S", "BUY")),
            order_type=report.get("o", "MARKET"),
            quantity=Decimal(str(report.get("q", "0"))),
            price=Decimal(str(report.get("p", "0"))) if report.get("p") else None,
            status=OrderStatus(report.get("X", "NEW")),
            filled_quantity=Decimal(str(report.get("z", "0"))),
            created_at=datetime.utcnow(),
            reason="recovered_from_execution_report",
        )

    def get_order(self, client_order_id: str) -> Optional[Order]:
        """Get order by client order ID."""
        return self.orders.get(client_order_id)

    def cleanup_filled_orders(self) -> None:
        """Remove filled/cancelled orders from tracking (cleanup)."""
        to_remove = [
            coid
            for coid, order in self.orders.items()
            if order.is_terminal
        ]

        for coid in to_remove:
            del self.orders[coid]

        if to_remove:
            logger.debug(f"Cleaned up {len(to_remove)} terminal orders")
