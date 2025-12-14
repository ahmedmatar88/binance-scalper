"""Data replay - feed historical data to backtest engine."""

from decimal import Decimal
from typing import Iterator, Optional

import pandas as pd
from loguru import logger

from ..domain.events import MarketEvent


class DataReplay:
    """
    Replay historical market data for backtesting.

    Converts historical klines into a stream of MarketEvent objects
    that can be processed by the strategy.
    """

    def __init__(self, run_id: str = "") -> None:
        """
        Initialize data replay.

        Args:
            run_id: Run ID for event tagging
        """
        self.run_id = run_id
        self.current_index = 0

    def replay_klines(
        self,
        df: pd.DataFrame,
        symbol: str,
    ) -> Iterator[MarketEvent]:
        """
        Replay klines as MarketEvent stream.

        Args:
            df: DataFrame with OHLCV data
            symbol: Trading symbol

        Yields:
            MarketEvent for each kline
        """
        logger.info(f"Replaying {len(df)} klines for {symbol}")

        for idx, (timestamp, row) in enumerate(df.iterrows()):
            # Create market event from kline
            # We simulate tick data using OHLC prices

            # Yield open tick
            yield MarketEvent(
                symbol=symbol,
                bid_price=Decimal(str(row["open"])),
                ask_price=Decimal(str(row["open"])) * Decimal("1.0001"),  # Simulate 1bp spread
                last_price=Decimal(str(row["open"])),
                last_quantity=Decimal(str(row["volume"] / 4)),  # Distribute volume across ticks
                event_time=timestamp,
                run_id=self.run_id,
            )

            # Yield high tick
            yield MarketEvent(
                symbol=symbol,
                bid_price=Decimal(str(row["high"])),
                ask_price=Decimal(str(row["high"])) * Decimal("1.0001"),
                last_price=Decimal(str(row["high"])),
                last_quantity=Decimal(str(row["volume"] / 4)),
                event_time=timestamp,
                run_id=self.run_id,
            )

            # Yield low tick
            yield MarketEvent(
                symbol=symbol,
                bid_price=Decimal(str(row["low"])),
                ask_price=Decimal(str(row["low"])) * Decimal("1.0001"),
                last_price=Decimal(str(row["low"])),
                last_quantity=Decimal(str(row["volume"] / 4)),
                event_time=timestamp,
                run_id=self.run_id,
            )

            # Yield close tick
            yield MarketEvent(
                symbol=symbol,
                bid_price=Decimal(str(row["close"])),
                ask_price=Decimal(str(row["close"])) * Decimal("1.0001"),
                last_price=Decimal(str(row["close"])),
                last_quantity=Decimal(str(row["volume"] / 4)),
                event_time=timestamp,
                run_id=self.run_id,
            )

            self.current_index = idx

        logger.info(f"Replay complete: {self.current_index + 1} klines processed")

    def replay_multiple_symbols(
        self,
        data_dict: dict[str, pd.DataFrame],
    ) -> Iterator[MarketEvent]:
        """
        Replay multiple symbols in chronological order.

        Args:
            data_dict: Dict mapping symbol to DataFrame

        Yields:
            MarketEvent in chronological order across all symbols
        """
        # Combine all dataframes with symbol column
        all_data = []

        for symbol, df in data_dict.items():
            df_copy = df.copy()
            df_copy["symbol"] = symbol
            all_data.append(df_copy)

        # Concatenate and sort by timestamp
        combined = pd.concat(all_data).sort_index()

        logger.info(f"Replaying {len(combined)} klines across {len(data_dict)} symbols")

        # Replay in chronological order
        for timestamp, row in combined.iterrows():
            symbol = row["symbol"]

            yield MarketEvent(
                symbol=symbol,
                bid_price=Decimal(str(row["close"])),
                ask_price=Decimal(str(row["close"])) * Decimal("1.0001"),
                last_price=Decimal(str(row["close"])),
                last_quantity=Decimal(str(row["volume"])),
                event_time=timestamp,
                run_id=self.run_id,
            )
