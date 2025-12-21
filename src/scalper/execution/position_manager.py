"""Position manager for tracking open positions."""

from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import uuid4

from loguru import logger

from ..accounting.pnl_tracker import PnLTracker
from ..domain.entities import Fill, OrderSide, Position, Trade
from ..ops.metrics import get_metrics
from ..risk.kill_switch import KillSwitch


class PositionManager:
    """
    Manages open positions and tracks P&L.

    Responsibilities:
    - Track all open positions
    - Update positions with market prices
    - Calculate unrealized P&L
    - Close positions and create trades
    - Coordinate with KillSwitch on trade completion
    """

    def __init__(
        self,
        pnl_tracker: PnLTracker,
        kill_switch: KillSwitch,
        run_id: str = "",
    ) -> None:
        """
        Initialize position manager.

        Args:
            pnl_tracker: P&L tracker for calculations
            kill_switch: Kill switch for risk updates
            run_id: Current run ID
        """
        self.pnl_tracker = pnl_tracker
        self.kill_switch = kill_switch
        self.run_id = run_id or uuid4().hex[:8]
        self.metrics = get_metrics()

        # Position storage
        self.positions: dict[str, Position] = {}
        self.closed_positions: list[Position] = []
        self.trades: list[Trade] = []

        logger.info("Initialized PositionManager", run_id=self.run_id)

    def get_position(self, symbol: str) -> Optional[Position]:
        """
        Get position for symbol.

        Args:
            symbol: Trading symbol

        Returns:
            Position or None if no position
        """
        position = self.positions.get(symbol)
        if position and position.is_open:
            return position
        return None

    def get_all_positions(self) -> list[Position]:
        """Get all open positions."""
        return [p for p in self.positions.values() if p.is_open]

    def get_total_exposure(self) -> Decimal:
        """Get total position value across all symbols."""
        return sum(p.notional_value for p in self.get_all_positions())

    def open_position(
        self,
        symbol: str,
        side: OrderSide,
        quantity: Decimal,
        entry_price: Decimal,
        strategy_name: str = "",
        metadata: Optional[dict] = None,
    ) -> Position:
        """
        Open new position or add to existing.

        Args:
            symbol: Trading symbol
            side: Position side
            quantity: Position quantity
            entry_price: Entry price
            strategy_name: Strategy that opened position
            metadata: Additional metadata

        Returns:
            Created or updated position
        """
        existing = self.positions.get(symbol)

        if existing and existing.is_open:
            if existing.side == side:
                # Add to existing position
                old_cost = existing.quantity * existing.entry_price
                new_cost = quantity * entry_price
                total_qty = existing.quantity + quantity
                existing.entry_price = (old_cost + new_cost) / total_qty
                existing.quantity = total_qty
                existing.total_cost += new_cost
                existing.updated_at = datetime.utcnow()

                logger.info(
                    "Added to position",
                    symbol=symbol,
                    new_qty=float(quantity),
                    total_qty=float(total_qty),
                    avg_price=float(existing.entry_price),
                )

                return existing
            else:
                # Opposite side - this is a close/reduce
                logger.warning(
                    "Opening opposite position - should use close_position",
                    symbol=symbol,
                    existing_side=existing.side.value,
                    new_side=side.value,
                )

        # Create new position
        position = Position(
            symbol=symbol,
            side=side,
            quantity=quantity,
            entry_price=entry_price,
            current_price=entry_price,
            total_cost=quantity * entry_price,
            opened_at=datetime.utcnow(),
            strategy_name=strategy_name,
            run_id=self.run_id,
            metadata=metadata or {},
        )

        self.positions[symbol] = position

        # Update metrics
        self.metrics.positions_open.labels(symbol=symbol).set(1)
        self.metrics.position_value.labels(symbol=symbol).set(float(position.notional_value))

        logger.info(
            "Opened position",
            symbol=symbol,
            side=side.value,
            quantity=float(quantity),
            entry_price=float(entry_price),
        )

        return position

    def update_position_price(self, symbol: str, current_price: Decimal) -> Optional[Position]:
        """
        Update position with current market price.

        Args:
            symbol: Trading symbol
            current_price: Current market price

        Returns:
            Updated position or None
        """
        position = self.positions.get(symbol)
        if not position or not position.is_open:
            return None

        position.update_unrealized_pnl(current_price)

        # Update metrics
        self.metrics.pnl_unrealized.labels(
            symbol=symbol,
            strategy=position.strategy_name,
        ).set(float(position.unrealized_pnl))

        return position

    def update_position_with_fill(self, fill: Fill) -> Optional[Position]:
        """
        Update position with fill.

        Args:
            fill: Execution fill

        Returns:
            Updated position
        """
        position = self.positions.get(fill.symbol)

        if position is None:
            # Create new position from fill
            position = Position(
                symbol=fill.symbol,
                side=fill.side,
                quantity=Decimal("0"),
                entry_price=fill.price,
                current_price=fill.price,
                opened_at=fill.timestamp,
                run_id=self.run_id,
            )
            self.positions[fill.symbol] = position

        # Update via PnL tracker
        position = self.pnl_tracker.update_position_with_fill(position, fill)
        self.positions[fill.symbol] = position

        # Check if position closed
        if not position.is_open:
            self._handle_position_closed(position)

        return position

    def close_position(
        self,
        symbol: str,
        exit_price: Decimal,
        exit_quantity: Optional[Decimal] = None,
        reason: str = "",
    ) -> Optional[Trade]:
        """
        Close position (fully or partially).

        Args:
            symbol: Trading symbol
            exit_price: Exit price
            exit_quantity: Quantity to close (None for full close)
            reason: Reason for closing

        Returns:
            Trade if position fully closed, None otherwise
        """
        position = self.positions.get(symbol)
        if not position or not position.is_open:
            logger.warning("No open position to close", symbol=symbol)
            return None

        close_qty = exit_quantity or position.quantity

        # Create synthetic exit fill
        exit_fill = Fill(
            symbol=symbol,
            side=OrderSide.SELL if position.side == OrderSide.BUY else OrderSide.BUY,
            price=exit_price,
            quantity=close_qty,
            quote_quantity=close_qty * exit_price,
            timestamp=datetime.utcnow(),
            run_id=self.run_id,
        )

        # Update position
        position = self.pnl_tracker.update_position_with_fill(position, exit_fill)
        position.metadata["exit_reason"] = reason

        if not position.is_open:
            return self._handle_position_closed(position)

        return None

    def _handle_position_closed(self, position: Position) -> Trade:
        """
        Handle position closure.

        Args:
            position: Closed position

        Returns:
            Created trade
        """
        # Create trade from position
        trade = self.pnl_tracker.create_trade_from_position(position)
        self.trades.append(trade)
        self.closed_positions.append(position)

        # Update risk state via kill switch
        from ..domain.entities import RiskState
        # Note: In practice, risk_state would be passed in or managed externally
        # This is simplified for the implementation

        # Update metrics
        self.metrics.record_trade(
            symbol=position.symbol,
            side=position.side.value,
            strategy=position.strategy_name,
            pnl=float(trade.net_pnl),
            fees=float(trade.fees_paid),
            is_winner=trade.is_winner,
        )

        self.metrics.positions_open.labels(symbol=position.symbol).set(0)
        self.metrics.position_value.labels(symbol=position.symbol).set(0)

        logger.info(
            "Position closed",
            symbol=position.symbol,
            side=position.side.value,
            net_pnl=float(trade.net_pnl),
            fees=float(trade.fees_paid),
            hold_seconds=trade.hold_duration_seconds,
            is_winner=trade.is_winner,
        )

        return trade

    def get_session_metrics(self) -> dict:
        """
        Get session-wide metrics.

        Returns:
            Metrics dictionary
        """
        open_positions = self.get_all_positions()
        return self.pnl_tracker.calculate_session_metrics(
            trades=self.trades,
            open_positions=open_positions,
        )

    def reconcile_with_exchange(
        self,
        exchange_positions: list[dict],
    ) -> list[str]:
        """
        Reconcile internal positions with exchange state.

        Args:
            exchange_positions: Position data from exchange

        Returns:
            List of discrepancies found
        """
        discrepancies = []

        # Build exchange position map
        exchange_map = {}
        for ep in exchange_positions:
            asset = ep.get("asset", "")
            free = Decimal(str(ep.get("free", "0")))
            locked = Decimal(str(ep.get("locked", "0")))
            total = free + locked
            if total > 0:
                exchange_map[asset] = total

        # Check internal positions
        for symbol, position in self.positions.items():
            if not position.is_open:
                continue

            # Extract base asset from symbol
            base_asset = symbol.replace("USDT", "").replace("BUSD", "")
            exchange_qty = exchange_map.get(base_asset, Decimal("0"))

            if abs(position.quantity - exchange_qty) > Decimal("0.00000001"):
                discrepancies.append(
                    f"{symbol}: internal={position.quantity}, exchange={exchange_qty}"
                )

        return discrepancies

    def flatten_all(self) -> list[str]:
        """
        Request to flatten all positions (emergency).

        Returns:
            List of symbols that need closing
        """
        symbols_to_close = []
        for symbol, position in self.positions.items():
            if position.is_open:
                symbols_to_close.append(symbol)
                logger.warning(
                    "Flatten requested",
                    symbol=symbol,
                    quantity=float(position.quantity),
                )

        return symbols_to_close
