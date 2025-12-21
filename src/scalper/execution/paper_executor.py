"""Paper trading executor for simulated order execution."""

import asyncio
import random
from datetime import datetime
from decimal import Decimal
from typing import Callable, Optional
from uuid import uuid4

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..accounting.pnl_tracker import PnLTracker
from ..domain.entities import Fill, Order, OrderIntent, OrderSide, OrderStatus, OrderType, Position, Trade
from ..ops.config import ExecutionConfig
from ..ops.metrics import get_metrics


class PaperExecutor:
    """
    Paper trading executor that simulates order execution.

    Features:
    - Simulates fills based on current bid/ask
    - Models slippage realistically
    - Tracks positions and P&L
    - Identical interface to live execution

    Used for validating strategies on live market data
    without risking real capital.
    """

    def __init__(
        self,
        fee_model: FeeModel,
        pnl_tracker: PnLTracker,
        config: ExecutionConfig,
        run_id: str = "",
        initial_capital: Decimal = Decimal("1000"),
    ) -> None:
        """
        Initialize paper executor.

        Args:
            fee_model: Fee model for cost calculations
            pnl_tracker: P&L tracker for position updates
            config: Execution configuration
            run_id: Current run ID
            initial_capital: Starting capital (USDT)
        """
        self.fee_model = fee_model
        self.pnl_tracker = pnl_tracker
        self.config = config
        self.run_id = run_id or uuid4().hex[:8]
        self.metrics = get_metrics()

        # Paper trading state
        self.initial_capital = initial_capital
        self.available_capital = initial_capital
        self.positions: dict[str, Position] = {}
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        self.trades: list[Trade] = []

        # Current market prices (updated by bot)
        self.current_prices: dict[str, dict] = {}  # symbol -> {bid, ask, timestamp}

        # Simulation settings
        self.fill_delay_ms = config.paper_fill_delay_ms
        self.slippage_bps = config.paper_slippage_bps

        # Callbacks
        self.fill_callbacks: list[Callable[[Fill, Optional[Position]], None]] = []

        logger.info(
            "Initialized PaperExecutor",
            run_id=self.run_id,
            initial_capital=float(initial_capital),
            fill_delay_ms=self.fill_delay_ms,
            slippage_bps=self.slippage_bps,
        )

    def register_fill_callback(
        self, callback: Callable[[Fill, Optional[Position]], None]
    ) -> None:
        """Register callback for fill notifications."""
        self.fill_callbacks.append(callback)

    def update_price(
        self,
        symbol: str,
        bid: Decimal,
        ask: Decimal,
        timestamp: Optional[datetime] = None,
    ) -> None:
        """
        Update current market price for symbol.

        Args:
            symbol: Trading symbol
            bid: Best bid price
            ask: Best ask price
            timestamp: Price timestamp
        """
        self.current_prices[symbol] = {
            "bid": bid,
            "ask": ask,
            "mid": (bid + ask) / 2,
            "spread_bps": float((ask - bid) / bid * 10000),
            "timestamp": timestamp or datetime.utcnow(),
        }

        # Update unrealized P&L for any open position
        if symbol in self.positions and self.positions[symbol].is_open:
            self.positions[symbol].update_unrealized_pnl((bid + ask) / 2)

    async def execute(self, intent: OrderIntent) -> Optional[Fill]:
        """
        Execute order intent (simulated).

        Args:
            intent: Validated order intent

        Returns:
            Fill if executed, None if failed
        """
        symbol = intent.symbol

        # Get current price
        price_data = self.current_prices.get(symbol)
        if not price_data:
            logger.warning("No price data for symbol", symbol=symbol)
            return None

        # Create order
        order = self._create_order(intent)
        self.orders[order.client_order_id] = order

        logger.info(
            "Paper executing order",
            client_order_id=order.client_order_id,
            symbol=symbol,
            side=order.side.value,
            quantity=float(order.quantity),
        )

        # Simulate network delay
        if self.fill_delay_ms > 0:
            await asyncio.sleep(self.fill_delay_ms / 1000)

        # Calculate fill price with slippage
        fill_price = self._calculate_fill_price(
            side=order.side,
            bid=price_data["bid"],
            ask=price_data["ask"],
        )

        # Check if we have enough capital
        notional = order.quantity * fill_price
        if order.side == OrderSide.BUY:
            if notional > self.available_capital:
                order.status = OrderStatus.REJECTED
                order.metadata["rejection_reason"] = "Insufficient capital"
                logger.warning(
                    "Order rejected: insufficient capital",
                    required=float(notional),
                    available=float(self.available_capital),
                )
                return None

        # Create fill
        fill = self._create_fill(order, fill_price)
        self.fills.append(fill)

        # Update order status
        order.status = OrderStatus.FILLED
        order.filled_quantity = order.quantity
        order.remaining_quantity = Decimal("0")
        order.updated_at = fill.timestamp

        # Update position
        position = self._update_position(fill)

        # Update capital
        if fill.side == OrderSide.BUY:
            self.available_capital -= fill.quote_quantity
        else:
            # Account for fees on sell
            net_proceeds = fill.quote_quantity - fill.fee_amount
            self.available_capital += net_proceeds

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
            "Paper fill executed",
            fill_id=fill.fill_id,
            symbol=symbol,
            side=fill.side.value,
            price=float(fill.price),
            quantity=float(fill.quantity),
            fee=float(fill.fee_amount),
        )

        return fill

    def _create_order(self, intent: OrderIntent) -> Order:
        """Create order from intent."""
        client_order_id = f"paper_{uuid4().hex[:16]}"

        return Order(
            client_order_id=client_order_id,
            exchange_order_id=f"sim_{uuid4().hex[:8]}",
            symbol=intent.symbol,
            side=intent.side,
            order_type=intent.order_type if isinstance(intent.order_type, OrderType) else OrderType(intent.order_type),
            quantity=intent.quantity,
            price=intent.price,
            status=OrderStatus.NEW,
            reason=intent.reason,
            run_id=self.run_id,
            metadata={
                **intent.metadata,
                "paper_mode": True,
            },
        )

    def _calculate_fill_price(
        self,
        side: OrderSide,
        bid: Decimal,
        ask: Decimal,
    ) -> Decimal:
        """
        Calculate fill price with slippage.

        Args:
            side: Order side
            bid: Current bid
            ask: Current ask

        Returns:
            Simulated fill price
        """
        # Add random slippage
        slippage_factor = Decimal(str(self.slippage_bps / 10000))
        random_factor = Decimal(str(random.uniform(0.5, 1.5)))
        slippage = slippage_factor * random_factor

        if side == OrderSide.BUY:
            # Buy at ask + slippage
            fill_price = ask * (1 + slippage)
        else:
            # Sell at bid - slippage
            fill_price = bid * (1 - slippage)

        return fill_price

    def _create_fill(self, order: Order, fill_price: Decimal) -> Fill:
        """Create fill from order."""
        quote_quantity = order.quantity * fill_price

        # Calculate fee
        fee_amount, fee_asset = self.fee_model.calculate_fee(
            side=order.side,
            quantity=order.quantity,
            price=fill_price,
            is_maker=False,  # Paper trades are always taker
        )

        # Determine actual fee asset
        if fee_asset == "BASE":
            base_asset = order.symbol.replace("USDT", "").replace("BUSD", "")
            fee_asset = base_asset

        fill = Fill(
            fill_id=uuid4().hex,
            trade_id=f"paper_{uuid4().hex[:8]}",
            order_id=order.exchange_order_id or "",
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            price=fill_price,
            quantity=order.quantity,
            quote_quantity=quote_quantity,
            fee_amount=fee_amount,
            fee_asset=fee_asset,
            commission=fee_amount,
            commission_asset=fee_asset,
            timestamp=datetime.utcnow(),
            is_buyer=order.side == OrderSide.BUY,
            is_maker=False,
            run_id=self.run_id,
            metadata={"paper_mode": True},
        )

        return fill

    def _update_position(self, fill: Fill) -> Position:
        """Update position with fill."""
        symbol = fill.symbol
        position = self.positions.get(symbol)

        if position is None or not position.is_open:
            # Create new position
            position = Position(
                symbol=symbol,
                side=fill.side,
                quantity=Decimal("0"),
                entry_price=fill.price,
                current_price=fill.price,
                opened_at=fill.timestamp,
                run_id=self.run_id,
                metadata={"paper_mode": True},
            )
            self.positions[symbol] = position

        # Update via P&L tracker
        position = self.pnl_tracker.update_position_with_fill(position, fill)
        self.positions[symbol] = position

        # Check if position closed
        if not position.is_open:
            trade = self.pnl_tracker.create_trade_from_position(position)
            self.trades.append(trade)

            # Update metrics
            self.metrics.record_trade(
                symbol=symbol,
                side=position.side.value,
                strategy=position.strategy_name,
                pnl=float(trade.net_pnl),
                fees=float(trade.fees_paid),
                is_winner=trade.is_winner,
            )

            logger.info(
                "Paper position closed",
                symbol=symbol,
                net_pnl=float(trade.net_pnl),
                fees=float(trade.fees_paid),
                is_winner=trade.is_winner,
            )

        return position

    def get_position(self, symbol: str) -> Optional[Position]:
        """Get position for symbol."""
        pos = self.positions.get(symbol)
        return pos if pos and pos.is_open else None

    def get_all_positions(self) -> list[Position]:
        """Get all open positions."""
        return [p for p in self.positions.values() if p.is_open]

    def get_equity(self) -> Decimal:
        """
        Calculate current equity (capital + unrealized P&L).

        Returns:
            Current equity in USDT
        """
        unrealized = sum(
            p.unrealized_pnl for p in self.positions.values() if p.is_open
        )
        return self.available_capital + unrealized

    def get_session_metrics(self) -> dict:
        """Get paper trading session metrics."""
        metrics = self.pnl_tracker.calculate_session_metrics(
            trades=self.trades,
            open_positions=self.get_all_positions(),
        )

        # Add paper-specific metrics
        metrics["initial_capital"] = self.initial_capital
        metrics["available_capital"] = self.available_capital
        metrics["current_equity"] = self.get_equity()
        metrics["return_pct"] = float(
            (self.get_equity() - self.initial_capital) / self.initial_capital * 100
        )

        return metrics

    def reset(self) -> None:
        """Reset paper trading state."""
        self.available_capital = self.initial_capital
        self.positions.clear()
        self.orders.clear()
        self.fills.clear()
        self.trades.clear()
        self.current_prices.clear()

        logger.info("Paper executor reset", initial_capital=float(self.initial_capital))
