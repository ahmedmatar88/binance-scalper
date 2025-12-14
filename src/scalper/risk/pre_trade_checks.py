"""Pre-trade risk checks before order submission."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..domain.entities import OrderIntent, Position, RiskState
from ..ops.config import RiskConfig
from ..ops.metrics import get_metrics


@dataclass
class RiskCheckResult:
    """Result of pre-trade risk check."""

    passed: bool
    reason: str = ""
    required_edge_bps: Optional[float] = None
    expected_edge_bps: Optional[float] = None


class PreTradeChecker:
    """
    Pre-trade risk checker.

    Validates:
    - Position sizing limits
    - Daily trade limits
    - Spread filters
    - Edge requirements
    - Notional limits
    - Kill switch status
    """

    def __init__(
        self,
        risk_config: RiskConfig,
        fee_model: FeeModel,
    ) -> None:
        """
        Initialize pre-trade checker.

        Args:
            risk_config: Risk configuration
            fee_model: Fee model for cost calculations
        """
        self.config = risk_config
        self.fee_model = fee_model
        self.metrics = get_metrics()

    async def check_order_intent(
        self,
        intent: OrderIntent,
        risk_state: RiskState,
        open_positions: list[Position],
        current_spread_bps: float,
        current_price: Decimal,
    ) -> RiskCheckResult:
        """
        Check if order intent passes all risk checks.

        Args:
            intent: Order intent to check
            risk_state: Current risk state
            open_positions: List of open positions
            current_spread_bps: Current market spread in bps
            current_price: Current market price

        Returns:
            RiskCheckResult
        """
        # Check 1: Kill switches
        if not risk_state.is_trading_allowed:
            reason = f"Trading blocked: {', '.join(risk_state.kill_switch_reasons)}"
            logger.warning("Risk check failed: kill switch", reason=reason)
            self.metrics.record_risk_event("check_failed", reason="kill_switch")
            return RiskCheckResult(passed=False, reason=reason)

        # Check 2: Daily trade limit
        if risk_state.daily_trades_count >= self.config.max_daily_trades:
            reason = f"Daily trade limit reached ({risk_state.daily_trades_count})"
            logger.warning("Risk check failed: daily trades", count=risk_state.daily_trades_count)
            self.metrics.record_risk_event("check_failed", reason="daily_trades")
            return RiskCheckResult(passed=False, reason=reason)

        # Check 3: Position count limit
        if len(open_positions) >= self.config.max_open_positions:
            # Check if we're adding to existing position for this symbol
            existing_position = next(
                (p for p in open_positions if p.symbol == intent.symbol and p.is_open),
                None,
            )
            if not existing_position:
                reason = f"Max positions limit reached ({len(open_positions)})"
                logger.warning("Risk check failed: max positions")
                self.metrics.record_risk_event("check_failed", reason="max_positions")
                return RiskCheckResult(passed=False, reason=reason)

        # Check 4: Notional limit per trade
        notional = intent.quantity * current_price
        if notional > self.config.max_notional_per_trade:
            reason = (
                f"Notional {notional} exceeds max per trade "
                f"({self.config.max_notional_per_trade})"
            )
            logger.warning("Risk check failed: notional limit", notional=float(notional))
            self.metrics.record_risk_event("check_failed", reason="notional_limit")
            return RiskCheckResult(passed=False, reason=reason)

        # Check 5: Total position value limit
        total_position_value = sum(p.notional_value for p in open_positions if p.is_open)
        if total_position_value + notional > self.config.max_position_value_total:
            reason = (
                f"Total position value would exceed limit "
                f"({total_position_value + notional} > {self.config.max_position_value_total})"
            )
            logger.warning("Risk check failed: total position value")
            self.metrics.record_risk_event("check_failed", reason="total_position_value")
            return RiskCheckResult(passed=False, reason=reason)

        # Check 6: Spread filter
        if current_spread_bps > self.config.max_spread_bps:
            reason = f"Spread too wide ({current_spread_bps:.1f} bps > {self.config.max_spread_bps} bps)"
            logger.warning("Risk check failed: spread", spread_bps=current_spread_bps)
            self.metrics.record_risk_event("check_failed", reason="spread_too_wide")
            return RiskCheckResult(passed=False, reason=reason)

        # Check 7: Edge requirement (profitability filter)
        if intent.expected_edge_bps is not None:
            # Calculate required edge
            required_edge_bps = self.fee_model.calculate_minimum_edge_bps(
                notional=notional,
                spread_bps=current_spread_bps,
                safety_buffer_bps=5.0,  # Additional safety margin
            )

            # Override with configured minimum if higher
            required_edge_bps = max(required_edge_bps, self.config.min_expected_edge_bps)

            if intent.expected_edge_bps < required_edge_bps:
                reason = (
                    f"Expected edge ({intent.expected_edge_bps:.1f} bps) < "
                    f"required edge ({required_edge_bps:.1f} bps)"
                )
                logger.info(
                    "Risk check failed: insufficient edge",
                    expected=intent.expected_edge_bps,
                    required=required_edge_bps,
                )
                self.metrics.record_risk_event("check_failed", reason="insufficient_edge")
                return RiskCheckResult(
                    passed=False,
                    reason=reason,
                    required_edge_bps=required_edge_bps,
                    expected_edge_bps=intent.expected_edge_bps,
                )

            # Passed with edge info
            return RiskCheckResult(
                passed=True,
                reason="All checks passed",
                required_edge_bps=required_edge_bps,
                expected_edge_bps=intent.expected_edge_bps,
            )

        # All checks passed
        logger.debug("Pre-trade checks passed", symbol=intent.symbol)
        return RiskCheckResult(passed=True, reason="All checks passed")
