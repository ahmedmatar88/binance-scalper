"""Data storage for historical market data."""

import csv
import sqlite3
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Iterator, Optional

from loguru import logger


class DataStorage:
    """
    Storage layer for historical market data.

    Supports:
    - CSV file reading/writing
    - SQLite database for efficient queries
    - Streaming data loading for memory efficiency
    """

    def __init__(
        self,
        data_dir: Path = Path("data"),
        db_path: Optional[Path] = None,
    ) -> None:
        """
        Initialize data storage.

        Args:
            data_dir: Directory for data files
            db_path: Optional SQLite database path
        """
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)

        self.db_path = db_path or (self.data_dir / "market_data.db")
        self._connection: Optional[sqlite3.Connection] = None

        logger.info("Initialized DataStorage", data_dir=str(self.data_dir))

    def _get_connection(self) -> sqlite3.Connection:
        """Get or create SQLite connection."""
        if self._connection is None:
            self._connection = sqlite3.connect(str(self.db_path))
            self._connection.row_factory = sqlite3.Row
            self._init_schema()
        return self._connection

    def _init_schema(self) -> None:
        """Initialize database schema."""
        conn = self._connection
        cursor = conn.cursor()

        # Klines table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS klines (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                interval TEXT NOT NULL,
                open_time INTEGER NOT NULL,
                close_time INTEGER NOT NULL,
                open TEXT NOT NULL,
                high TEXT NOT NULL,
                low TEXT NOT NULL,
                close TEXT NOT NULL,
                volume TEXT NOT NULL,
                quote_volume TEXT NOT NULL,
                trades INTEGER NOT NULL,
                taker_buy_volume TEXT NOT NULL,
                taker_buy_quote_volume TEXT NOT NULL,
                UNIQUE(symbol, interval, open_time)
            )
        """)

        # Trades table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                agg_trade_id INTEGER NOT NULL,
                price TEXT NOT NULL,
                quantity TEXT NOT NULL,
                first_trade_id INTEGER NOT NULL,
                last_trade_id INTEGER NOT NULL,
                timestamp INTEGER NOT NULL,
                is_buyer_maker INTEGER NOT NULL,
                UNIQUE(symbol, agg_trade_id)
            )
        """)

        # Indexes for efficient queries
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_klines_symbol_interval_time
            ON klines(symbol, interval, open_time)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_trades_symbol_time
            ON trades(symbol, timestamp)
        """)

        conn.commit()
        logger.debug("Database schema initialized")

    def close(self) -> None:
        """Close database connection."""
        if self._connection:
            self._connection.close()
            self._connection = None

    # CSV Operations

    def load_klines_csv(self, filepath: Path) -> list[dict]:
        """
        Load klines from CSV file.

        Args:
            filepath: Path to CSV file

        Returns:
            List of kline dictionaries
        """
        klines = []

        with open(filepath, "r", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                kline = self._parse_csv_kline(row)
                klines.append(kline)

        logger.info(f"Loaded {len(klines)} klines from {filepath}")
        return klines

    def load_klines_csv_stream(self, filepath: Path) -> Iterator[dict]:
        """
        Stream klines from CSV file (memory efficient).

        Args:
            filepath: Path to CSV file

        Yields:
            Kline dictionaries
        """
        with open(filepath, "r", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                yield self._parse_csv_kline(row)

    def _parse_csv_kline(self, row: dict) -> dict:
        """Parse CSV row to kline dict."""
        return {
            "symbol": row.get("symbol", ""),
            "interval": row.get("interval", ""),
            "open_time": datetime.fromisoformat(row["open_time"]) if isinstance(row.get("open_time"), str) else row.get("open_time"),
            "close_time": datetime.fromisoformat(row["close_time"]) if isinstance(row.get("close_time"), str) else row.get("close_time"),
            "open": Decimal(str(row["open"])),
            "high": Decimal(str(row["high"])),
            "low": Decimal(str(row["low"])),
            "close": Decimal(str(row["close"])),
            "volume": Decimal(str(row["volume"])),
            "quote_volume": Decimal(str(row.get("quote_volume", "0"))),
            "trades": int(row.get("trades", 0)),
            "taker_buy_volume": Decimal(str(row.get("taker_buy_volume", "0"))),
            "taker_buy_quote_volume": Decimal(str(row.get("taker_buy_quote_volume", "0"))),
        }

    def save_klines_csv(
        self,
        klines: list[dict],
        symbol: str,
        interval: str,
        output_dir: Optional[Path] = None,
    ) -> Path:
        """
        Save klines to CSV file.

        Args:
            klines: List of kline dictionaries
            symbol: Trading symbol
            interval: Kline interval
            output_dir: Output directory (defaults to data_dir)

        Returns:
            Path to saved file
        """
        output_dir = output_dir or self.data_dir
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Generate filename
        if klines:
            start = klines[0]["open_time"]
            end = klines[-1]["open_time"]
            if isinstance(start, datetime):
                start_str = start.strftime("%Y%m%d")
            else:
                start_str = str(start)[:8]
            if isinstance(end, datetime):
                end_str = end.strftime("%Y%m%d")
            else:
                end_str = str(end)[:8]
            filename = f"{symbol}_{interval}_{start_str}_{end_str}.csv"
        else:
            filename = f"{symbol}_{interval}.csv"

        filepath = output_dir / filename

        # Write CSV
        fieldnames = [
            "symbol", "interval", "open_time", "close_time",
            "open", "high", "low", "close", "volume",
            "quote_volume", "trades", "taker_buy_volume", "taker_buy_quote_volume",
        ]

        with open(filepath, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()

            for kline in klines:
                row = {k: str(v) if isinstance(v, (Decimal, datetime)) else v for k, v in kline.items()}
                writer.writerow(row)

        logger.info(f"Saved {len(klines)} klines to {filepath}")
        return filepath

    # SQLite Operations

    def store_klines(self, klines: list[dict]) -> int:
        """
        Store klines in SQLite database.

        Args:
            klines: List of kline dictionaries

        Returns:
            Number of klines stored
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        count = 0
        for kline in klines:
            try:
                open_time = kline["open_time"]
                close_time = kline["close_time"]

                if isinstance(open_time, datetime):
                    open_time = int(open_time.timestamp() * 1000)
                if isinstance(close_time, datetime):
                    close_time = int(close_time.timestamp() * 1000)

                cursor.execute("""
                    INSERT OR REPLACE INTO klines (
                        symbol, interval, open_time, close_time,
                        open, high, low, close, volume,
                        quote_volume, trades, taker_buy_volume, taker_buy_quote_volume
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    kline["symbol"],
                    kline["interval"],
                    open_time,
                    close_time,
                    str(kline["open"]),
                    str(kline["high"]),
                    str(kline["low"]),
                    str(kline["close"]),
                    str(kline["volume"]),
                    str(kline.get("quote_volume", "0")),
                    int(kline.get("trades", 0)),
                    str(kline.get("taker_buy_volume", "0")),
                    str(kline.get("taker_buy_quote_volume", "0")),
                ))
                count += 1
            except Exception as e:
                logger.warning(f"Failed to store kline: {e}")

        conn.commit()
        logger.info(f"Stored {count} klines in database")
        return count

    def load_klines(
        self,
        symbol: str,
        interval: str,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: Optional[int] = None,
    ) -> list[dict]:
        """
        Load klines from SQLite database.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Start time filter
            end_time: End time filter
            limit: Maximum number of klines

        Returns:
            List of kline dictionaries
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        query = "SELECT * FROM klines WHERE symbol = ? AND interval = ?"
        params = [symbol, interval]

        if start_time:
            query += " AND open_time >= ?"
            params.append(int(start_time.timestamp() * 1000))

        if end_time:
            query += " AND open_time <= ?"
            params.append(int(end_time.timestamp() * 1000))

        query += " ORDER BY open_time ASC"

        if limit:
            query += " LIMIT ?"
            params.append(limit)

        cursor.execute(query, params)
        rows = cursor.fetchall()

        klines = []
        for row in rows:
            kline = {
                "symbol": row["symbol"],
                "interval": row["interval"],
                "open_time": datetime.fromtimestamp(row["open_time"] / 1000),
                "close_time": datetime.fromtimestamp(row["close_time"] / 1000),
                "open": Decimal(row["open"]),
                "high": Decimal(row["high"]),
                "low": Decimal(row["low"]),
                "close": Decimal(row["close"]),
                "volume": Decimal(row["volume"]),
                "quote_volume": Decimal(row["quote_volume"]),
                "trades": row["trades"],
                "taker_buy_volume": Decimal(row["taker_buy_volume"]),
                "taker_buy_quote_volume": Decimal(row["taker_buy_quote_volume"]),
            }
            klines.append(kline)

        logger.debug(f"Loaded {len(klines)} klines from database")
        return klines

    def store_trades(self, trades: list[dict]) -> int:
        """
        Store trades in SQLite database.

        Args:
            trades: List of trade dictionaries

        Returns:
            Number of trades stored
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        count = 0
        for trade in trades:
            try:
                timestamp = trade["timestamp"]
                if isinstance(timestamp, datetime):
                    timestamp = int(timestamp.timestamp() * 1000)

                cursor.execute("""
                    INSERT OR REPLACE INTO trades (
                        symbol, agg_trade_id, price, quantity,
                        first_trade_id, last_trade_id, timestamp, is_buyer_maker
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    trade["symbol"],
                    trade["agg_trade_id"],
                    str(trade["price"]),
                    str(trade["quantity"]),
                    trade["first_trade_id"],
                    trade["last_trade_id"],
                    timestamp,
                    1 if trade["is_buyer_maker"] else 0,
                ))
                count += 1
            except Exception as e:
                logger.warning(f"Failed to store trade: {e}")

        conn.commit()
        logger.info(f"Stored {count} trades in database")
        return count

    def load_trades(
        self,
        symbol: str,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: Optional[int] = None,
    ) -> list[dict]:
        """
        Load trades from SQLite database.

        Args:
            symbol: Trading symbol
            start_time: Start time filter
            end_time: End time filter
            limit: Maximum number of trades

        Returns:
            List of trade dictionaries
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        query = "SELECT * FROM trades WHERE symbol = ?"
        params = [symbol]

        if start_time:
            query += " AND timestamp >= ?"
            params.append(int(start_time.timestamp() * 1000))

        if end_time:
            query += " AND timestamp <= ?"
            params.append(int(end_time.timestamp() * 1000))

        query += " ORDER BY timestamp ASC"

        if limit:
            query += " LIMIT ?"
            params.append(limit)

        cursor.execute(query, params)
        rows = cursor.fetchall()

        trades = []
        for row in rows:
            trade = {
                "symbol": row["symbol"],
                "agg_trade_id": row["agg_trade_id"],
                "price": Decimal(row["price"]),
                "quantity": Decimal(row["quantity"]),
                "first_trade_id": row["first_trade_id"],
                "last_trade_id": row["last_trade_id"],
                "timestamp": datetime.fromtimestamp(row["timestamp"] / 1000),
                "is_buyer_maker": bool(row["is_buyer_maker"]),
            }
            trades.append(trade)

        logger.debug(f"Loaded {len(trades)} trades from database")
        return trades

    def get_available_data(self) -> dict[str, list[str]]:
        """
        Get list of available data in database.

        Returns:
            Dictionary mapping symbols to available intervals
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT DISTINCT symbol, interval
            FROM klines
            ORDER BY symbol, interval
        """)

        result = {}
        for row in cursor.fetchall():
            symbol = row["symbol"]
            interval = row["interval"]
            if symbol not in result:
                result[symbol] = []
            result[symbol].append(interval)

        return result

    def get_data_range(
        self,
        symbol: str,
        interval: str,
    ) -> tuple[Optional[datetime], Optional[datetime]]:
        """
        Get date range for available data.

        Args:
            symbol: Trading symbol
            interval: Kline interval

        Returns:
            Tuple of (start_time, end_time) or (None, None) if no data
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT MIN(open_time) as min_time, MAX(open_time) as max_time
            FROM klines
            WHERE symbol = ? AND interval = ?
        """, (symbol, interval))

        row = cursor.fetchone()
        if row and row["min_time"] is not None:
            return (
                datetime.fromtimestamp(row["min_time"] / 1000),
                datetime.fromtimestamp(row["max_time"] / 1000),
            )

        return None, None

    def count_klines(self, symbol: str, interval: str) -> int:
        """Count klines for a symbol/interval."""
        conn = self._get_connection()
        cursor = conn.cursor()

        cursor.execute("""
            SELECT COUNT(*) as count
            FROM klines
            WHERE symbol = ? AND interval = ?
        """, (symbol, interval))

        row = cursor.fetchone()
        return row["count"] if row else 0

    def delete_klines(
        self,
        symbol: str,
        interval: str,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
    ) -> int:
        """
        Delete klines from database.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Delete from this time
            end_time: Delete until this time

        Returns:
            Number of deleted records
        """
        conn = self._get_connection()
        cursor = conn.cursor()

        query = "DELETE FROM klines WHERE symbol = ? AND interval = ?"
        params = [symbol, interval]

        if start_time:
            query += " AND open_time >= ?"
            params.append(int(start_time.timestamp() * 1000))

        if end_time:
            query += " AND open_time <= ?"
            params.append(int(end_time.timestamp() * 1000))

        cursor.execute(query, params)
        count = cursor.rowcount
        conn.commit()

        logger.info(f"Deleted {count} klines from database")
        return count
