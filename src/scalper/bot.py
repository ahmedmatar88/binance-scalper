"""Main trading bot that orchestrates all components."""

import asyncio
import signal
from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import uuid4

from loguru import logger

from .accounting.fee_model import FeeModel
from .accounting.pnl_tracker import PnLTracker
from .domain.entities import OrderIntent, Position, RiskState
from .domain.events import EventType, MarketEvent
from .exchange.binance_rest import BinanceRestClient
from .exchange.binance_ws import BinanceWebSocket, create_market_event_from_ticker
from .execution.order_router import OrderRouter
from .execution.paper_executor import PaperExecutor
from .execution.position_manager import PositionManager
from .ops.config import Config, TradingMode, get_config
from .ops.metrics import get_metrics
from .risk.circuit_breaker import CircuitBreaker
from .risk.kill_switch import KillSwitch
from .risk.pre_trade_checks import PreTradeChecker
from .strategy.base import BaseStrategy
from .strategy.micro_momentum import MicroMomentumStrategy


class TradingBot:
    """
    Main trading bot orchestrating all components.

    Modes:
    - PAPER: Simulated fills on live market data
    - TESTNET: Real orders on Binance testnet
    - LIVE: Real orders on production (requires safety gates)

    Lifecycle:
    1. Initialize components
    2. Connect to WebSocket
    3. Receive market events
    4. Generate signals via strategy
    5. Validate via risk checks
    6. Execute via order router or paper executor
    7. Track positions and P&L
    """

    def __init__(
        self,
        config: Optional[Config] = None,
        run_id: Optional[str] = None,
    ) -> None:
        """
        Initialize trading bot.

        Args:
            config: Configuration (uses global config if None)
            run_id: Unique run identifier
        """
        self.config = config or get_config()
        self.run_id = run_id or uuid4().hex[:8]
        self.mode = self.config.mode
        self.metrics = get_metrics()

        # State
        self.running = False
        self.risk_state = RiskState(run_id=self.run_id)

        # Components (initialized in setup)
        self.fee_model: Optional[FeeModel] = None
        self.pnl_tracker: Optional[PnLTracker] = None
        self.pre_trade_checker: Optional[PreTradeChecker] = None
        self.kill_switch: Optional[KillSwitch] = None
        self.circuit_breaker: Optional[CircuitBreaker] = None
        self.rest_client: Optional[BinanceRestClient] = None
        self.ws_client: Optional[BinanceWebSocket] = None
        self.order_router: Optional[OrderRouter] = None
        self.paper_executor: Optional[PaperExecutor] = None
        self.position_manager: Optional[PositionManager] = None
        self.strategies: dict[str, BaseStrategy] = {}

        # Current market state
        self.current_prices: dict[str, dict] = {}

        logger.info(
            "TradingBot initialized",
            mode=self.mode.value,
            run_id=self.run_id,
            symbols=self.config.strategy.symbols,
        )

    async def setup(self) -> None:
        """Initialize all components."""
        logger.info("Setting up trading bot components...")

        # Fee model
        self.fee_model = FeeModel(
            maker_fee_rate=self.config.maker_fee_rate,
            taker_fee_rate=self.config.taker_fee_rate,
            bnb_discount_enabled=self.config.bnb_discount_enabled,
            bnb_discount_rate=self.config.bnb_discount_rate,
        )

        # P&L tracking
        self.pnl_tracker = PnLTracker(fee_model=self.fee_model)

        # Risk management
        self.pre_trade_checker = PreTradeChecker(
            risk_config=self.config.risk,
            fee_model=self.fee_model,
        )
        self.kill_switch = KillSwitch(risk_config=self.config.risk)
        self.circuit_breaker = CircuitBreaker(risk_config=self.config.risk)

        # Position manager
        self.position_manager = PositionManager(
            pnl_tracker=self.pnl_tracker,
            kill_switch=self.kill_switch,
            run_id=self.run_id,
        )

        # Mode-specific setup
        if self.mode == TradingMode.PAPER:
            await self._setup_paper_mode()
        elif self.mode in (TradingMode.TESTNET, TradingMode.LIVE):
            await self._setup_live_mode()

        # Initialize strategies
        await self._setup_strategies()

        logger.info("Trading bot setup complete")

    async def _setup_paper_mode(self) -> None:
        """Setup components for paper trading."""
        logger.info("Setting up paper trading mode...")

        # Paper executor
        self.paper_executor = PaperExecutor(
            fee_model=self.fee_model,
            pnl_tracker=self.pnl_tracker,
            config=self.config.execution,
            run_id=self.run_id,
            initial_capital=self.config.backtest.initial_capital,
        )

        # Register fill callback
        self.paper_executor.register_fill_callback(self._on_fill)

        # WebSocket for market data (production feed)
        self.ws_client = BinanceWebSocket(
            mode=TradingMode.PAPER,  # Use live data
            base_url=self.config.binance.ws_base_url,
            reconnect_delay=self.config.binance.ws_reconnect_delay,
            max_reconnect_attempts=self.config.binance.max_reconnect_attempts,
        )

    async def _setup_live_mode(self) -> None:
        """Setup components for testnet/live trading."""
        logger.info(f"Setting up {self.mode.value} trading mode...")

        # Validate live mode requirements
        if self.mode == TradingMode.LIVE:
            valid, errors = self.config.validate_live_mode()
            if not valid:
                raise ValueError(f"Live mode validation failed: {errors}")

        # REST client
        self.rest_client = BinanceRestClient(
            api_key=self.config.binance.api_key,
            api_secret=self.config.binance.api_secret,
            mode=self.mode,
            base_url=self.config.binance.get_rest_url(self.mode),
            request_timeout=self.config.binance.request_timeout,
        )

        # Order router
        self.order_router = OrderRouter(
            rest_client=self.rest_client,
            mode=self.mode,
            run_id=self.run_id,
        )

        # WebSocket
        ws_url = self.config.binance.get_ws_url(self.mode)
        self.ws_client = BinanceWebSocket(
            mode=self.mode,
            base_url=ws_url,
            reconnect_delay=self.config.binance.ws_reconnect_delay,
            max_reconnect_attempts=self.config.binance.max_reconnect_attempts,
        )

    async def _setup_strategies(self) -> None:
        """Initialize trading strategies."""
        logger.info("Setting up strategies...")

        for symbol in self.config.strategy.symbols:
            # Determine max notional based on mode
            if self.mode == TradingMode.LIVE and self.config.live_micro_size_mode:
                max_notional = self.config.live_micro_notional
            else:
                max_notional = self.config.risk.max_notional_per_trade

            strategy = MicroMomentumStrategy(
                symbol=symbol,
                config=self.config.strategy,
                fee_model=self.fee_model,
                max_notional=max_notional,
            )

            self.strategies[symbol] = strategy
            logger.info(f"Initialized strategy for {symbol}", max_notional=float(max_notional))

    async def start(self) -> None:
        """Start the trading bot."""
        if self.running:
            logger.warning("Bot already running")
            return

        logger.info("Starting trading bot...")
        self.running = True

        # Setup signal handlers
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, lambda: asyncio.create_task(self.stop()))

        # Build stream subscriptions
        streams = []
        for symbol in self.config.strategy.symbols:
            symbol_lower = symbol.lower()
            streams.append(f"{symbol_lower}@bookTicker")

        # Subscribe to market events
        self.ws_client.subscribe("bookTicker", self._on_book_ticker)

        # Start WebSocket connection
        try:
            await self.ws_client.connect(streams)
        except Exception as e:
            logger.error("WebSocket connection failed", error=str(e))
            self.running = False
            raise

    async def stop(self) -> None:
        """Stop the trading bot gracefully."""
        if not self.running:
            return

        logger.info("Stopping trading bot...")
        self.running = False

        # Disconnect WebSocket
        if self.ws_client:
            await self.ws_client.disconnect()

        # Close REST client
        if self.rest_client:
            await self.rest_client.close()

        # Print final metrics
        await self._print_session_summary()

        logger.info("Trading bot stopped")

    async def _on_book_ticker(self, data: dict) -> None:
        """
        Handle book ticker WebSocket message.

        Args:
            data: Raw bookTicker message
        """
        if not self.running:
            return

        try:
            # Parse market event
            symbol = data.get("s", "")
            if not symbol:
                return

            bid_price = Decimal(str(data.get("b", "0")))
            ask_price = Decimal(str(data.get("a", "0")))
            bid_qty = Decimal(str(data.get("B", "0")))
            ask_qty = Decimal(str(data.get("A", "0")))

            if bid_price <= 0 or ask_price <= 0:
                return

            # Update current prices
            mid_price = (bid_price + ask_price) / 2
            spread_bps = float((ask_price - bid_price) / mid_price * 10000)

            self.current_prices[symbol] = {
                "bid": bid_price,
                "ask": ask_price,
                "mid": mid_price,
                "spread_bps": spread_bps,
                "timestamp": datetime.utcnow(),
            }

            # Update paper executor prices
            if self.paper_executor:
                self.paper_executor.update_price(symbol, bid_price, ask_price)

            # Update position unrealized P&L
            if self.position_manager:
                self.position_manager.update_position_price(symbol, mid_price)

            # Create market event
            event = MarketEvent(
                event_type=EventType.MARKET_TICK,
                symbol=symbol,
                bid_price=bid_price,
                ask_price=ask_price,
                bid_quantity=bid_qty,
                ask_quantity=ask_qty,
                event_time=datetime.utcnow(),
            )

            # Process through strategy
            await self._process_market_event(event)

        except Exception as e:
            logger.error("Error processing book ticker", error=str(e), data=data)
            self.circuit_breaker.record_api_error(self.risk_state)

    async def _process_market_event(self, event: MarketEvent) -> None:
        """
        Process market event through strategy pipeline.

        Args:
            event: Market event
        """
        symbol = event.symbol
        strategy = self.strategies.get(symbol)

        if not strategy:
            return

        # Check if trading allowed
        if not self.risk_state.is_trading_allowed:
            return

        # Generate signal/intent from strategy
        intent = await strategy.on_market_event(event)

        if intent is None:
            return

        # Process the intent
        await self._process_order_intent(intent, event)

    async def _process_order_intent(
        self,
        intent: OrderIntent,
        event: MarketEvent,
    ) -> None:
        """
        Process order intent through risk checks and execution.

        Args:
            intent: Order intent from strategy
            event: Current market event
        """
        symbol = intent.symbol
        price_data = self.current_prices.get(symbol, {})
        current_price = price_data.get("mid", Decimal("0"))
        spread_bps = price_data.get("spread_bps", 0.0)

        # Skip exit orders risk check for certain conditions
        is_exit = intent.metadata.get("is_exit", False)

        if not is_exit:
            # Get open positions
            if self.paper_executor:
                open_positions = self.paper_executor.get_all_positions()
            elif self.position_manager:
                open_positions = self.position_manager.get_all_positions()
            else:
                open_positions = []

            # Pre-trade risk check
            result = await self.pre_trade_checker.check_order_intent(
                intent=intent,
                risk_state=self.risk_state,
                open_positions=open_positions,
                current_spread_bps=spread_bps,
                current_price=current_price,
            )

            if not result.passed:
                logger.debug(
                    "Order intent rejected by risk check",
                    symbol=symbol,
                    reason=result.reason,
                )
                return

        # Execute order
        try:
            if self.mode == TradingMode.PAPER:
                fill = await self.paper_executor.execute(intent)
            else:
                # Live/Testnet execution
                order = await self.order_router.submit_order(intent)

                # For market orders, create fill from response
                if order.status.value in ("FILLED", "PARTIALLY_FILLED"):
                    # Update position manager
                    position = self.position_manager.open_position(
                        symbol=order.symbol,
                        side=order.side,
                        quantity=order.filled_quantity,
                        entry_price=current_price,  # Approximate
                        strategy_name=intent.metadata.get("strategy", ""),
                    )
                    logger.info(
                        "Order executed",
                        symbol=symbol,
                        side=order.side.value,
                        filled_qty=float(order.filled_quantity),
                    )

        except Exception as e:
            logger.error(
                "Order execution failed",
                symbol=symbol,
                error=str(e),
            )
            self.circuit_breaker.record_api_error(self.risk_state)

    def _on_fill(self, fill, position: Optional[Position]) -> None:
        """
        Callback for fill events.

        Args:
            fill: Execution fill
            position: Updated position
        """
        # Notify strategy
        strategy = self.strategies.get(fill.symbol)
        if strategy:
            # Run async callback in event loop
            asyncio.create_task(
                self._handle_strategy_fill(strategy, fill, position)
            )

        # Update risk state if position closed
        if position and not position.is_open:
            # Create trade for risk tracking
            trade = self.pnl_tracker.create_trade_from_position(position)
            self.risk_state = self.kill_switch.update_with_trade(
                self.risk_state, trade
            )

    async def _handle_strategy_fill(
        self,
        strategy: BaseStrategy,
        fill,
        position: Optional[Position],
    ) -> None:
        """Handle fill in strategy."""
        try:
            exit_intent = await strategy.on_fill(fill, position)
            if exit_intent:
                await self._process_order_intent(
                    exit_intent,
                    MarketEvent(
                        event_type=EventType.MARKET_TICK,
                        symbol=fill.symbol,
                    ),
                )
        except Exception as e:
            logger.error("Strategy fill handler error", error=str(e))

    async def _print_session_summary(self) -> None:
        """Print session summary on shutdown."""
        logger.info("=" * 50)
        logger.info("SESSION SUMMARY")
        logger.info("=" * 50)

        if self.paper_executor:
            metrics = self.paper_executor.get_session_metrics()
        elif self.position_manager:
            metrics = self.position_manager.get_session_metrics()
        else:
            metrics = {}

        if metrics:
            logger.info(f"Total Trades: {metrics.get('total_trades', 0)}")
            logger.info(f"Winning Trades: {metrics.get('winning_trades', 0)}")
            logger.info(f"Losing Trades: {metrics.get('losing_trades', 0)}")
            logger.info(f"Win Rate: {metrics.get('win_rate', 0):.1%}")
            logger.info(f"Gross P&L: ${float(metrics.get('gross_pnl', 0)):.2f}")
            logger.info(f"Net P&L: ${float(metrics.get('net_pnl', 0)):.2f}")
            logger.info(f"Total Fees: ${float(metrics.get('total_fees', 0)):.2f}")
            logger.info(f"Profit Factor: {metrics.get('profit_factor', 0):.2f}")

            if "return_pct" in metrics:
                logger.info(f"Return: {metrics.get('return_pct', 0):.2f}%")

        logger.info("=" * 50)


async def run_paper_trading(
    config: Optional[Config] = None,
    duration_hours: Optional[float] = None,
) -> dict:
    """
    Run paper trading session.

    Args:
        config: Configuration (uses global if None)
        duration_hours: How long to run (None for indefinite)

    Returns:
        Session metrics
    """
    config = config or get_config()
    config.mode = TradingMode.PAPER

    bot = TradingBot(config=config)
    await bot.setup()

    try:
        if duration_hours:
            # Run for specified duration
            async def run_with_timeout():
                await bot.start()

            try:
                await asyncio.wait_for(
                    run_with_timeout(),
                    timeout=duration_hours * 3600,
                )
            except asyncio.TimeoutError:
                logger.info(f"Paper trading duration ({duration_hours}h) completed")
        else:
            # Run indefinitely
            await bot.start()

    except KeyboardInterrupt:
        logger.info("Paper trading interrupted")
    finally:
        await bot.stop()

    # Return metrics
    if bot.paper_executor:
        return bot.paper_executor.get_session_metrics()
    return {}
