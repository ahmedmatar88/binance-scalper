"""P&L tracking with fee-in-received-asset handling."""

from decimal import Decimal
from typing import Optional

from ..domain.entities import Fill, OrderSide, Position, Trade
from .fee_model import FeeModel


class PnLTracker:
    """
    P&L tracker for positions and trades.

    Correctly handles:
    - Fee-in-received-asset accounting
    - Average cost basis calculation
    - Realized vs unrealized P&L
    - Trade metrics
    """

    def __init__(self, fee_model: FeeModel) -> None:
        """
        Initialize P&L tracker.

        Args:
            fee_model: Fee model for cost calculations
        """
        self.fee_model = fee_model

    def calculate_fill_net_proceeds(self, fill: Fill) -> Decimal:
        """
        Calculate net proceeds from a fill after fees.

        Args:
            fill: Fill object

        Returns:
            Net amount:
            - For BUY: net base quantity received (after fee deduction)
            - For SELL: net quote proceeds (after fee deduction)
        """
        if fill.side == OrderSide.BUY:
            # Fee reduces base asset received
            # Check if fee was in base asset
            base_symbol = fill.symbol.replace("USDT", "").replace("BUSD", "")
            if fill.fee_asset == base_symbol:
                return fill.quantity - fill.fee_amount
            else:
                # Fee was in BNB or other asset, base quantity unchanged
                return fill.quantity
        else:
            # Fee reduces quote proceeds
            if fill.fee_asset in ("USDT", "BUSD"):
                return fill.quote_quantity - fill.fee_amount
            else:
                # Fee in BNB or other
                return fill.quote_quantity

    def update_position_with_fill(self, position: Position, fill: Fill) -> Position:
        """
        Update position with a new fill.

        Handles:
        - Adding to position (entry or add)
        - Reducing position (exit or reduce)
        - Cost basis calculation
        - Fee tracking

        Args:
            position: Current position
            fill: New fill to apply

        Returns:
            Updated position
        """
        # Add fill to position history
        position.fills.append(fill)
        position.updated_at = fill.timestamp

        # Track fees
        # Fee value in USDT terms (approximate if fee is in base asset)
        if fill.fee_asset in ("USDT", "BUSD"):
            fee_usdt = fill.fee_amount
        else:
            # Fee in base asset, convert to USDT
            fee_usdt = fill.fee_amount * fill.price

        position.total_fees_paid += fee_usdt

        # Determine if this is entry (same side) or exit (opposite side)
        if fill.side == position.side:
            # Adding to position
            self._add_to_position(position, fill)
        else:
            # Reducing/closing position
            self._reduce_position(position, fill)

        return position

    def _add_to_position(self, position: Position, fill: Fill) -> None:
        """Add fill to position (entry or increase)."""
        # Calculate new average entry price
        old_cost = position.quantity * position.entry_price
        new_cost = fill.quantity * fill.price

        total_quantity = position.quantity + fill.quantity
        if total_quantity > Decimal("0"):
            position.entry_price = (old_cost + new_cost) / total_quantity

        position.quantity = total_quantity
        position.total_cost += new_cost

    def _reduce_position(self, position: Position, fill: Fill) -> None:
        """Reduce/close position (exit)."""
        # Calculate realized P&L on this fill
        exit_proceeds = fill.quantity * fill.price
        exit_cost_basis = fill.quantity * position.entry_price

        # Realized P&L before fees
        if position.side == OrderSide.BUY:
            # Long position: sell to close
            gross_pnl = exit_proceeds - exit_cost_basis
        else:
            # Short position: buy to close (not typical in spot)
            gross_pnl = exit_cost_basis - exit_proceeds

        # Fees on this exit reduce realized P&L
        if fill.fee_asset in ("USDT", "BUSD"):
            fee_cost = fill.fee_amount
        else:
            fee_cost = fill.fee_amount * fill.price

        net_pnl = gross_pnl - fee_cost
        position.realized_pnl += net_pnl

        # Reduce position quantity
        position.quantity -= fill.quantity
        if position.quantity < Decimal("0"):
            position.quantity = Decimal("0")

        # If position closed, mark it
        if position.quantity == Decimal("0"):
            position.closed_at = fill.timestamp
            position.unrealized_pnl = Decimal("0")

    def create_trade_from_position(self, position: Position) -> Trade:
        """
        Create a Trade entity from a closed position.

        Args:
            position: Closed position

        Returns:
            Trade object with complete metrics
        """
        # Find entry and exit fills
        entry_fills = [f for f in position.fills if f.side == position.side]
        exit_fills = [f for f in position.fills if f.side != position.side]

        # Calculate weighted average prices
        entry_qty = sum((f.quantity for f in entry_fills), Decimal("0"))
        exit_qty = sum((f.quantity for f in exit_fills), Decimal("0"))

        if entry_qty > Decimal("0"):
            entry_price = sum(
                (f.quantity * f.price for f in entry_fills), Decimal("0")
            ) / entry_qty
        else:
            entry_price = Decimal("0")

        if exit_qty > Decimal("0"):
            exit_price = sum(
                (f.quantity * f.price for f in exit_fills), Decimal("0")
            ) / exit_qty
        else:
            exit_price = Decimal("0")

        # Timing
        entry_time = entry_fills[0].timestamp if entry_fills else position.opened_at
        exit_time = position.closed_at or exit_fills[-1].timestamp if exit_fills else position.updated_at
        hold_duration = (exit_time - entry_time).total_seconds()

        # P&L calculation
        quantity = min(entry_qty, exit_qty)  # Traded quantity

        if position.side == OrderSide.BUY:
            gross_pnl = (exit_price - entry_price) * quantity
        else:
            gross_pnl = (entry_price - exit_price) * quantity

        net_pnl = position.realized_pnl
        fees_paid = position.total_fees_paid

        # Return percent
        if position.total_cost > Decimal("0"):
            return_percent = float((net_pnl / position.total_cost) * 100)
        else:
            return_percent = 0.0

        # Create trade
        trade = Trade(
            symbol=position.symbol,
            side=position.side,
            entry_price=entry_price,
            exit_price=exit_price,
            quantity=quantity,
            gross_pnl=gross_pnl,
            fees_paid=fees_paid,
            net_pnl=net_pnl,
            entry_time=entry_time,
            exit_time=exit_time,
            hold_duration_seconds=hold_duration,
            return_percent=return_percent,
            mae=position.max_adverse_excursion,
            mfe=Decimal("0"),  # Not tracked currently
            strategy_name=position.strategy_name,
            run_id=position.run_id,
            entry_reason=position.metadata.get("entry_reason", ""),
            exit_reason=position.metadata.get("exit_reason", ""),
            fills=position.fills.copy(),
            metadata=position.metadata.copy(),
        )

        return trade

    def calculate_session_metrics(
        self,
        trades: list[Trade],
        open_positions: list[Position],
    ) -> dict:
        """
        Calculate session-wide performance metrics.

        Args:
            trades: Completed trades
            open_positions: Currently open positions

        Returns:
            Dictionary of metrics
        """
        if not trades:
            return {
                "total_trades": 0,
                "winning_trades": 0,
                "losing_trades": 0,
                "win_rate": 0.0,
                "gross_pnl": Decimal("0"),
                "net_pnl": Decimal("0"),
                "total_fees": Decimal("0"),
                "avg_win": Decimal("0"),
                "avg_loss": Decimal("0"),
                "profit_factor": 0.0,
                "largest_win": Decimal("0"),
                "largest_loss": Decimal("0"),
                "unrealized_pnl": Decimal("0"),
            }

        # Basic stats
        total_trades = len(trades)
        winning_trades = [t for t in trades if t.is_winner]
        losing_trades = [t for t in trades if not t.is_winner]

        wins_count = len(winning_trades)
        losses_count = len(losing_trades)
        win_rate = wins_count / total_trades if total_trades > 0 else 0.0

        # P&L
        gross_pnl = sum((t.gross_pnl for t in trades), Decimal("0"))
        net_pnl = sum((t.net_pnl for t in trades), Decimal("0"))
        total_fees = sum((t.fees_paid for t in trades), Decimal("0"))

        # Wins / Losses
        total_wins = sum((t.net_pnl for t in winning_trades), Decimal("0"))
        total_losses = abs(sum((t.net_pnl for t in losing_trades), Decimal("0")))

        avg_win = total_wins / wins_count if wins_count > 0 else Decimal("0")
        avg_loss = total_losses / losses_count if losses_count > 0 else Decimal("0")

        # Profit factor
        profit_factor = float(total_wins / total_losses) if total_losses > Decimal("0") else 0.0

        # Extremes
        largest_win = max((t.net_pnl for t in trades), default=Decimal("0"))
        largest_loss = min((t.net_pnl for t in trades), default=Decimal("0"))

        # Unrealized P&L from open positions
        unrealized_pnl = sum((p.unrealized_pnl for p in open_positions), Decimal("0"))

        return {
            "total_trades": total_trades,
            "winning_trades": wins_count,
            "losing_trades": losses_count,
            "win_rate": win_rate,
            "gross_pnl": gross_pnl,
            "net_pnl": net_pnl,
            "total_fees": total_fees,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "profit_factor": profit_factor,
            "largest_win": largest_win,
            "largest_loss": largest_loss,
            "unrealized_pnl": unrealized_pnl,
            "total_pnl": net_pnl + unrealized_pnl,
        }
