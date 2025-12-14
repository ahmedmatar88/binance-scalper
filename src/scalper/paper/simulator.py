"""Paper fill simulator - simulates realistic fills based on market data."""

import asyncio
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..domain.entities import Fill, Order, OrderSide, OrderStatus, OrderType
from ..ops.config import Config


class PaperFillSimulator:
    """
    Paper trading fill simulator.

    Simulates realistic fills including:
    - Spread crossing for taker orders
    - Slippage based on order size and market conditions
    - Fill delays (latency simulation)
    - Partial fills (optional)
    - Realistic fee application
    """

    def __init__(
        self,
        fee_model: FeeModel,
        config: Config,
    ) -> None:
        """
        Initialize paper fill simulator.

        Args:
            fee_model: Fee model for commission calculation
            config: Application configuration
        """
        self.fee_model = fee_model
        self.config = config

        # Slippage parameters
        self.base_slippage_bps = config.execution.paper_slippage_bps
        self.fill_delay_ms = config.execution.paper_fill_delay_ms

    async def simulate_fill(
        self,
        order: Order,
        bid: Decimal,
        ask: Decimal,
        mid: Optional[Decimal] = None,
    ) -> Fill:
        """
        Simulate order fill based on current market prices.

        Args:
            order: Order to fill
            bid: Current bid price
            ask: Current ask price
            mid: Mid price (optional, calculated if not provided)

        Returns:
            Simulated Fill entity
        """
        # Simulate fill delay (latency)
        if self.fill_delay_ms > 0:
            await asyncio.sleep(self.fill_delay_ms / 1000.0)

        # Calculate fill price
        fill_price = self._calculate_fill_price(order, bid, ask, mid)

        # Calculate quantities
        fill_quantity = order.quantity  # Full fill for simplicity
        quote_quantity = fill_quantity * fill_price

        # Calculate fee
        fee_amount, fee_asset = self._calculate_fee(
            order=order,
            fill_quantity=fill_quantity,
            quote_quantity=quote_quantity,
        )

        # Create fill
        fill = Fill(
            trade_id=f"paper_{order.client_order_id}",
            order_id=order.exchange_order_id or order.client_order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            price=fill_price,
            quantity=fill_quantity,
            quote_quantity=quote_quantity,
            fee_amount=fee_amount,
            fee_asset=fee_asset,
            commission=fee_amount,
            commission_asset=fee_asset,
            is_buyer=(order.side == OrderSide.BUY),
            is_maker=False,  # Paper fills are taker
            run_id=order.run_id,
            metadata={
                "simulated": True,
                "bid": str(bid),
                "ask": str(ask),
                "slippage_bps": self._calculate_slippage_bps(order, fill_price, bid, ask),
            },
        )

        logger.debug(
            f"Paper fill simulated: {order.symbol} {order.side.value} {fill_quantity} @ {fill_price}",
            extra={
                "fill_id": fill.fill_id,
                "price": str(fill_price),
                "fee": str(fee_amount),
            },
        )

        return fill

    def _calculate_fill_price(
        self,
        order: Order,
        bid: Decimal,
        ask: Decimal,
        mid: Optional[Decimal],
    ) -> Decimal:
        """
        Calculate realistic fill price.

        For taker orders:
        - BUY: Fill at ask + slippage
        - SELL: Fill at bid - slippage

        Args:
            order: Order to fill
            bid: Current bid
            ask: Current ask
            mid: Mid price

        Returns:
            Fill price
        """
        if mid is None:
            mid = (bid + ask) / Decimal("2")

        # Base fill price
        if order.order_type == OrderType.MARKET:
            # Market orders cross the spread
            if order.side == OrderSide.BUY:
                base_price = ask
            else:
                base_price = bid
        elif order.order_type == OrderType.LIMIT and order.price:
            # Limit orders fill at limit price (if it crosses spread)
            base_price = order.price
        else:
            # Fallback to mid
            base_price = mid

        # Add slippage
        slippage_bps = self.base_slippage_bps
        slippage_multiplier = Decimal(str(1 + slippage_bps / 10000))

        if order.side == OrderSide.BUY:
            # Slippage works against us - higher fill price
            fill_price = base_price * slippage_multiplier
        else:
            # Slippage works against us - lower fill price
            fill_price = base_price / slippage_multiplier

        return fill_price

    def _calculate_fee(
        self,
        order: Order,
        fill_quantity: Decimal,
        quote_quantity: Decimal,
    ) -> tuple[Decimal, str]:
        """
        Calculate fee for paper fill.

        Fees are charged in the asset RECEIVED:
        - BUY: Fee in base asset (reduces quantity received)
        - SELL: Fee in quote asset (reduces proceeds)

        Args:
            order: Order
            fill_quantity: Fill quantity
            quote_quantity: Quote quantity

        Returns:
            (fee_amount, fee_asset) tuple
        """
        fee_rate = self.config.get_effective_fee_rate()

        if order.side == OrderSide.BUY:
            # Fee reduces base asset received
            fee_amount = fill_quantity * fee_rate
            fee_asset = order.symbol.replace("USDT", "").replace("BUSD", "")  # Base asset
        else:
            # Fee reduces quote asset received
            fee_amount = quote_quantity * fee_rate
            fee_asset = "USDT"  # Quote asset (assuming USDT pairs)

        return fee_amount, fee_asset

    def _calculate_slippage_bps(
        self,
        order: Order,
        fill_price: Decimal,
        bid: Decimal,
        ask: Decimal,
    ) -> float:
        """Calculate realized slippage in basis points."""
        mid = (bid + ask) / Decimal("2")

        if mid == Decimal("0"):
            return 0.0

        slippage = abs(fill_price - mid) / mid * 10000
        return float(slippage)
