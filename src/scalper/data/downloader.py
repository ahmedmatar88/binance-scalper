"""Binance historical data downloader."""

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import httpx
import pandas as pd
from loguru import logger


class BinanceDataDownloader:
    """
    Download historical kline (candlestick) data from Binance.

    Supports:
    - Multiple symbols
    - Multiple timeframes
    - Date range specification
    - Automatic chunking for large date ranges
    - Rate limiting
    """

    def __init__(
        self,
        base_url: str = "https://api.binance.com",
        rate_limit_delay: float = 0.2,
    ) -> None:
        """
        Initialize data downloader.

        Args:
            base_url: Binance API base URL
            rate_limit_delay: Delay between requests (seconds)
        """
        self.base_url = base_url
        self.rate_limit_delay = rate_limit_delay
        self.client = httpx.AsyncClient(timeout=30.0)

    async def download_klines(
        self,
        symbol: str,
        interval: str = "1m",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 1000,
    ) -> pd.DataFrame:
        """
        Download historical klines for a symbol.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            interval: Kline interval (1m, 5m, 15m, 1h, 1d, etc.)
            start_date: Start date (default: 30 days ago)
            end_date: End date (default: now)
            limit: Max klines per request (max 1000)

        Returns:
            DataFrame with OHLCV data
        """
        if start_date is None:
            start_date = datetime.utcnow() - timedelta(days=30)
        if end_date is None:
            end_date = datetime.utcnow()

        logger.info(
            f"Downloading {symbol} {interval} klines from {start_date} to {end_date}"
        )

        all_klines = []
        current_start = start_date

        while current_start < end_date:
            # Download chunk
            klines = await self._fetch_klines_chunk(
                symbol=symbol,
                interval=interval,
                start_time=int(current_start.timestamp() * 1000),
                end_time=int(end_date.timestamp() * 1000),
                limit=limit,
            )

            if not klines:
                break

            all_klines.extend(klines)

            # Update current_start to last kline time + 1ms
            last_time = klines[-1][0]
            current_start = datetime.fromtimestamp(last_time / 1000) + timedelta(
                milliseconds=1
            )

            logger.debug(f"Downloaded {len(klines)} klines, total: {len(all_klines)}")

            # Rate limiting
            await asyncio.sleep(self.rate_limit_delay)

            # Break if we got less than limit (no more data)
            if len(klines) < limit:
                break

        # Convert to DataFrame
        df = self._klines_to_dataframe(all_klines)

        logger.info(f"Downloaded {len(df)} total klines for {symbol}")

        return df

    async def _fetch_klines_chunk(
        self,
        symbol: str,
        interval: str,
        start_time: int,
        end_time: int,
        limit: int,
    ) -> list:
        """
        Fetch single chunk of klines.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Start timestamp (ms)
            end_time: End timestamp (ms)
            limit: Max klines

        Returns:
            List of kline arrays
        """
        url = f"{self.base_url}/api/v3/klines"
        params = {
            "symbol": symbol,
            "interval": interval,
            "startTime": start_time,
            "endTime": end_time,
            "limit": limit,
        }

        try:
            response = await self.client.get(url, params=params)
            response.raise_for_status()
            return response.json()
        except Exception as e:
            logger.error(f"Failed to fetch klines: {e}")
            return []

    def _klines_to_dataframe(self, klines: list) -> pd.DataFrame:
        """
        Convert klines to DataFrame.

        Kline format:
        [
          [
            1499040000000,      // Open time
            "0.01634790",       // Open
            "0.80000000",       // High
            "0.01575800",       // Low
            "0.01577100",       // Close
            "148976.11427815",  // Volume
            1499644799999,      // Close time
            "2434.19055334",    // Quote asset volume
            308,                // Number of trades
            "1756.87402397",    // Taker buy base asset volume
            "28.46694368",      // Taker buy quote asset volume
            "17928899.62484339" // Ignore
          ]
        ]

        Args:
            klines: List of kline arrays

        Returns:
            DataFrame with OHLCV data
        """
        if not klines:
            return pd.DataFrame()

        df = pd.DataFrame(
            klines,
            columns=[
                "open_time",
                "open",
                "high",
                "low",
                "close",
                "volume",
                "close_time",
                "quote_volume",
                "trades",
                "taker_buy_base",
                "taker_buy_quote",
                "ignore",
            ],
        )

        # Convert types
        df["open_time"] = pd.to_datetime(df["open_time"], unit="ms")
        df["close_time"] = pd.to_datetime(df["close_time"], unit="ms")

        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = df[col].astype(float)

        # Set index
        df.set_index("open_time", inplace=True)

        return df

    async def download_multiple_symbols(
        self,
        symbols: list[str],
        interval: str = "1m",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
    ) -> dict[str, pd.DataFrame]:
        """
        Download klines for multiple symbols.

        Args:
            symbols: List of symbols
            interval: Kline interval
            start_date: Start date
            end_date: End date

        Returns:
            Dict mapping symbol to DataFrame
        """
        results = {}

        for symbol in symbols:
            df = await self.download_klines(
                symbol=symbol,
                interval=interval,
                start_date=start_date,
                end_date=end_date,
            )
            results[symbol] = df

        return results

    async def close(self) -> None:
        """Close HTTP client."""
        await self.client.aclose()
