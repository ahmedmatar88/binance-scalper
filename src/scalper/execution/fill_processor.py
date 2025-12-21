"""Fill processor for handling execution reports."""

from datetime import datetime
from decimal import Decimal
from typing import Callable, Optional
from uuid import uuid4

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..accounting.pnl_tracker import PnLTracker
from ..domain.entities import Fill, Order, OrderSide, OrderStatus, Position, Trade
from ..ops.metrics import get_metrics


class FillProcessor:
    """
    Processes order fills and updates positions.

    Responsibilities:
    - Parse execution reports from WebSocket
    - Create Fill entities
    - Update order status
    - Delegate to PnLTracker for position updates
    - Emit fill events
    """

    def __init__(
        self,
        fee_model: FeeModel,
        pnl_tracker: PnLTracker,
        run_id: str = "",
    ) -> None:
        """
        Initialize fill processor.

        Args:
            fee_model: Fee model for enriching fills
            pnl_tracker: P&L tracker for position updates
            run_id: Current run ID
        """
        self.fee_model = fee_model
        self.pnl_tracker = pnl_tracker
        self.run_id = run_id or uuid4().hex[:8]
        self.metrics = get_metrics()

        # Fill tracking
        self.fills: list[Fill] = []
        self.fill_callbacks: list[Callable[[Fill, Optional[Position]], None]] = []

        logger.info("Initialized FillProcessor", run_id=self.run_id)

    def register_callback(
        self, callback: Callable[[Fill, Optional[Position]], None]
    ) -> None:
        """
        Register callback for fill events.

        Args:
            callback: Function called with (fill, position) on each fill
        """
        self.fill_callbacks.append(callback)

    async def process_execution_report(
        self,
        data: dict,
        orders: dict[str, Order],
        positions: dict[str, Position],
    ) -> Optional[Fill]:
        """
        Process execution report from WebSocket.

        Args:
            data: Raw execution report data from Binance
            orders: Order lookup by client_order_id
            positions: Position lookup by symbol

        Returns:
            Fill if execution occurred, None otherwise
        """
        # Parse execution report type
        exec_type = data.get("x", "")  # Execution type
        order_status = data.get("X", "")  # Order status

        # Only process actual fills (TRADE execution type)
        if exec_type != "TRADE":
            logger.debug(
                "Skipping non-trade execution report",
                exec_type=exec_type,
                order_status=order_status,
            )
            return None

        # Create fill from execution report
        fill = self._create_fill_from_report(data)

        # Enrich with fee information
        symbol = data.get("s", "")
        fill = self.fee_model.enrich_fill_with_fees(
            fill=fill,
            symbol=symbol,
            is_maker=fill.is_maker,
        )

        # Store fill
        self.fills.append(fill)

        # Update order if found
        client_order_id = data.get("c", "")
        if client_order_id in orders:
            order = orders[client_order_id]
            order.status = OrderStatus(order_status)
            order.filled_quantity += fill.quantity
            order.remaining_quantity = order.quantity - order.filled_quantity
            order.updated_at = fill.timestamp

        # Update position
        position = positions.get(symbol)
        if position:
            position = self.pnl_tracker.update_position_with_fill(position, fill)
            positions[symbol] = position
        else:
            # Create new position if this is an entry
            position = self._create_position_from_fill(fill)
            positions[symbol] = position
            position = self.pnl_tracker.update_position_with_fill(position, fill)

        # Record metrics
        self.metrics.record_fill(
            symbol=symbol,
            side=fill.side.value,
            quantity=float(fill.quantity),
            price=float(fill.price),
            fee=float(fill.fee_amount),
        )

        # Notify callbacks
        for callback in self.fill_callbacks:
            try:
                callback(fill, position)
            except Exception as e:
                logger.error("Fill callback error", error=str(e))

        logger.info(
            "Processed fill",
            fill_id=fill.fill_id,
            symbol=symbol,
            side=fill.side.value,
            quantity=float(fill.quantity),
            price=float(fill.price),
            fee=float(fill.fee_amount),
        )

        return fill

    def _create_fill_from_report(self, data: dict) -> Fill:
        """
        Create Fill entity from execution report.

        Args:
            data: Raw execution report data

        Returns:
            Fill entity
        """
        # Parse fields
        symbol = data.get("s", "")
        side = OrderSide.BUY if data.get("S", "BUY") == "BUY" else OrderSide.SELL
        price = Decimal(str(data.get("L", "0")))  # Last executed price
        quantity = Decimal(str(data.get("l", "0")))  # Last executed quantity
        quote_quantity = Decimal(str(data.get("Y", "0")))  # Last quote asset qty

        # Fee from commission fields
        commission = Decimal(str(data.get("n", "0")))
        commission_asset = data.get("N", "")

        # Trade ID
        trade_id = str(data.get("t", ""))
        order_id = str(data.get("i", ""))
        client_order_id = data.get("c", "")

        # Timing
        event_time = data.get("E", 0)
        transact_time = data.get("T", 0)

        # Maker flag
        is_maker = data.get("m", False)

        fill = Fill(
            trade_id=trade_id,
            order_id=order_id,
            client_order_id=client_order_id,
            symbol=symbol,
            side=side,
            price=price,
            quantity=quantity,
            quote_quantity=quote_quantity if quote_quantity > 0 else quantity * price,
            fee_amount=commission,
            fee_asset=commission_asset,
            commission=commission,
            commission_asset=commission_asset,
            timestamp=datetime.fromtimestamp(event_time / 1000) if event_time else datetime.utcnow(),
            transact_time=datetime.fromtimestamp(transact_time / 1000) if transact_time else None,
            is_buyer=side == OrderSide.BUY,
            is_maker=is_maker,
            run_id=self.run_id,
        )

        return fill

    def _create_position_from_fill(self, fill: Fill) -> Position:
        """
        Create new position from fill.

        Args:
            fill: Entry fill

        Returns:
            New position
        """
        position = Position(
            symbol=fill.symbol,
            side=fill.side,
            quantity=Decimal("0"),  # Will be updated by PnLTracker
            entry_price=fill.price,
            current_price=fill.price,
            opened_at=fill.timestamp,
            run_id=self.run_id,
        )

        return position

    def create_fill_from_order_response(
        self,
        order: Order,
        response: dict,
    ) -> Optional[Fill]:
        """
        Create fill from order response (for MARKET orders that fill immediately).

        Args:
            order: Submitted order
            response: Order response from REST API

        Returns:
            Fill if order was filled, None otherwise
        """
        # Check if order was filled
        status = response.get("status", "")
        if status not in ("FILLED", "PARTIALLY_FILLED"):
            return None

        # For MARKET orders, use cummulative values
        executed_qty = Decimal(str(response.get("executedQty", "0")))
        if executed_qty <= 0:
            return None

        # Calculate average fill price from cumulativeQuoteQty
        cumulative_quote = Decimal(str(response.get("cummulativeQuoteQty", "0")))
        avg_price = cumulative_quote / executed_qty if executed_qty > 0 else Decimal("0")

        # Get commission from fills array if available
        commission = Decimal("0")
        commission_asset = ""
        fills = response.get("fills", [])
        if fills:
            for f in fills:
                commission += Decimal(str(f.get("commission", "0")))
                if not commission_asset:
                    commission_asset = f.get("commissionAsset", "")

        fill = Fill(
            trade_id=str(response.get("orderId", "")),
            order_id=str(response.get("orderId", "")),
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            price=avg_price,
            quantity=executed_qty,
            quote_quantity=cumulative_quote,
            fee_amount=commission,
            fee_asset=commission_asset,
            commission=commission,
            commission_asset=commission_asset,
            timestamp=datetime.utcnow(),
            transact_time=datetime.fromtimestamp(response.get("transactTime", 0) / 1000)
            if response.get("transactTime")
            else None,
            is_buyer=order.side == OrderSide.BUY,
            is_maker=False,  # MARKET orders are always taker
            run_id=self.run_id,
        )

        # Enrich with fee model if no commission from response
        if commission <= 0:
            fill = self.fee_model.enrich_fill_with_fees(
                fill=fill,
                symbol=order.symbol,
                is_maker=False,
            )

        self.fills.append(fill)

        return fill

    def get_fills_for_symbol(self, symbol: str) -> list[Fill]:
        """Get all fills for a symbol."""
        return [f for f in self.fills if f.symbol == symbol]

    def get_recent_fills(self, limit: int = 100) -> list[Fill]:
        """Get most recent fills."""
        return self.fills[-limit:]
