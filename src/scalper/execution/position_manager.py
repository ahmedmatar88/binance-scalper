"""Position manager - tracks open positions and manages exits."""

from datetime import datetime
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..domain.entities import Fill, OrderSide, Position, Trade
from ..ops.metrics import MetricsCollector


class PositionManager:
    """
    Position manager - tracks open positions and calculates P&L.

    Responsibilities:
    1. Maintain current positions per symbol
    2. Update positions on fills
    3. Calculate unrealized P&L
    4. Create Trade entities on position close
    5. Track position-level metrics (MAE, MFE)
    """

    def __init__(
        self,
        run_id: str,
        strategy_name: str,
        metrics: Optional[MetricsCollector] = None,
    ) -> None:
        """
        Initialize position manager.

        Args:
            run_id: Current run ID
            strategy_name: Strategy name
            metrics: Metrics collector
        """
        self.run_id = run_id
        self.strategy_name = strategy_name
        self.metrics = metrics or MetricsCollector()

        # Active positions per symbol
        self.positions: dict[str, Position] = {}

        # Completed trades
        self.completed_trades: list[Trade] = []

    def process_fill(self, fill: Fill) -> Optional[Trade]:
        """
        Process fill and update positions.

        Args:
            fill: Fill to process

        Returns:
            Trade entity if position was closed, None otherwise
        """
        symbol = fill.symbol
        position = self.positions.get(symbol)

        if position is None or not position.is_open:
            # Opening a new position
            return self._open_position(fill)
        else:
            # Check if this is closing the position or adding to it
            if fill.side != position.side:
                # Closing position
                return self._close_position(position, fill)
            else:
                # Adding to position (averaging)
                return self._add_to_position(position, fill)

    def _open_position(self, fill: Fill) -> None:
        """
        Open new position from fill.

        Args:
            fill: Opening fill
        """
        symbol = fill.symbol

        # Calculate entry price and cost basis
        entry_price = fill.price
        total_cost = fill.quote_quantity + fill.fee_amount  # Cost includes fees

        position = Position(
            symbol=symbol,
            side=fill.side,
            quantity=fill.quantity,
            entry_price=entry_price,
            current_price=fill.price,
            total_cost=total_cost,
            total_fees_paid=fill.fee_amount,
            realized_pnl=Decimal("0"),
            unrealized_pnl=Decimal("0"),
            opened_at=fill.timestamp,
            strategy_name=self.strategy_name,
            run_id=self.run_id,
            fills=[fill],
        )

        self.positions[symbol] = position

        logger.info(
            f"Position opened: {symbol} {fill.side.value} {fill.quantity} @ {entry_price}",
            extra={
                "position_id": position.position_id,
                "symbol": symbol,
                "side": fill.side.value,
                "quantity": str(fill.quantity),
                "entry_price": str(entry_price),
            },
        )

        self.metrics.positions_opened.labels(symbol=symbol, side=fill.side.value).inc()

        return None

    def _add_to_position(self, position: Position, fill: Fill) -> None:
        """
        Add to existing position (averaging).

        Args:
            position: Existing position
            fill: New fill adding to position
        """
        # Update quantity
        old_quantity = position.quantity
        new_quantity = old_quantity + fill.quantity

        # Update average entry price (cost-weighted)
        old_cost = position.total_cost
        new_cost = fill.quote_quantity + fill.fee_amount
        total_cost = old_cost + new_cost

        position.entry_price = total_cost / new_quantity
        position.quantity = new_quantity
        position.total_cost = total_cost
        position.total_fees_paid += fill.fee_amount
        position.fills.append(fill)
        position.updated_at = datetime.utcnow()

        logger.info(
            f"Position increased: {position.symbol} {old_quantity} → {new_quantity}",
            extra={
                "position_id": position.position_id,
                "old_quantity": str(old_quantity),
                "new_quantity": str(new_quantity),
                "new_entry_price": str(position.entry_price),
            },
        )

        return None

    def _close_position(self, position: Position, fill: Fill) -> Trade:
        """
        Close position with fill.

        Args:
            position: Position to close
            fill: Closing fill

        Returns:
            Trade entity representing the round trip
        """
        symbol = position.symbol

        # Calculate realized P&L
        if position.side == OrderSide.BUY:
            # Long position: profit = (exit_price - entry_price) * quantity
            gross_pnl = (fill.price - position.entry_price) * position.quantity
        else:
            # Short position: profit = (entry_price - exit_price) * quantity
            gross_pnl = (position.entry_price - fill.price) * position.quantity

        # Net P&L = gross - total fees (entry + exit)
        total_fees = position.total_fees_paid + fill.fee_amount
        net_pnl = gross_pnl - total_fees

        # Create Trade entity
        hold_duration = (fill.timestamp - position.opened_at).total_seconds()

        trade = Trade(
            symbol=symbol,
            side=position.side,
            entry_price=position.entry_price,
            exit_price=fill.price,
            quantity=position.quantity,
            gross_pnl=gross_pnl,
            fees_paid=total_fees,
            net_pnl=net_pnl,
            entry_time=position.opened_at,
            exit_time=fill.timestamp,
            hold_duration_seconds=hold_duration,
            return_percent=float((net_pnl / position.total_cost) * 100),
            mae=position.max_adverse_excursion,
            strategy_name=self.strategy_name,
            run_id=self.run_id,
            entry_reason=position.metadata.get("entry_reason", ""),
            exit_reason=fill.metadata.get("exit_reason", ""),
            fills=position.fills + [fill],
        )

        # Update position
        position.closed_at = fill.timestamp
        position.realized_pnl = net_pnl
        position.fills.append(fill)

        # Remove from active positions
        del self.positions[symbol]

        # Store completed trade
        self.completed_trades.append(trade)

        # Update metrics
        self.metrics.positions_closed.labels(symbol=symbol).inc()

        if trade.is_winner:
            self.metrics.trades_wins.labels(symbol=symbol).inc()
            self.metrics.pnl_realized.labels(symbol=symbol).inc(float(net_pnl))
        else:
            self.metrics.trades_losses.labels(symbol=symbol).inc()
            self.metrics.pnl_realized.labels(symbol=symbol).dec(float(abs(net_pnl)))

        self.metrics.fees_paid_total.labels(symbol=symbol).inc(float(total_fees))

        logger.info(
            f"Position closed: {symbol} PnL=${net_pnl:.2f} ({trade.return_percent:.2f}%)",
            extra={
                "trade_id": trade.trade_id,
                "symbol": symbol,
                "gross_pnl": str(gross_pnl),
                "fees_paid": str(total_fees),
                "net_pnl": str(net_pnl),
                "return_pct": trade.return_percent,
                "hold_duration_sec": hold_duration,
            },
        )

        return trade

    def update_mark_price(self, symbol: str, price: Decimal) -> None:
        """
        Update position mark price and unrealized P&L.

        Args:
            symbol: Trading symbol
            price: Current mark price
        """
        position = self.positions.get(symbol)

        if position and position.is_open:
            position.update_unrealized_pnl(price)

            # Update metrics
            self.metrics.pnl_unrealized.labels(symbol=symbol).set(
                float(position.unrealized_pnl)
            )

    def get_position(self, symbol: str) -> Optional[Position]:
        """Get current position for symbol."""
        return self.positions.get(symbol)

    def get_all_positions(self) -> list[Position]:
        """Get all open positions."""
        return list(self.positions.values())

    def get_total_position_value(self) -> Decimal:
        """Get total notional value of all positions."""
        return sum(pos.notional_value for pos in self.positions.values())

    def get_position_count(self) -> int:
        """Get count of open positions."""
        return len(self.positions)

    def get_trades(self) -> list[Trade]:
        """Get all completed trades."""
        return self.completed_trades

    def get_trade_stats(self) -> dict:
        """
        Get trade statistics.

        Returns:
            Dict with win rate, avg win/loss, profit factor, etc.
        """
        if not self.completed_trades:
            return {
                "total_trades": 0,
                "win_rate": 0.0,
                "avg_win": 0.0,
                "avg_loss": 0.0,
                "profit_factor": 0.0,
                "total_pnl": 0.0,
                "total_fees": 0.0,
            }

        winners = [t for t in self.completed_trades if t.is_winner]
        losers = [t for t in self.completed_trades if not t.is_winner]

        total_wins = sum(float(t.net_pnl) for t in winners)
        total_losses = abs(sum(float(t.net_pnl) for t in losers))

        return {
            "total_trades": len(self.completed_trades),
            "win_count": len(winners),
            "loss_count": len(losers),
            "win_rate": len(winners) / len(self.completed_trades) if self.completed_trades else 0.0,
            "avg_win": total_wins / len(winners) if winners else 0.0,
            "avg_loss": total_losses / len(losers) if losers else 0.0,
            "profit_factor": total_wins / total_losses if total_losses > 0 else float("inf"),
            "total_pnl": sum(float(t.net_pnl) for t in self.completed_trades),
            "total_fees": sum(float(t.fees_paid) for t in self.completed_trades),
        }
