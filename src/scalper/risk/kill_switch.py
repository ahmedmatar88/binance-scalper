"""Kill switch for automatic trading halt."""

from decimal import Decimal

from loguru import logger

from ..domain.entities import RiskState, Trade
from ..ops.config import RiskConfig
from ..ops.metrics import get_metrics


class KillSwitch:
    """
    Kill switch manager.

    Monitors:
    - Daily loss limit
    - Daily trade count limit
    - Consecutive losses
    - Triggers halt when limits breached
    """

    def __init__(self, risk_config: RiskConfig) -> None:
        """
        Initialize kill switch.

        Args:
            risk_config: Risk configuration
        """
        self.config = risk_config
        self.metrics = get_metrics()

    def update_with_trade(self, risk_state: RiskState, trade: Trade) -> RiskState:
        """
        Update risk state with completed trade and check kill switches.

        Args:
            risk_state: Current risk state
            trade: Completed trade

        Returns:
            Updated risk state
        """
        # Update counters
        risk_state.daily_trades_count += 1
        risk_state.daily_realized_pnl += trade.net_pnl
        risk_state.daily_fees_paid += trade.fees_paid
        risk_state.daily_gross_pnl += trade.gross_pnl

        # Update consecutive tracking
        if trade.is_winner:
            risk_state.consecutive_wins += 1
            risk_state.consecutive_losses = 0
        else:
            risk_state.consecutive_losses += 1
            risk_state.consecutive_wins = 0

        # Check daily loss limit
        if risk_state.daily_realized_pnl <= -self.config.max_daily_loss:
            if not risk_state.daily_loss_limit_hit:
                risk_state.daily_loss_limit_hit = True
                self._trigger_kill_switch(
                    "daily_loss_limit",
                    f"Daily loss limit reached: {risk_state.daily_realized_pnl}",
                )

        # Check daily trade limit
        if risk_state.daily_trades_count >= self.config.max_daily_trades:
            if not risk_state.max_trades_limit_hit:
                risk_state.max_trades_limit_hit = True
                self._trigger_kill_switch(
                    "max_daily_trades",
                    f"Daily trade limit reached: {risk_state.daily_trades_count}",
                )

        # Check consecutive loss limit
        if risk_state.consecutive_losses >= self.config.max_consecutive_losses:
            if not risk_state.consecutive_loss_limit_hit:
                risk_state.consecutive_loss_limit_hit = True
                self._trigger_kill_switch(
                    "consecutive_losses",
                    f"Consecutive loss limit reached: {risk_state.consecutive_losses}",
                )

        # Update metrics
        self.metrics.daily_trades_count.set(risk_state.daily_trades_count)
        self.metrics.consecutive_losses.set(risk_state.consecutive_losses)

        return risk_state

    def _trigger_kill_switch(self, reason: str, message: str) -> None:
        """
        Trigger kill switch.

        Args:
            reason: Kill switch reason
            message: Log message
        """
        logger.critical("KILL SWITCH TRIGGERED", reason=reason, message=message)
        self.metrics.record_risk_event("kill_switch", reason=reason)

    def reset_daily_state(self, risk_state: RiskState) -> RiskState:
        """
        Reset daily state (call at start of new trading day).

        Args:
            risk_state: Current risk state

        Returns:
            Reset risk state
        """
        logger.info(
            "Resetting daily risk state",
            prev_trades=risk_state.daily_trades_count,
            prev_pnl=float(risk_state.daily_realized_pnl),
        )

        risk_state.daily_trades_count = 0
        risk_state.daily_realized_pnl = Decimal("0")
        risk_state.daily_fees_paid = Decimal("0")
        risk_state.daily_gross_pnl = Decimal("0")
        risk_state.daily_loss_limit_hit = False
        risk_state.max_trades_limit_hit = False

        return risk_state

    def can_trade(self, risk_state: RiskState) -> tuple[bool, str]:
        """
        Check if trading is allowed.

        Args:
            risk_state: Current risk state

        Returns:
            (allowed, reason)
        """
        if not risk_state.is_trading_allowed:
            reasons = risk_state.kill_switch_reasons
            return False, f"Kill switches active: {', '.join(reasons)}"

        return True, "Trading allowed"
