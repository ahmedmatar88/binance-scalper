"""Slippage simulator for realistic fill modeling in backtests."""

from decimal import Decimal
from typing import Optional

from ..domain.entities import Order, OrderSide, OrderType
from ..ops.config import Config


class SlippageSimulator:
    """
    Simulate realistic slippage for backtest fills.

    Models:
    - Spread crossing (taker always pays spread)
    - Base slippage (latency, adverse selection)
    - Market impact (order size vs book depth)
    """

    def __init__(self, config: Config) -> None:
        """
        Initialize slippage simulator.

        Args:
            config: Application configuration
        """
        self.config = config
        self.base_slippage_bps = config.backtest.base_slippage_bps
        self.impact_coefficient = config.backtest.slippage_impact_coefficient

    def calculate_fill_price(
        self,
        order: Order,
        bid: Decimal,
        ask: Decimal,
        book_depth: Optional[Decimal] = None,
    ) -> Decimal:
        """
        Calculate realistic fill price with slippage.

        Args:
            order: Order to fill
            bid: Current bid price
            ask: Current ask price
            book_depth: Available liquidity (optional, default=large)

        Returns:
            Fill price after slippage
        """
        mid = (bid + ask) / Decimal("2")

        # Base fill price (cross the spread)
        if order.order_type == OrderType.MARKET:
            if order.side == OrderSide.BUY:
                base_price = ask  # Pay ask for market buy
            else:
                base_price = bid  # Receive bid for market sell
        elif order.order_type == OrderType.LIMIT and order.price:
            # Limit order fills at limit price (if it crosses)
            base_price = order.price
        else:
            base_price = mid

        # Calculate slippage
        # Slippage = base + impact
        # Impact = f(order_size / book_depth)

        # Base slippage (always applies)
        base_slippage = self.base_slippage_bps / 10000

        # Market impact (if book depth known)
        impact_slippage = Decimal("0")
        if book_depth and book_depth > Decimal("0"):
            # Simplified impact model: impact ~ (order_notional / book_depth) * coefficient
            order_notional = order.quantity * mid
            impact_ratio = order_notional / book_depth
            impact_slippage = float(impact_ratio) * self.impact_coefficient / 10000

        # Total slippage
        total_slippage = Decimal(str(base_slippage + impact_slippage))

        # Apply slippage (works against trader)
        if order.side == OrderSide.BUY:
            # Slippage increases fill price (pay more)
            fill_price = base_price * (Decimal("1") + total_slippage)
        else:
            # Slippage decreases fill price (receive less)
            fill_price = base_price * (Decimal("1") - total_slippage)

        return fill_price

    def calculate_slippage_bps(
        self,
        fill_price: Decimal,
        mid_price: Decimal,
        side: OrderSide,
    ) -> float:
        """
        Calculate realized slippage in basis points.

        Args:
            fill_price: Actual fill price
            mid_price: Mid price at fill time
            side: Order side

        Returns:
            Slippage in basis points
        """
        if mid_price == Decimal("0"):
            return 0.0

        if side == OrderSide.BUY:
            # Positive slippage = paid more than mid
            slippage = (fill_price - mid_price) / mid_price
        else:
            # Positive slippage = received less than mid
            slippage = (mid_price - fill_price) / mid_price

        return float(slippage * 10000)
