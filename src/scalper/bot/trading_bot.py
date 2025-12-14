"""Main trading bot orchestrator - integrates all components."""

import asyncio
from datetime import datetime
from decimal import Decimal
from typing import Optional

from loguru import logger

from ..accounting.fee_model import FeeModel
from ..accounting.pnl_tracker import PnLTracker
from ..domain.entities import Fill, Order, OrderIntent
from ..domain.events import MarketEvent
from ..exchange.binance_rest import BinanceRestClient
from ..exchange.binance_ws import BinanceWebSocket
from ..execution.fill_processor import FillProcessor
from ..execution.order_router import OrderRouter
from ..execution.position_manager import PositionManager
from ..ops.config import Config
from ..ops.metrics import MetricsCollector
from ..paper.executor import PaperExecutor
from ..risk.circuit_breaker import CircuitBreaker
from ..risk.kill_switch import KillSwitch
from ..risk.pre_trade_checks import PreTradeChecker
from ..strategy.base import BaseStrategy
from ..strategy.micro_momentum import MicroMomentumStrategy


class TradingBot:
    """
    Main trading bot orchestrator.

    Responsibilities:
    1. Initialize all components
    2. Run the main event loop
    3. Process market data through strategy
    4. Execute trades via paper or live execution
    5. Monitor risk and kill switches
    6. Handle graceful shutdown
    """

    def __init__(self, config: Config) -> None:
        """
        Initialize trading bot.

        Args:
            config: Application configuration
        """
        self.config = config
        self.run_id = config.run_id
        self.mode = config.mode.value

        # Core components
        self.metrics = MetricsCollector()
        self.fee_model: Optional[FeeModel] = None
        self.pnl_tracker: Optional[PnLTracker] = None
        self.position_manager: Optional[PositionManager] = None
        self.kill_switch: Optional[KillSwitch] = None
        self.circuit_breaker: Optional[CircuitBreaker] = None
        self.risk_checker: Optional[PreTradeChecker] = None

        # Exchange clients (for live/testnet/paper)
        self.rest_client: Optional[BinanceRestClient] = None
        self.ws_client: Optional[BinanceWebSocket] = None

        # Execution
        self.order_router: Optional[OrderRouter] = None
        self.fill_processor: Optional[FillProcessor] = None
        self.paper_executor: Optional[PaperExecutor] = None

        # Strategy
        self.strategy: Optional[BaseStrategy] = None

        # State
        self.running = False
        self.shutdown_event = asyncio.Event()

        # Current market prices (for quick access)
        self.current_prices: dict[str, dict[str, Decimal]] = {}  # {symbol: {bid, ask, mid}}

    async def initialize(self) -> None:
        """Initialize all components."""
        logger.info(f"Initializing TradingBot (mode={self.mode}, run_id={self.run_id})")

        # Initialize core components
        self.fee_model = FeeModel(
            maker_fee_rate=self.config.maker_fee_rate,
            taker_fee_rate=self.config.taker_fee_rate,
            bnb_discount_enabled=self.config.bnb_discount_enabled,
            bnb_discount_rate=self.config.bnb_discount_rate,
        )

        self.pnl_tracker = PnLTracker(
            fee_model=self.fee_model,
            run_id=self.run_id,
        )

        self.position_manager = PositionManager(
            run_id=self.run_id,
            strategy_name=self.config.strategy.name,
            metrics=self.metrics,
        )

        self.kill_switch = KillSwitch(
            max_daily_loss=float(self.config.risk.max_daily_loss),
            max_daily_trades=self.config.risk.max_daily_trades,
            max_consecutive_losses=self.config.risk.max_consecutive_losses,
            metrics=self.metrics,
        )

        self.circuit_breaker = CircuitBreaker(
            api_error_threshold=self.config.risk.circuit_breaker_api_errors,
            window_seconds=self.config.risk.circuit_breaker_window_seconds,
            slippage_violation_threshold=self.config.risk.circuit_breaker_slippage_violations,
            metrics=self.metrics,
        )

        self.risk_checker = PreTradeChecker(
            config=self.config,
            position_manager=self.position_manager,
            kill_switch=self.kill_switch,
            circuit_breaker=self.circuit_breaker,
        )

        # Initialize strategy
        self.strategy = MicroMomentumStrategy(
            symbols=self.config.strategy.symbols,
            run_id=self.run_id,
            momentum_threshold=self.config.strategy.momentum_threshold,
            volume_spike_threshold=self.config.strategy.volume_spike_threshold,
            min_expected_edge_bps=self.config.risk.min_expected_edge_bps,
            fee_bps_roundtrip=self.config.get_total_roundtrip_fee_bps(),
        )

        # Initialize execution based on mode
        if self.mode in ("live", "testnet"):
            await self._initialize_live_execution()
        elif self.mode == "paper":
            await self._initialize_paper_execution()
        else:
            raise ValueError(f"Unsupported mode: {self.mode}")

        logger.info("TradingBot initialized successfully")

    async def _initialize_live_execution(self) -> None:
        """Initialize components for live/testnet execution."""
        logger.info("Initializing live execution components")

        # Create REST client
        self.rest_client = BinanceRestClient(
            api_key=self.config.binance.api_key,
            api_secret=self.config.binance.api_secret,
            base_url=self.config.binance.get_rest_url(self.config.mode),
        )

        # Create WebSocket client
        self.ws_client = BinanceWebSocket(
            base_url=self.config.binance.get_ws_url(self.config.mode),
        )

        # Fill processor
        self.fill_processor = FillProcessor(
            pnl_tracker=self.pnl_tracker,
            metrics=self.metrics,
            on_fill_callback=self._on_fill,
        )

        # Order router
        self.order_router = OrderRouter(
            rest_client=self.rest_client,
            risk_checker=self.risk_checker,
            fee_model=self.fee_model,
            config=self.config,
            metrics=self.metrics,
        )

        await self.order_router.initialize()

        logger.info("Live execution components initialized")

    async def _initialize_paper_execution(self) -> None:
        """Initialize components for paper trading."""
        logger.info("Initializing paper trading components")

        # We still need WebSocket for live market data
        self.ws_client = BinanceWebSocket(
            base_url=self.config.binance.ws_base_url,
        )

        # Fill processor
        self.fill_processor = FillProcessor(
            pnl_tracker=self.pnl_tracker,
            metrics=self.metrics,
            on_fill_callback=self._on_fill,
        )

        # Paper executor (simulated fills)
        self.paper_executor = PaperExecutor(
            risk_checker=self.risk_checker,
            fill_processor=self.fill_processor,
            position_manager=self.position_manager,
            fee_model=self.fee_model,
            config=self.config,
        )

        logger.info("Paper trading components initialized")

    async def run(self, duration_hours: Optional[float] = None) -> None:
        """
        Run the trading bot main loop.

        Args:
            duration_hours: Run duration in hours (None = indefinite)
        """
        logger.info(f"Starting trading bot (mode={self.mode})")

        self.running = True
        start_time = datetime.utcnow()

        try:
            # Subscribe to market data
            await self._subscribe_market_data()

            # Main event loop
            while self.running:
                # Check duration
                if duration_hours:
                    elapsed = (datetime.utcnow() - start_time).total_seconds() / 3600
                    if elapsed >= duration_hours:
                        logger.info(f"Duration limit reached ({duration_hours}h)")
                        break

                # Check kill switches
                if not self.kill_switch.is_trading_allowed():
                    logger.warning(
                        f"Trading halted by kill switch: {self.kill_switch.get_active_reasons()}"
                    )
                    break

                # Check circuit breaker
                if self.circuit_breaker.is_tripped():
                    logger.warning("Trading halted by circuit breaker")
                    break

                # Process market data and check for exits
                await self._process_positions()

                # Sleep briefly
                await asyncio.sleep(0.1)

        except KeyboardInterrupt:
            logger.info("Received interrupt signal")
        except Exception as e:
            logger.error(f"Error in main loop: {e}", exc_info=True)
        finally:
            await self.shutdown()

    async def _subscribe_market_data(self) -> None:
        """Subscribe to market data streams."""
        if not self.ws_client:
            return

        for symbol in self.config.strategy.symbols:
            # Subscribe to book ticker (best bid/ask)
            stream = f"{symbol.lower()}@bookTicker"
            self.ws_client.subscribe(stream, self._on_book_ticker)

            # Subscribe to trade stream
            trade_stream = f"{symbol.lower()}@trade"
            self.ws_client.subscribe(trade_stream, self._on_trade)

        # Connect WebSocket
        asyncio.create_task(self.ws_client.connect())

        logger.info(f"Subscribed to market data for {self.config.strategy.symbols}")

    async def _on_book_ticker(self, data: dict) -> None:
        """
        Handle book ticker update (best bid/ask).

        Args:
            data: Book ticker data
        """
        symbol = data.get("s")
        bid = Decimal(str(data.get("b", "0")))
        ask = Decimal(str(data.get("a", "0")))
        mid = (bid + ask) / Decimal("2")

        # Update current prices
        self.current_prices[symbol] = {"bid": bid, "ask": ask, "mid": mid}

        # Update position mark prices
        self.position_manager.update_mark_price(symbol, mid)

    async def _on_trade(self, data: dict) -> None:
        """
        Handle trade event.

        Args:
            data: Trade data
        """
        symbol = data.get("s")
        price = Decimal(str(data.get("p", "0")))
        quantity = float(data.get("q", "0"))

        # Create market event
        event = MarketEvent(
            symbol=symbol,
            price=price,
            volume=quantity,
            bid=self.current_prices.get(symbol, {}).get("bid"),
            ask=self.current_prices.get(symbol, {}).get("ask"),
        )

        # Process through strategy
        await self._process_market_event(event)

    async def _process_market_event(self, event: MarketEvent) -> None:
        """
        Process market event through strategy.

        Args:
            event: Market event
        """
        # Generate signal
        intent = self.strategy.on_market_event(event)

        if intent:
            logger.info(
                f"Strategy signal: {intent.side.value} {intent.symbol}",
                extra={"reason": intent.reason, "edge_bps": intent.expected_edge_bps},
            )

            # Execute order
            await self._execute_intent(intent)

    async def _execute_intent(self, intent: OrderIntent) -> None:
        """
        Execute order intent via appropriate executor.

        Args:
            intent: Order intent from strategy
        """
        symbol = intent.symbol
        prices = self.current_prices.get(symbol, {})
        bid = prices.get("bid", Decimal("0"))
        ask = prices.get("ask", Decimal("0"))

        if self.mode == "paper":
            # Paper execution
            success, order, fill, msg = await self.paper_executor.execute_order(
                intent=intent,
                current_bid=bid,
                current_ask=ask,
            )

            if success:
                logger.info(f"Paper order executed: {msg}")
            else:
                logger.warning(f"Paper order failed: {msg}")

        elif self.mode in ("live", "testnet"):
            # Live execution
            mid = prices.get("mid", Decimal("0"))
            available_balance = Decimal("1000")  # TODO: Fetch from exchange

            success, order, msg = await self.order_router.route_order(
                intent=intent,
                current_price=mid,
                available_balance=available_balance,
            )

            if success:
                logger.info(f"Order submitted: {msg}")
            else:
                logger.warning(f"Order rejected: {msg}")

    async def _process_positions(self) -> None:
        """Check open positions for exit conditions."""
        for position in self.position_manager.get_all_positions():
            symbol = position.symbol
            current_price = self.current_prices.get(symbol, {}).get("mid", Decimal("0"))

            if current_price == Decimal("0"):
                continue

            # Check exit conditions
            should_exit, reason = self.strategy.should_exit(position, current_price)

            if should_exit:
                logger.info(
                    f"Exit signal: {symbol} {reason}",
                    extra={"position_id": position.position_id},
                )

                # Create exit order intent
                exit_intent = OrderIntent(
                    symbol=symbol,
                    side="SELL" if position.side.value == "BUY" else "BUY",
                    order_type="MARKET",
                    quantity=position.quantity,
                    reason=reason,
                )

                await self._execute_intent(exit_intent)

    async def _on_fill(self, fill: Fill, order: Order) -> None:
        """
        Callback for fill events.

        Args:
            fill: Fill that occurred
            order: Associated order
        """
        # Update kill switch with trade result
        position = self.position_manager.get_position(fill.symbol)

        if position and not position.is_open:
            # Position just closed - get the trade
            trades = self.position_manager.get_trades()
            if trades:
                last_trade = trades[-1]
                self.kill_switch.record_trade(
                    pnl=float(last_trade.net_pnl),
                    is_win=last_trade.is_winner,
                )

        # Call strategy fill handler
        self.strategy.on_fill(fill, position)

    async def shutdown(self) -> None:
        """Graceful shutdown."""
        logger.info("Shutting down trading bot")

        self.running = False

        # Disconnect WebSocket
        if self.ws_client:
            await self.ws_client.disconnect()

        # Print final stats
        stats = self.position_manager.get_trade_stats()
        logger.info(
            f"Final stats: {stats['total_trades']} trades, "
            f"win_rate={stats['win_rate']:.1%}, "
            f"total_pnl=${stats['total_pnl']:.2f}"
        )

        logger.info("Shutdown complete")
