"""Fee model with realistic cost accounting.

CRITICAL: Binance charges fees in the asset you RECEIVE:
- BUY order: fee reduces the base asset you receive
- SELL order: fee reduces the quote asset (USDT) you receive
"""

from decimal import Decimal
from typing import Optional

from ..domain.entities import Fill, OrderSide


class FeeModel:
    """
    Fee model for calculating trading costs.

    Handles:
    - Maker/taker fee rates
    - BNB discount
    - Fee-in-received-asset accounting
    - Slippage estimation
    """

    def __init__(
        self,
        maker_fee_rate: Decimal = Decimal("0.001"),  # 0.1%
        taker_fee_rate: Decimal = Decimal("0.001"),  # 0.1%
        bnb_discount_enabled: bool = False,
        bnb_discount_rate: Decimal = Decimal("0.00075"),  # 0.075%
    ) -> None:
        """
        Initialize fee model.

        Args:
            maker_fee_rate: Maker fee rate (default 0.1%)
            taker_fee_rate: Taker fee rate (default 0.1%)
            bnb_discount_enabled: Whether BNB discount is enabled
            bnb_discount_rate: Fee rate with BNB discount (default 0.075%)
        """
        self.maker_fee_rate = maker_fee_rate
        self.taker_fee_rate = taker_fee_rate
        self.bnb_discount_enabled = bnb_discount_enabled
        self.bnb_discount_rate = bnb_discount_rate

    def get_fee_rate(self, is_maker: bool = False) -> Decimal:
        """
        Get applicable fee rate.

        Args:
            is_maker: True if maker order, False if taker

        Returns:
            Fee rate as decimal (e.g., 0.001 for 0.1%)
        """
        if self.bnb_discount_enabled:
            return self.bnb_discount_rate

        return self.maker_fee_rate if is_maker else self.taker_fee_rate

    def calculate_fee(
        self,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        is_maker: bool = False,
    ) -> tuple[Decimal, str]:
        """
        Calculate fee for a trade.

        CRITICAL: Fee is charged in the asset RECEIVED.

        Args:
            side: Order side (BUY or SELL)
            quantity: Base asset quantity
            price: Execution price
            is_maker: True if maker order

        Returns:
            (fee_amount, fee_asset)
            - For BUY: fee is in base asset (e.g., BTC, ETH)
            - For SELL: fee is in quote asset (e.g., USDT)
        """
        fee_rate = self.get_fee_rate(is_maker)

        if side == OrderSide.BUY:
            # Buying base asset: fee charged in base asset received
            fee_amount = quantity * fee_rate
            fee_asset = "BASE"  # Placeholder; caller should replace with actual symbol
            return fee_amount, fee_asset
        else:
            # Selling base asset: fee charged in quote asset (USDT) received
            quote_quantity = quantity * price
            fee_amount = quote_quantity * fee_rate
            fee_asset = "USDT"
            return fee_amount, fee_asset

    def calculate_net_proceeds(
        self,
        side: OrderSide,
        quantity: Decimal,
        price: Decimal,
        is_maker: bool = False,
    ) -> Decimal:
        """
        Calculate net proceeds/cost after fees.

        Args:
            side: Order side
            quantity: Base asset quantity
            price: Execution price
            is_maker: True if maker order

        Returns:
            Net amount in quote asset (USDT)
            - For BUY: total cost including fees
            - For SELL: net proceeds after fees
        """
        fee_rate = self.get_fee_rate(is_maker)
        quote_quantity = quantity * price

        if side == OrderSide.BUY:
            # Cost is quote spent; fee is on base received, so effective cost is same
            # But we receive less base asset
            return quote_quantity
        else:
            # Proceeds reduced by fee
            return quote_quantity * (Decimal("1") - fee_rate)

    def calculate_roundtrip_cost_bps(self, is_maker_entry: bool = False, is_maker_exit: bool = False) -> float:
        """
        Calculate total round-trip trading cost in basis points.

        Args:
            is_maker_entry: True if entry is maker
            is_maker_exit: True if exit is maker

        Returns:
            Total cost in basis points (1 bps = 0.01%)
        """
        entry_fee_rate = self.get_fee_rate(is_maker_entry)
        exit_fee_rate = self.get_fee_rate(is_maker_exit)

        total_fee_rate = entry_fee_rate + exit_fee_rate
        return float(total_fee_rate * 10000)

    def enrich_fill_with_fees(
        self,
        fill: Fill,
        symbol: str,
        is_maker: bool = False,
    ) -> Fill:
        """
        Enrich a Fill object with fee information.

        Args:
            fill: Fill object (may have partial fee info)
            symbol: Trading symbol (e.g., "BTCUSDT")
            is_maker: True if maker fill

        Returns:
            Fill object with complete fee information
        """
        # If fill already has fee info from exchange, use it
        if fill.fee_amount > Decimal("0"):
            return fill

        # Calculate fee
        fee_amount, fee_asset_type = self.calculate_fee(
            side=fill.side,
            quantity=fill.quantity,
            price=fill.price,
            is_maker=is_maker,
        )

        # Determine actual asset symbol
        if fee_asset_type == "BASE":
            # Extract base asset from symbol (e.g., "BTC" from "BTCUSDT")
            base_asset = symbol.replace("USDT", "").replace("BUSD", "")
            fee_asset = base_asset
        else:
            fee_asset = "USDT"

        # Update fill
        fill.fee_amount = fee_amount
        fill.fee_asset = fee_asset
        fill.commission = fee_amount
        fill.commission_asset = fee_asset
        fill.is_maker = is_maker

        return fill

    def estimate_slippage(
        self,
        notional: Decimal,
        spread_bps: float,
        base_slippage_bps: float = 2.0,
        impact_coefficient: float = 0.1,
    ) -> float:
        """
        Estimate slippage for a trade.

        Slippage = spread_crossing + base_slippage + impact_slippage

        Args:
            notional: Notional value of trade (USD)
            spread_bps: Current spread in basis points
            base_slippage_bps: Base slippage in basis points
            impact_coefficient: Coefficient for market impact

        Returns:
            Estimated slippage in basis points
        """
        # Taker always crosses the spread
        spread_cost = spread_bps

        # Base slippage (latency, adverse selection)
        base = base_slippage_bps

        # Market impact (increases with size)
        # Simple linear model; could be more sophisticated
        impact = impact_coefficient * float(notional) / 1000.0

        total_slippage_bps = spread_cost + base + impact
        return total_slippage_bps

    def calculate_minimum_edge_bps(
        self,
        notional: Decimal,
        spread_bps: float,
        base_slippage_bps: float = 2.0,
        safety_buffer_bps: float = 5.0,
        is_maker_entry: bool = False,
        is_maker_exit: bool = False,
    ) -> float:
        """
        Calculate minimum required edge to be profitable.

        Minimum edge = fees + slippage + safety buffer

        Args:
            notional: Trade notional value (USD)
            spread_bps: Current spread in basis points
            base_slippage_bps: Base slippage estimate
            safety_buffer_bps: Additional safety buffer
            is_maker_entry: True if entry is maker
            is_maker_exit: True if exit is maker

        Returns:
            Minimum required edge in basis points
        """
        # Round-trip fees
        fees_bps = self.calculate_roundtrip_cost_bps(is_maker_entry, is_maker_exit)

        # Slippage (entry + exit)
        entry_slippage_bps = self.estimate_slippage(notional, spread_bps, base_slippage_bps)
        exit_slippage_bps = self.estimate_slippage(notional, spread_bps, base_slippage_bps)
        total_slippage_bps = entry_slippage_bps + exit_slippage_bps

        # Total required edge
        min_edge_bps = fees_bps + total_slippage_bps + safety_buffer_bps

        return min_edge_bps

    def passes_profitability_filter(
        self,
        expected_move_bps: float,
        notional: Decimal,
        spread_bps: float,
        min_edge_bps: Optional[float] = None,
    ) -> tuple[bool, float, str]:
        """
        Check if a trade passes profitability filter.

        Args:
            expected_move_bps: Expected price move in basis points
            notional: Trade notional value
            spread_bps: Current spread in basis points
            min_edge_bps: Override minimum edge requirement

        Returns:
            (passes, required_edge_bps, reason)
        """
        required_edge = min_edge_bps or self.calculate_minimum_edge_bps(
            notional=notional,
            spread_bps=spread_bps,
        )

        passes = expected_move_bps >= required_edge

        if not passes:
            reason = (
                f"Expected move ({expected_move_bps:.1f} bps) < "
                f"required edge ({required_edge:.1f} bps)"
            )
        else:
            reason = "Edge filter passed"

        return passes, required_edge, reason
