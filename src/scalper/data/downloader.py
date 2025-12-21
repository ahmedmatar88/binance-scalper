"""Historical data downloader for Binance klines."""

import asyncio
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Optional

import httpx
from loguru import logger

from ..ops.config import TradingMode


class DataDownloader:
    """
    Downloads historical kline (candlestick) data from Binance.

    Features:
    - Fetches klines at various intervals (1s, 1m, 5m, etc.)
    - Handles pagination for large date ranges
    - Respects rate limits
    - Saves to CSV format
    """

    # Binance kline intervals
    VALID_INTERVALS = [
        "1s", "1m", "3m", "5m", "15m", "30m",
        "1h", "2h", "4h", "6h", "8h", "12h",
        "1d", "3d", "1w", "1M",
    ]

    # Max klines per request
    MAX_LIMIT = 1000

    def __init__(
        self,
        base_url: str = "https://api.binance.com",
        testnet_url: str = "https://testnet.binance.vision",
        mode: TradingMode = TradingMode.PAPER,
        request_timeout: float = 30.0,
    ) -> None:
        """
        Initialize data downloader.

        Args:
            base_url: Binance API base URL
            testnet_url: Testnet API URL
            mode: Trading mode
            request_timeout: Request timeout in seconds
        """
        self.base_url = testnet_url if mode == TradingMode.TESTNET else base_url
        self.request_timeout = request_timeout

        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=request_timeout,
        )

        logger.info("Initialized DataDownloader", base_url=self.base_url)

    async def close(self) -> None:
        """Close HTTP client."""
        await self.client.aclose()

    async def download_klines(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: Optional[datetime] = None,
        limit: int = MAX_LIMIT,
    ) -> list[dict]:
        """
        Download klines for a symbol.

        Args:
            symbol: Trading symbol (e.g., "BTCUSDT")
            interval: Kline interval (e.g., "1m", "5m", "1h")
            start_time: Start time
            end_time: End time (defaults to now)
            limit: Max klines per request

        Returns:
            List of kline dictionaries
        """
        if interval not in self.VALID_INTERVALS:
            raise ValueError(f"Invalid interval: {interval}. Valid: {self.VALID_INTERVALS}")

        end_time = end_time or datetime.utcnow()
        all_klines = []

        # Convert to milliseconds
        start_ms = int(start_time.timestamp() * 1000)
        end_ms = int(end_time.timestamp() * 1000)

        logger.info(
            "Downloading klines",
            symbol=symbol,
            interval=interval,
            start=start_time.isoformat(),
            end=end_time.isoformat(),
        )

        current_start = start_ms

        while current_start < end_ms:
            params = {
                "symbol": symbol,
                "interval": interval,
                "startTime": current_start,
                "endTime": end_ms,
                "limit": min(limit, self.MAX_LIMIT),
            }

            try:
                response = await self.client.get("/api/v3/klines", params=params)
                response.raise_for_status()
                klines = response.json()

                if not klines:
                    break

                # Parse klines
                for k in klines:
                    kline = self._parse_kline(k, symbol, interval)
                    all_klines.append(kline)

                # Update start time for next batch
                last_close_time = klines[-1][6]  # Close time is index 6
                current_start = last_close_time + 1

                logger.debug(
                    f"Downloaded {len(klines)} klines",
                    total=len(all_klines),
                    last_time=datetime.fromtimestamp(last_close_time / 1000).isoformat(),
                )

                # Rate limit protection
                await asyncio.sleep(0.1)

            except httpx.HTTPStatusError as e:
                logger.error("HTTP error downloading klines", error=str(e))
                raise
            except Exception as e:
                logger.error("Error downloading klines", error=str(e))
                raise

        logger.info(
            "Kline download complete",
            symbol=symbol,
            interval=interval,
            total_klines=len(all_klines),
        )

        return all_klines

    def _parse_kline(self, raw: list, symbol: str, interval: str) -> dict:
        """
        Parse raw kline array into dictionary.

        Binance kline format:
        [
            0: Open time (ms),
            1: Open price,
            2: High price,
            3: Low price,
            4: Close price,
            5: Volume (base asset),
            6: Close time (ms),
            7: Quote asset volume,
            8: Number of trades,
            9: Taker buy base volume,
            10: Taker buy quote volume,
            11: Ignore
        ]
        """
        return {
            "symbol": symbol,
            "interval": interval,
            "open_time": datetime.fromtimestamp(raw[0] / 1000),
            "open": Decimal(str(raw[1])),
            "high": Decimal(str(raw[2])),
            "low": Decimal(str(raw[3])),
            "close": Decimal(str(raw[4])),
            "volume": Decimal(str(raw[5])),
            "close_time": datetime.fromtimestamp(raw[6] / 1000),
            "quote_volume": Decimal(str(raw[7])),
            "trades": int(raw[8]),
            "taker_buy_volume": Decimal(str(raw[9])),
            "taker_buy_quote_volume": Decimal(str(raw[10])),
        }

    async def download_trades(
        self,
        symbol: str,
        start_time: datetime,
        end_time: Optional[datetime] = None,
        limit: int = 1000,
    ) -> list[dict]:
        """
        Download historical trades for a symbol.

        Args:
            symbol: Trading symbol
            start_time: Start time
            end_time: End time
            limit: Max trades per request

        Returns:
            List of trade dictionaries
        """
        end_time = end_time or datetime.utcnow()
        all_trades = []

        start_ms = int(start_time.timestamp() * 1000)
        end_ms = int(end_time.timestamp() * 1000)

        logger.info(
            "Downloading trades",
            symbol=symbol,
            start=start_time.isoformat(),
            end=end_time.isoformat(),
        )

        current_start = start_ms

        while current_start < end_ms:
            params = {
                "symbol": symbol,
                "startTime": current_start,
                "endTime": end_ms,
                "limit": limit,
            }

            try:
                response = await self.client.get("/api/v3/aggTrades", params=params)
                response.raise_for_status()
                trades = response.json()

                if not trades:
                    break

                for t in trades:
                    trade = self._parse_trade(t, symbol)
                    all_trades.append(trade)

                # Update start time
                last_time = trades[-1]["T"]
                current_start = last_time + 1

                logger.debug(
                    f"Downloaded {len(trades)} trades",
                    total=len(all_trades),
                )

                await asyncio.sleep(0.1)

            except Exception as e:
                logger.error("Error downloading trades", error=str(e))
                raise

        logger.info(
            "Trade download complete",
            symbol=symbol,
            total_trades=len(all_trades),
        )

        return all_trades

    def _parse_trade(self, raw: dict, symbol: str) -> dict:
        """Parse raw aggregated trade."""
        return {
            "symbol": symbol,
            "agg_trade_id": raw["a"],
            "price": Decimal(str(raw["p"])),
            "quantity": Decimal(str(raw["q"])),
            "first_trade_id": raw["f"],
            "last_trade_id": raw["l"],
            "timestamp": datetime.fromtimestamp(raw["T"] / 1000),
            "is_buyer_maker": raw["m"],
        }

    async def download_and_save(
        self,
        symbol: str,
        interval: str,
        start_time: datetime,
        end_time: Optional[datetime] = None,
        output_dir: Path = Path("data"),
    ) -> Path:
        """
        Download klines and save to CSV.

        Args:
            symbol: Trading symbol
            interval: Kline interval
            start_time: Start time
            end_time: End time
            output_dir: Output directory

        Returns:
            Path to saved CSV file
        """
        klines = await self.download_klines(
            symbol=symbol,
            interval=interval,
            start_time=start_time,
            end_time=end_time,
        )

        if not klines:
            raise ValueError("No klines downloaded")

        # Create output directory
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Generate filename
        start_str = start_time.strftime("%Y%m%d")
        end_str = (end_time or datetime.utcnow()).strftime("%Y%m%d")
        filename = f"{symbol}_{interval}_{start_str}_{end_str}.csv"
        filepath = output_dir / filename

        # Write CSV
        import csv

        with open(filepath, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=klines[0].keys())
            writer.writeheader()
            writer.writerows(klines)

        logger.info(f"Saved {len(klines)} klines to {filepath}")

        return filepath


async def download_historical_data(
    symbols: list[str],
    interval: str = "1m",
    days: int = 30,
    output_dir: Path = Path("data/historical"),
) -> dict[str, Path]:
    """
    Convenience function to download historical data for multiple symbols.

    Args:
        symbols: List of trading symbols
        interval: Kline interval
        days: Number of days to download
        output_dir: Output directory

    Returns:
        Dictionary mapping symbol to file path
    """
    downloader = DataDownloader()
    end_time = datetime.utcnow()
    start_time = end_time - timedelta(days=days)

    results = {}

    try:
        for symbol in symbols:
            filepath = await downloader.download_and_save(
                symbol=symbol,
                interval=interval,
                start_time=start_time,
                end_time=end_time,
                output_dir=output_dir,
            )
            results[symbol] = filepath
    finally:
        await downloader.close()

    return results
