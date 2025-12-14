"""Paper executor - manages paper trading execution."""

from decimal import Decimal
from typing import Optional

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..domain.entities import Fill, Order, OrderIntent, OrderStatus
from ..execution.fill_processor import FillProcessor
from ..execution.position_manager import PositionManager
from ..ops.config import Config
from ..risk.pre_trade_checks import PreTradeChecker
from .simulator import PaperFillSimulator


class PaperExecutor:
    """
    Paper trading executor.

    Simulates order execution without real money:
    1. Accepts OrderIntent
    2. Runs risk checks
    3. Creates Order
    4. Simulates fill using current market prices
    5. Processes fill through normal fill processor

    This allows testing the full strategy + execution pipeline with zero risk.
    """

    def __init__(
        self,
        risk_checker: PreTradeChecker,
        fill_processor: FillProcessor,
        position_manager: PositionManager,
        fee_model: FeeModel,
        config: Config,
    ) -> None:
        """
        Initialize paper executor.

        Args:
            risk_checker: Pre-trade risk checker
            fill_processor: Fill processor
            position_manager: Position manager
            fee_model: Fee model
            config: Application configuration
        """
        self.risk_checker = risk_checker
        self.fill_processor = fill_processor
        self.position_manager = position_manager
        self.fee_model = fee_model
        self.config = config

        # Paper fill simulator
        self.simulator = PaperFillSimulator(fee_model=fee_model, config=config)

        # Track simulated balances
        self.balances: dict[str, Decimal] = {
            "USDT": config.backtest.initial_capital,  # Start with initial capital
            "BTC": Decimal("0"),
            "ETH": Decimal("0"),
        }

        # Order counter for IDs
        self.order_counter = 0

    async def execute_order(
        self,
        intent: OrderIntent,
        current_bid: Decimal,
        current_ask: Decimal,
    ) -> tuple[bool, Optional[Order], Optional[Fill], str]:
        """
        Execute order in paper mode.

        Args:
            intent: Order intent from strategy
            current_bid: Current bid price
            current_ask: Current ask price

        Returns:
            (success, order, fill, message) tuple
        """
        symbol = intent.symbol
        mid_price = (current_bid + current_ask) / Decimal("2")

        logger.info(
            f"Paper order: {intent.side.value} {symbol}",
            extra={
                "symbol": symbol,
                "side": intent.side.value,
                "reason": intent.reason,
            },
        )

        # Calculate quantity
        quantity = self._calculate_quantity(intent, mid_price)

        if quantity <= Decimal("0"):
            msg = "Insufficient balance for paper order"
            logger.warning(msg)
            return False, None, None, msg

        # Run risk checks
        risk_result = self.risk_checker.check_order_intent(
            intent=intent,
            current_price=mid_price,
            quantity=quantity,
        )

        if not risk_result.passed:
            msg = f"Risk check failed: {risk_result.reason}"
            logger.warning(msg)
            return False, None, None, msg

        # Create order
        self.order_counter += 1
        order = Order(
            client_order_id=f"paper_{self.order_counter:06d}",
            exchange_order_id=f"paper_exchange_{self.order_counter:06d}",
            symbol=symbol,
            side=intent.side,
            order_type=intent.order_type,
            quantity=quantity,
            price=intent.price,
            status=OrderStatus.NEW,
            reason=intent.reason,
            strategy_name=self.config.strategy.name,
            run_id=self.config.run_id,
            metadata=intent.metadata,
        )

        # Register order with fill processor
        self.fill_processor.register_order(order)

        # Simulate fill
        try:
            fill = await self.simulator.simulate_fill(
                order=order,
                bid=current_bid,
                ask=current_ask,
                mid=mid_price,
            )

            # Update order status
            order.status = OrderStatus.FILLED
            order.filled_quantity = fill.quantity
            order.remaining_quantity = Decimal("0")

            # Update simulated balances
            self._update_balances(fill)

            # Process fill through fill processor
            await self.fill_processor.process_execution_report(
                self._create_execution_report(order, fill)
            )

            logger.info(
                f"Paper fill executed: {symbol} {order.side.value} {fill.quantity} @ {fill.price}",
                extra={
                    "fill_price": str(fill.price),
                    "fee": str(fill.fee_amount),
                    "balances": {k: str(v) for k, v in self.balances.items()},
                },
            )

            return True, order, fill, "Paper order filled"

        except Exception as e:
            msg = f"Paper fill simulation failed: {e}"
            logger.error(msg)
            return False, order, None, msg

    def _calculate_quantity(self, intent: OrderIntent, current_price: Decimal) -> Decimal:
        """
        Calculate order quantity based on available balance.

        Args:
            intent: Order intent
            current_price: Current price

        Returns:
            Order quantity
        """
        # Target notional
        target_notional = self.config.risk.max_notional_per_trade

        # For micro-size mode
        if (
            self.config.mode.value == "live"
            and self.config.live_micro_size_mode
        ):
            target_notional = self.config.live_micro_notional

        # Calculate quantity
        quantity = Decimal(str(target_notional)) / current_price

        # Check balance
        if intent.side.value == "BUY":
            # Need USDT
            available = self.balances.get("USDT", Decimal("0"))
            fee_rate = self.config.get_effective_fee_rate()
            max_quantity = available / (current_price * (Decimal("1") + fee_rate))
            quantity = min(quantity, max_quantity)
        else:
            # Need base asset
            base_asset = intent.symbol.replace("USDT", "").replace("BUSD", "")
            available = self.balances.get(base_asset, Decimal("0"))
            quantity = min(quantity, available)

        return quantity

    def _update_balances(self, fill: Fill) -> None:
        """
        Update simulated balances after fill.

        Args:
            fill: Fill to process
        """
        base_asset = fill.symbol.replace("USDT", "").replace("BUSD", "")
        quote_asset = "USDT"

        if fill.side.value == "BUY":
            # Bought base asset, spent quote asset
            # Quote spent = quote_quantity
            self.balances[quote_asset] -= fill.quote_quantity

            # Base received = quantity - fee (fee charged in base)
            base_received = fill.quantity - fill.fee_amount
            self.balances[base_asset] = self.balances.get(base_asset, Decimal("0")) + base_received

        else:
            # Sold base asset, received quote asset
            # Base spent = quantity
            self.balances[base_asset] -= fill.quantity

            # Quote received = quote_quantity - fee (fee charged in quote)
            quote_received = fill.quote_quantity - fill.fee_amount
            self.balances[quote_asset] += quote_received

        logger.debug(
            f"Balances updated: {base_asset}={self.balances.get(base_asset, 0):.8f}, "
            f"{quote_asset}={self.balances[quote_asset]:.2f}"
        )

    def _create_execution_report(self, order: Order, fill: Fill) -> dict:
        """
        Create execution report dict for fill processor.

        Args:
            order: Order
            fill: Fill

        Returns:
            Execution report dict
        """
        return {
            "e": "executionReport",
            "E": int(fill.timestamp.timestamp() * 1000),
            "s": order.symbol,
            "c": order.client_order_id,
            "S": order.side.value,
            "o": order.order_type.value,
            "q": str(order.quantity),
            "p": str(order.price) if order.price else "0",
            "X": order.status.value,
            "i": order.exchange_order_id,
            "l": str(fill.quantity),
            "z": str(order.filled_quantity),
            "L": str(fill.price),
            "n": str(fill.fee_amount),
            "N": fill.fee_asset,
            "T": int(fill.transact_time.timestamp() * 1000) if fill.transact_time else 0,
            "t": fill.trade_id,
            "w": False,
            "m": fill.is_maker,
        }

    def get_balance(self, asset: str) -> Decimal:
        """Get simulated balance for asset."""
        return self.balances.get(asset, Decimal("0"))

    def get_total_value(self, prices: dict[str, Decimal]) -> Decimal:
        """
        Calculate total portfolio value in USDT.

        Args:
            prices: Current prices {symbol: price}

        Returns:
            Total value in USDT
        """
        total = self.balances.get("USDT", Decimal("0"))

        for asset, balance in self.balances.items():
            if asset == "USDT":
                continue

            symbol = f"{asset}USDT"
            price = prices.get(symbol, Decimal("0"))
            total += balance * price

        return total
