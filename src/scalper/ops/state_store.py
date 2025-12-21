"""State persistence layer using SQLite for crash recovery."""

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from loguru import logger

from ..domain.entities import Fill, Order, OrderSide, OrderStatus, Position, RiskState, Trade


class StateStore:
    """
    SQLite-based state persistence for trading bot.

    Stores:
    - Orders and their lifecycle
    - Fills/executions
    - Open and closed positions
    - Completed trades
    - Risk state
    - Session metadata

    Enables:
    - Crash recovery
    - State reconciliation on restart
    - Audit trail
    - Historical analysis
    """

    def __init__(
        self,
        db_path: Path = Path("data/state.db"),
        run_id: Optional[str] = None,
    ) -> None:
        """
        Initialize state store.

        Args:
            db_path: Path to SQLite database
            run_id: Current run identifier
        """
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id or datetime.utcnow().strftime("%Y%m%d_%H%M%S")

        self._connection: Optional[sqlite3.Connection] = None
        self._init_schema()

        logger.info("Initialized StateStore", db_path=str(self.db_path), run_id=self.run_id)

    def _get_connection(self) -> sqlite3.Connection:
        """Get or create SQLite connection."""
        if self._connection is None:
            self._connection = sqlite3.connect(str(self.db_path))
            self._connection.row_factory = sqlite3.Row
            # Enable foreign keys
            self._connection.execute("PRAGMA foreign_keys = ON")
        return self._connection

    def _init_schema(self) -> None:
        """Initialize database schema."""
        conn = self._get_connection()
        cursor = conn.cursor()

        # Sessions table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                run_id TEXT PRIMARY KEY,
                mode TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT,
                status TEXT DEFAULT 'active',
                initial_capital TEXT,
                final_capital TEXT,
                config_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Orders table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS orders (
                order_id TEXT PRIMARY KEY,
                client_order_id TEXT UNIQUE,
                run_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                order_type TEXT NOT NULL,
                quantity TEXT NOT NULL,
                price TEXT,
                status TEXT NOT NULL,
                filled_quantity TEXT DEFAULT '0',
                avg_fill_price TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                exchange_order_id TEXT,
                error_message TEXT,
                metadata_json TEXT,
                FOREIGN KEY (run_id) REFERENCES sessions(run_id)
            )
        """)

        # Fills table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS fills (
                fill_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                price TEXT NOT NULL,
                quantity TEXT NOT NULL,
                quote_quantity TEXT NOT NULL,
                fee_amount TEXT NOT NULL,
                fee_asset TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                trade_id TEXT,
                is_maker INTEGER DEFAULT 0,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (order_id) REFERENCES orders(order_id),
                FOREIGN KEY (run_id) REFERENCES sessions(run_id)
            )
        """)

        # Positions table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                position_id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity TEXT NOT NULL,
                entry_price TEXT NOT NULL,
                current_price TEXT,
                entry_time TEXT NOT NULL,
                exit_time TEXT,
                exit_price TEXT,
                entry_fee TEXT DEFAULT '0',
                exit_fee TEXT DEFAULT '0',
                realized_pnl TEXT,
                unrealized_pnl TEXT,
                is_open INTEGER DEFAULT 1,
                strategy_name TEXT,
                metadata_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (run_id) REFERENCES sessions(run_id)
            )
        """)

        # Trades table (completed round-trips)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                trade_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity TEXT NOT NULL,
                entry_price TEXT NOT NULL,
                exit_price TEXT NOT NULL,
                entry_time TEXT NOT NULL,
                exit_time TEXT NOT NULL,
                gross_pnl TEXT NOT NULL,
                net_pnl TEXT NOT NULL,
                fees_paid TEXT NOT NULL,
                slippage_cost TEXT DEFAULT '0',
                strategy_name TEXT,
                entry_order_id TEXT,
                exit_order_id TEXT,
                bars_held INTEGER,
                metadata_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (run_id) REFERENCES sessions(run_id)
            )
        """)

        # Risk state table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS risk_state (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                daily_pnl TEXT NOT NULL,
                daily_trades INTEGER NOT NULL,
                consecutive_losses INTEGER NOT NULL,
                is_trading_allowed INTEGER DEFAULT 1,
                kill_switch_triggered INTEGER DEFAULT 0,
                circuit_breaker_tripped INTEGER DEFAULT 0,
                api_error_count INTEGER DEFAULT 0,
                ws_disconnect_count INTEGER DEFAULT 0,
                metadata_json TEXT,
                FOREIGN KEY (run_id) REFERENCES sessions(run_id)
            )
        """)

        # Audit log table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                event_type TEXT NOT NULL,
                entity_type TEXT,
                entity_id TEXT,
                action TEXT NOT NULL,
                details_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (run_id) REFERENCES sessions(run_id)
            )
        """)

        # Create indexes
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_run_id ON orders(run_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_symbol ON orders(symbol)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_fills_order_id ON fills(order_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_fills_run_id ON fills(run_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_positions_run_id ON positions(run_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_positions_open ON positions(is_open)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_trades_run_id ON trades(run_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_run_id ON audit_log(run_id)")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_audit_event_type ON audit_log(event_type)")

        conn.commit()
        logger.debug("Database schema initialized")

    def close(self) -> None:
        """Close database connection."""
        if self._connection:
            self._connection.close()
            self._connection = None

    # Session Management

    def start_session(
        self,
        mode: str,
        initial_capital: Decimal,
        config: Optional[dict] = None,
    ) -> str:
        """
        Start a new trading session.

        Args:
            mode: Trading mode (PAPER, TESTNET, LIVE)
            initial_capital: Starting capital
            config: Configuration dictionary

        Returns:
            Run ID
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO sessions (run_id, mode, start_time, initial_capital, config_json, status)
            VALUES (?, ?, ?, ?, ?, 'active')
        """, (
            self.run_id,
            mode,
            datetime.utcnow().isoformat(),
            str(initial_capital),
            json.dumps(config) if config else None,
        ))

        conn.commit()
        self._audit_log("SESSION", self.run_id, "START", {"mode": mode})

        logger.info("Started session", run_id=self.run_id, mode=mode)
        return self.run_id

    def end_session(self, final_capital: Decimal, status: str = "completed") -> None:
        """
        End current trading session.

        Args:
            final_capital: Final capital
            status: Session status (completed, stopped, crashed)
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE sessions
            SET end_time = ?, final_capital = ?, status = ?
            WHERE run_id = ?
        """, (
            datetime.utcnow().isoformat(),
            str(final_capital),
            status,
            self.run_id,
        ))

        conn.commit()
        self._audit_log("SESSION", self.run_id, "END", {"status": status})

        logger.info("Ended session", run_id=self.run_id, status=status)

    def get_last_session(self) -> Optional[dict]:
        """Get the last session info."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT * FROM sessions
            ORDER BY created_at DESC
            LIMIT 1
        """)

        row = cursor.fetchone()
        return dict(row) if row else None

    def get_active_session(self) -> Optional[dict]:
        """Get active session if any."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT * FROM sessions
            WHERE status = 'active'
            ORDER BY created_at DESC
            LIMIT 1
        """)

        row = cursor.fetchone()
        return dict(row) if row else None

    # Order Management

    def save_order(self, order: Order) -> None:
        """
        Save or update an order.

        Args:
            order: Order entity
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        now = datetime.utcnow().isoformat()
        metadata = json.dumps(order.metadata) if hasattr(order, 'metadata') and order.metadata else None

        cursor.execute("""
            INSERT OR REPLACE INTO orders (
                order_id, client_order_id, run_id, symbol, side, order_type,
                quantity, price, status, filled_quantity, avg_fill_price,
                created_at, updated_at, exchange_order_id, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            order.order_id,
            getattr(order, 'client_order_id', order.order_id),
            self.run_id,
            order.symbol,
            order.side.value if hasattr(order.side, 'value') else order.side,
            order.order_type.value if hasattr(order.order_type, 'value') else order.order_type,
            str(order.quantity),
            str(order.price) if order.price else None,
            order.status.value if hasattr(order.status, 'value') else order.status,
            str(getattr(order, 'filled_quantity', Decimal("0"))),
            str(order.avg_fill_price) if getattr(order, 'avg_fill_price', None) else None,
            getattr(order, 'created_at', now),
            now,
            getattr(order, 'exchange_order_id', None),
            metadata,
        ))

        conn.commit()
        self._audit_log("ORDER", order.order_id, "SAVE", {"status": str(order.status)})

    def get_order(self, order_id: str) -> Optional[dict]:
        """Get order by ID."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_open_orders(self, symbol: Optional[str] = None) -> list[dict]:
        """Get all open orders."""
        conn = self._get_connection()
        cursor = conn.cursor()

        if symbol:
            cursor.execute("""
                SELECT * FROM orders
                WHERE run_id = ? AND status IN ('NEW', 'PENDING', 'PARTIALLY_FILLED') AND symbol = ?
            """, (self.run_id, symbol))
        else:
            cursor.execute("""
                SELECT * FROM orders
                WHERE run_id = ? AND status IN ('NEW', 'PENDING', 'PARTIALLY_FILLED')
            """, (self.run_id,))

        return [dict(row) for row in cursor.fetchall()]

    def update_order_status(self, order_id: str, status: str, error_message: Optional[str] = None) -> None:
        """Update order status."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE orders
            SET status = ?, updated_at = ?, error_message = ?
            WHERE order_id = ?
        """, (status, datetime.utcnow().isoformat(), error_message, order_id))

        conn.commit()
        self._audit_log("ORDER", order_id, "STATUS_UPDATE", {"status": status})

    # Fill Management

    def save_fill(self, fill: Fill) -> None:
        """
        Save a fill/execution.

        Args:
            fill: Fill entity
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT OR REPLACE INTO fills (
                fill_id, order_id, run_id, symbol, side, price, quantity,
                quote_quantity, fee_amount, fee_asset, timestamp, trade_id, is_maker
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            fill.trade_id or f"{fill.order_id}_{fill.timestamp.timestamp()}",
            fill.order_id,
            self.run_id,
            fill.symbol,
            fill.side.value if hasattr(fill.side, 'value') else fill.side,
            str(fill.price),
            str(fill.quantity),
            str(fill.quote_quantity),
            str(fill.fee_amount),
            fill.fee_asset,
            fill.timestamp.isoformat(),
            fill.trade_id,
            1 if getattr(fill, 'is_maker', False) else 0,
        ))

        conn.commit()
        self._audit_log("FILL", fill.trade_id, "SAVE", {
            "symbol": fill.symbol,
            "price": str(fill.price),
            "quantity": str(fill.quantity),
        })

    def get_fills_for_order(self, order_id: str) -> list[dict]:
        """Get all fills for an order."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("SELECT * FROM fills WHERE order_id = ?", (order_id,))
        return [dict(row) for row in cursor.fetchall()]

    # Position Management

    def save_position(self, position: Position) -> int:
        """
        Save or update a position.

        Args:
            position: Position entity

        Returns:
            Position ID
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        metadata = json.dumps(getattr(position, 'metadata', None))
        now = datetime.utcnow().isoformat()

        # Check if position exists
        if hasattr(position, 'position_id') and position.position_id:
            cursor.execute("""
                UPDATE positions
                SET current_price = ?, unrealized_pnl = ?, exit_time = ?, exit_price = ?,
                    exit_fee = ?, realized_pnl = ?, is_open = ?, updated_at = ?
                WHERE position_id = ?
            """, (
                str(position.current_price),
                str(getattr(position, 'unrealized_pnl', Decimal("0"))),
                position.exit_time.isoformat() if position.exit_time else None,
                str(position.exit_price) if position.exit_price else None,
                str(getattr(position, 'exit_fee', Decimal("0"))),
                str(getattr(position, 'realized_pnl', Decimal("0"))),
                1 if position.is_open else 0,
                now,
                position.position_id,
            ))
            position_id = position.position_id
        else:
            cursor.execute("""
                INSERT INTO positions (
                    run_id, symbol, side, quantity, entry_price, current_price,
                    entry_time, entry_fee, unrealized_pnl, is_open, strategy_name, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                self.run_id,
                position.symbol,
                position.side.value if hasattr(position.side, 'value') else position.side,
                str(position.quantity),
                str(position.entry_price),
                str(position.current_price),
                position.entry_time.isoformat(),
                str(getattr(position, 'entry_fee', Decimal("0"))),
                str(getattr(position, 'unrealized_pnl', Decimal("0"))),
                1 if position.is_open else 0,
                getattr(position, 'strategy_name', None),
                metadata,
            ))
            position_id = cursor.lastrowid

        conn.commit()
        self._audit_log("POSITION", str(position_id), "SAVE", {
            "symbol": position.symbol,
            "is_open": position.is_open,
        })

        return position_id

    def get_open_positions(self, symbol: Optional[str] = None) -> list[dict]:
        """Get all open positions."""
        conn = self._get_connection()
        cursor = conn.cursor()

        if symbol:
            cursor.execute("""
                SELECT * FROM positions
                WHERE run_id = ? AND is_open = 1 AND symbol = ?
            """, (self.run_id, symbol))
        else:
            cursor.execute("""
                SELECT * FROM positions
                WHERE run_id = ? AND is_open = 1
            """, (self.run_id,))

        return [dict(row) for row in cursor.fetchall()]

    def close_position(self, position_id: int, exit_price: Decimal, exit_fee: Decimal, realized_pnl: Decimal) -> None:
        """Close a position."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            UPDATE positions
            SET is_open = 0, exit_time = ?, exit_price = ?, exit_fee = ?,
                realized_pnl = ?, updated_at = ?
            WHERE position_id = ?
        """, (
            datetime.utcnow().isoformat(),
            str(exit_price),
            str(exit_fee),
            str(realized_pnl),
            datetime.utcnow().isoformat(),
            position_id,
        ))

        conn.commit()
        self._audit_log("POSITION", str(position_id), "CLOSE", {"realized_pnl": str(realized_pnl)})

    # Trade Management

    def save_trade(self, trade: Trade) -> None:
        """
        Save a completed trade (round-trip).

        Args:
            trade: Trade entity
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        metadata = json.dumps(getattr(trade, 'metadata', None))

        cursor.execute("""
            INSERT OR REPLACE INTO trades (
                trade_id, run_id, symbol, side, quantity, entry_price, exit_price,
                entry_time, exit_time, gross_pnl, net_pnl, fees_paid, slippage_cost,
                strategy_name, entry_order_id, exit_order_id, bars_held, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade.trade_id,
            self.run_id,
            trade.symbol,
            trade.side.value if hasattr(trade.side, 'value') else trade.side,
            str(trade.quantity),
            str(trade.entry_price),
            str(trade.exit_price),
            trade.entry_time.isoformat() if trade.entry_time else None,
            trade.exit_time.isoformat() if trade.exit_time else None,
            str(trade.gross_pnl),
            str(trade.net_pnl),
            str(trade.fees_paid),
            str(getattr(trade, 'slippage_cost', Decimal("0"))),
            getattr(trade, 'strategy_name', None),
            getattr(trade, 'entry_order_id', None),
            getattr(trade, 'exit_order_id', None),
            getattr(trade, 'bars_held', None),
            metadata,
        ))

        conn.commit()
        self._audit_log("TRADE", trade.trade_id, "COMPLETE", {
            "symbol": trade.symbol,
            "net_pnl": str(trade.net_pnl),
        })

    def get_trades(self, limit: int = 100) -> list[dict]:
        """Get recent trades."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT * FROM trades
            WHERE run_id = ?
            ORDER BY exit_time DESC
            LIMIT ?
        """, (self.run_id, limit))

        return [dict(row) for row in cursor.fetchall()]

    def get_session_trades(self, run_id: Optional[str] = None) -> list[dict]:
        """Get all trades for a session."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT * FROM trades
            WHERE run_id = ?
            ORDER BY exit_time ASC
        """, (run_id or self.run_id,))

        return [dict(row) for row in cursor.fetchall()]

    # Risk State Management

    def save_risk_state(self, risk_state: RiskState) -> None:
        """
        Save current risk state.

        Args:
            risk_state: RiskState entity
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO risk_state (
                run_id, timestamp, daily_pnl, daily_trades, consecutive_losses,
                is_trading_allowed, kill_switch_triggered, circuit_breaker_tripped,
                api_error_count, ws_disconnect_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            self.run_id,
            datetime.utcnow().isoformat(),
            str(risk_state.daily_pnl),
            risk_state.daily_trades,
            risk_state.consecutive_losses,
            1 if risk_state.is_trading_allowed else 0,
            1 if risk_state.kill_switch_triggered else 0,
            1 if risk_state.circuit_breaker_tripped else 0,
            risk_state.api_error_count,
            risk_state.ws_disconnect_count,
        ))

        conn.commit()

    def get_latest_risk_state(self) -> Optional[dict]:
        """Get latest risk state."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT * FROM risk_state
            WHERE run_id = ?
            ORDER BY timestamp DESC
            LIMIT 1
        """, (self.run_id,))

        row = cursor.fetchone()
        return dict(row) if row else None

    # Audit Logging

    def _audit_log(self, entity_type: str, entity_id: str, action: str, details: Optional[dict] = None) -> None:
        """Write audit log entry."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            INSERT INTO audit_log (run_id, timestamp, event_type, entity_type, entity_id, action, details_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            self.run_id,
            datetime.utcnow().isoformat(),
            f"{entity_type}_{action}",
            entity_type,
            entity_id,
            action,
            json.dumps(details) if details else None,
        ))

        conn.commit()

    def get_audit_log(self, limit: int = 100, event_type: Optional[str] = None) -> list[dict]:
        """Get audit log entries."""
        conn = self._get_connection()
        cursor = conn.cursor()

        if event_type:
            cursor.execute("""
                SELECT * FROM audit_log
                WHERE run_id = ? AND event_type LIKE ?
                ORDER BY timestamp DESC
                LIMIT ?
            """, (self.run_id, f"%{event_type}%", limit))
        else:
            cursor.execute("""
                SELECT * FROM audit_log
                WHERE run_id = ?
                ORDER BY timestamp DESC
                LIMIT ?
            """, (self.run_id, limit))

        return [dict(row) for row in cursor.fetchall()]

    # Session Statistics

    def get_session_stats(self, run_id: Optional[str] = None) -> dict:
        """Get statistics for a session."""
        conn = self._get_connection()
        cursor = conn.cursor()
        rid = run_id or self.run_id

        # Get trade stats
        cursor.execute("""
            SELECT
                COUNT(*) as total_trades,
                SUM(CASE WHEN CAST(net_pnl AS REAL) > 0 THEN 1 ELSE 0 END) as winning_trades,
                SUM(CASE WHEN CAST(net_pnl AS REAL) < 0 THEN 1 ELSE 0 END) as losing_trades,
                SUM(CAST(net_pnl AS REAL)) as net_pnl,
                SUM(CAST(fees_paid AS REAL)) as total_fees,
                AVG(CAST(net_pnl AS REAL)) as avg_pnl
            FROM trades
            WHERE run_id = ?
        """, (rid,))

        row = cursor.fetchone()
        stats = dict(row) if row else {}

        # Get open positions count
        cursor.execute("""
            SELECT COUNT(*) as open_positions
            FROM positions
            WHERE run_id = ? AND is_open = 1
        """, (rid,))

        pos_row = cursor.fetchone()
        stats['open_positions'] = pos_row['open_positions'] if pos_row else 0

        # Calculate win rate
        total = stats.get('total_trades', 0) or 0
        wins = stats.get('winning_trades', 0) or 0
        stats['win_rate'] = wins / total if total > 0 else 0.0

        return stats
