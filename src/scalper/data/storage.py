"""Data storage - save and load historical data."""

from pathlib import Path
from typing import Optional

import pandas as pd
from loguru import logger


class DataStorage:
    """
    Store and retrieve historical market data.

    Supports:
    - CSV and Parquet formats
    - Symbol-based organization
    - Efficient chunked reading for large datasets
    """

    def __init__(self, data_dir: Path = Path("data/historical")) -> None:
        """
        Initialize data storage.

        Args:
            data_dir: Directory for storing data files
        """
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def save_klines(
        self,
        symbol: str,
        df: pd.DataFrame,
        interval: str = "1m",
        format: str = "parquet",
    ) -> Path:
        """
        Save klines DataFrame to disk.

        Args:
            symbol: Trading symbol
            df: DataFrame with kline data
            interval: Kline interval
            format: File format ('csv' or 'parquet')

        Returns:
            Path to saved file
        """
        filename = f"{symbol}_{interval}.{format}"
        filepath = self.data_dir / filename

        if format == "parquet":
            df.to_parquet(filepath)
        elif format == "csv":
            df.to_csv(filepath)
        else:
            raise ValueError(f"Unsupported format: {format}")

        logger.info(f"Saved {len(df)} klines to {filepath}")

        return filepath

    def load_klines(
        self,
        symbol: str,
        interval: str = "1m",
        format: str = "parquet",
        start_date: Optional[pd.Timestamp] = None,
        end_date: Optional[pd.Timestamp] = None,
    ) -> Optional[pd.DataFrame]:
        """
        Load klines DataFrame from disk.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            format: File format ('csv' or 'parquet')
            start_date: Optional start date filter
            end_date: Optional end date filter

        Returns:
            DataFrame with kline data, or None if file not found
        """
        filename = f"{symbol}_{interval}.{format}"
        filepath = self.data_dir / filename

        if not filepath.exists():
            logger.warning(f"Data file not found: {filepath}")
            return None

        # Load data
        if format == "parquet":
            df = pd.read_parquet(filepath)
        elif format == "csv":
            df = pd.read_csv(filepath, index_col=0, parse_dates=True)
        else:
            raise ValueError(f"Unsupported format: {format}")

        # Filter by date range if specified
        if start_date:
            df = df[df.index >= start_date]
        if end_date:
            df = df[df.index <= end_date]

        logger.info(f"Loaded {len(df)} klines from {filepath}")

        return df

    def list_available_data(self) -> list[dict]:
        """
        List all available data files.

        Returns:
            List of dicts with file info (symbol, interval, format, path)
        """
        files = []

        for filepath in self.data_dir.glob("*"):
            if filepath.is_file():
                # Parse filename: SYMBOL_INTERVAL.FORMAT
                parts = filepath.stem.split("_")
                if len(parts) >= 2:
                    symbol = parts[0]
                    interval = "_".join(parts[1:])
                    format = filepath.suffix[1:]  # Remove leading dot

                    files.append({
                        "symbol": symbol,
                        "interval": interval,
                        "format": format,
                        "path": str(filepath),
                    })

        return files

    def data_exists(self, symbol: str, interval: str = "1m", format: str = "parquet") -> bool:
        """
        Check if data file exists.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            format: File format

        Returns:
            True if file exists
        """
        filename = f"{symbol}_{interval}.{format}"
        filepath = self.data_dir / filename
        return filepath.exists()

    def get_data_info(self, symbol: str, interval: str = "1m", format: str = "parquet") -> Optional[dict]:
        """
        Get information about stored data.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            format: File format

        Returns:
            Dict with data info (rows, start_date, end_date) or None
        """
        df = self.load_klines(symbol, interval, format)

        if df is None or df.empty:
            return None

        return {
            "rows": len(df),
            "start_date": df.index.min(),
            "end_date": df.index.max(),
            "columns": list(df.columns),
        }
