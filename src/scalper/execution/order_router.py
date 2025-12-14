"""Order routing - converts OrderIntent to actual orders and submits to exchange."""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..domain.entities import Order, OrderIntent, OrderSide, OrderStatus, OrderType
from ..exchange.binance_rest import BinanceRestClient
from ..ops.config import Config
from ..ops.metrics import MetricsCollector
from ..risk.pre_trade_checks import PreTradeChecker, RiskCheckResult


class OrderRouter:
    """
    Order routing layer.

    Responsibilities:
    1. Convert OrderIntent → Order
    2. Run pre-trade risk checks
    3. Calculate proper position sizing
    4. Submit order to exchange
    5. Handle rejections and retries
    """

    def __init__(
        self,
        rest_client: BinanceRestClient,
        risk_checker: PreTradeChecker,
        fee_model: FeeModel,
        config: Config,
        metrics: Optional[MetricsCollector] = None,
    ) -> None:
        """
        Initialize order router.

        Args:
            rest_client: Binance REST client
            risk_checker: Pre-trade risk checker
            fee_model: Fee model for cost calculations
            config: Application configuration
            metrics: Metrics collector
        """
        self.rest_client = rest_client
        self.risk_checker = risk_checker
        self.fee_model = fee_model
        self.config = config
        self.metrics = metrics or MetricsCollector()

        # Symbol filters (loaded from exchangeInfo)
        self.symbol_filters: dict[str, dict] = {}

    async def initialize(self) -> None:
        """Initialize router - fetch symbol filters."""
        logger.info("Initializing OrderRouter - fetching symbol filters")

        # Fetch exchange info to get filters
        try:
            exchange_info = await self.rest_client.get_exchange_info()
            for symbol_info in exchange_info.get("symbols", []):
                symbol = symbol_info["symbol"]
                self.symbol_filters[symbol] = {
                    "filters": symbol_info.get("filters", []),
                    "baseAsset": symbol_info.get("baseAsset"),
                    "quoteAsset": symbol_info.get("quoteAsset"),
                }

            logger.info(f"Loaded filters for {len(self.symbol_filters)} symbols")
        except Exception as e:
            logger.error(f"Failed to load symbol filters: {e}")
            # Continue with empty filters - will be validated on first order

    async def route_order(
        self,
        intent: OrderIntent,
        current_price: Decimal,
        available_balance: Decimal,
    ) -> tuple[bool, Optional[Order], str]:
        """
        Route order intent to exchange.

        Args:
            intent: Order intent from strategy
            current_price: Current market price
            available_balance: Available balance (quote currency for buy, base for sell)

        Returns:
            (success, order, message) tuple
        """
        symbol = intent.symbol

        logger.info(
            f"Routing order: {intent.side.value} {symbol}",
            extra={
                "symbol": symbol,
                "side": intent.side.value,
                "reason": intent.reason,
                "expected_edge_bps": intent.expected_edge_bps,
            },
        )

        # Step 1: Calculate position size
        quantity = self._calculate_quantity(
            intent=intent,
            current_price=current_price,
            available_balance=available_balance,
        )

        if quantity <= Decimal("0"):
            msg = "Calculated quantity is zero or negative"
            logger.warning(msg)
            return False, None, msg

        # Step 2: Apply symbol filters
        quantity = self._apply_symbol_filters(symbol, quantity, current_price)

        # Step 3: Create Order from Intent
        order = self._create_order(intent, quantity)

        # Step 4: Run pre-trade risk checks
        risk_result = self.risk_checker.check_order_intent(
            intent=intent,
            current_price=current_price,
            quantity=quantity,
        )

        if not risk_result.passed:
            msg = f"Risk check failed: {risk_result.reason}"
            logger.warning(msg, extra={"reasons": risk_result.reasons})
            self.metrics.risk_check_failed.labels(symbol=symbol).inc()
            return False, None, msg

        # Step 5: Submit to exchange
        try:
            response = await self._submit_order(order)

            # Update order with exchange response
            order.exchange_order_id = str(response.get("orderId"))
            order.status = OrderStatus(response.get("status", "NEW"))
            order.transact_time = datetime.fromtimestamp(
                response.get("transactTime", 0) / 1000
            )

            logger.info(
                f"Order submitted successfully",
                extra={
                    "client_order_id": order.client_order_id,
                    "exchange_order_id": order.exchange_order_id,
                    "status": order.status.value,
                },
            )

            self.metrics.orders_submitted.labels(
                symbol=symbol, side=order.side.value
            ).inc()

            return True, order, "Order submitted"

        except Exception as e:
            msg = f"Order submission failed: {e}"
            logger.error(msg, extra={"error": str(e)})
            self.metrics.orders_rejected.labels(symbol=symbol).inc()
            return False, None, msg

    def _calculate_quantity(
        self,
        intent: OrderIntent,
        current_price: Decimal,
        available_balance: Decimal,
    ) -> Decimal:
        """
        Calculate order quantity based on notional target and available balance.

        Args:
            intent: Order intent
            current_price: Current market price
            available_balance: Available balance

        Returns:
            Order quantity (base asset)
        """
        # Target notional
        target_notional = self.config.risk.max_notional_per_trade

        # For live micro-size mode, use micro notional
        if (
            self.config.mode.value == "live"
            and self.config.live_micro_size_mode
        ):
            target_notional = self.config.live_micro_notional

        # Calculate base quantity needed
        quantity = Decimal(str(target_notional)) / current_price

        # For SELL orders, we're limited by available base balance
        # For BUY orders, we're limited by available quote balance
        if intent.side == OrderSide.SELL:
            quantity = min(quantity, available_balance)
        else:
            # BUY: check we have enough quote currency
            # Account for fees (taker fee reduces what we receive)
            fee_rate = self.config.get_effective_fee_rate()
            cost_with_fee = quantity * current_price * (Decimal("1") + fee_rate)

            if cost_with_fee > available_balance:
                # Reduce quantity to fit balance
                quantity = available_balance / (current_price * (Decimal("1") + fee_rate))

        return quantity

    def _apply_symbol_filters(
        self, symbol: str, quantity: Decimal, price: Decimal
    ) -> Decimal:
        """
        Apply Binance symbol filters (LOT_SIZE, MIN_NOTIONAL, etc.).

        Args:
            symbol: Trading symbol
            quantity: Proposed quantity
            price: Order price

        Returns:
            Filtered quantity
        """
        if symbol not in self.symbol_filters:
            logger.warning(f"No filters available for {symbol}")
            return quantity

        filters = self.symbol_filters[symbol]["filters"]

        for f in filters:
            filter_type = f.get("filterType")

            # LOT_SIZE filter
            if filter_type == "LOT_SIZE":
                min_qty = Decimal(str(f.get("minQty", "0")))
                max_qty = Decimal(str(f.get("maxQty", "999999")))
                step_size = Decimal(str(f.get("stepSize", "0.00000001")))

                # Round to step size
                quantity = (quantity // step_size) * step_size

                # Clamp to min/max
                quantity = max(min_qty, min(max_qty, quantity))

            # MIN_NOTIONAL filter
            elif filter_type == "MIN_NOTIONAL" or filter_type == "NOTIONAL":
                min_notional = Decimal(str(f.get("minNotional", "0")))
                notional = quantity * price

                if notional < min_notional:
                    # Increase quantity to meet min notional
                    quantity = (min_notional / price) * Decimal("1.01")  # 1% buffer

        return quantity

    def _create_order(self, intent: OrderIntent, quantity: Decimal) -> Order:
        """
        Create Order entity from OrderIntent.

        Args:
            intent: Order intent
            quantity: Calculated quantity

        Returns:
            Order entity
        """
        return Order(
            symbol=intent.symbol,
            side=intent.side,
            order_type=intent.order_type,
            quantity=quantity,
            price=intent.price,
            stop_price=intent.stop_price,
            time_in_force=intent.time_in_force,
            reason=intent.reason,
            strategy_name=self.config.strategy.name,
            run_id=self.config.run_id,
            metadata=intent.metadata,
        )

    async def _submit_order(self, order: Order) -> dict:
        """
        Submit order to exchange.

        Args:
            order: Order to submit

        Returns:
            Exchange response dict

        Raises:
            Exception on submission failure
        """
        # Build order params
        params = {
            "symbol": order.symbol,
            "side": order.side.value,
            "type": order.order_type.value,
            "quantity": str(order.quantity),
            "newClientOrderId": order.client_order_id,
        }

        # Add price for LIMIT orders
        if order.order_type == OrderType.LIMIT and order.price:
            params["price"] = str(order.price)
            params["timeInForce"] = order.time_in_force

        # Submit order
        response = await self.rest_client.create_order(**params)
        return response

    async def cancel_order(
        self, symbol: str, order_id: Optional[str] = None, client_order_id: Optional[str] = None
    ) -> bool:
        """
        Cancel an open order.

        Args:
            symbol: Trading symbol
            order_id: Exchange order ID (optional)
            client_order_id: Client order ID (optional)

        Returns:
            True if cancelled successfully
        """
        try:
            await self.rest_client.cancel_order(
                symbol=symbol, order_id=order_id, client_order_id=client_order_id
            )
            logger.info(f"Order cancelled: {client_order_id or order_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to cancel order: {e}")
            return False
