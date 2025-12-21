"""Unit tests for data layer."""

import pytest
import tempfile
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from src.scalper.data.storage import DataStorage


class TestDataStorage:
    """Tests for DataStorage class."""

    @pytest.fixture
    def temp_storage(self, tmp_path):
        """Create temporary data storage."""
        storage = DataStorage(
            data_dir=tmp_path / "data",
            db_path=tmp_path / "test.db",
        )
        yield storage
        storage.close()

    @pytest.fixture
    def sample_klines(self):
        """Create sample klines for testing."""
        base_time = datetime(2024, 1, 1, 0, 0, 0)
        klines = []
        for i in range(100):
            klines.append({
                "symbol": "BTCUSDT",
                "interval": "1m",
                "open_time": base_time + timedelta(minutes=i),
                "close_time": base_time + timedelta(minutes=i+1),
                "open": Decimal("50000") + Decimal(str(i)),
                "high": Decimal("50100") + Decimal(str(i)),
                "low": Decimal("49900") + Decimal(str(i)),
                "close": Decimal("50050") + Decimal(str(i)),
                "volume": Decimal("100.5"),
                "quote_volume": Decimal("5000000"),
                "trades": 1000,
                "taker_buy_volume": Decimal("50.0"),
                "taker_buy_quote_volume": Decimal("2500000"),
            })
        return klines

    def test_store_and_load_klines(self, temp_storage, sample_klines):
        """Test storing and loading klines."""
        # Store klines
        stored = temp_storage.store_klines(sample_klines)
        assert stored == 100

        # Load klines
        loaded = temp_storage.load_klines("BTCUSDT", "1m")
        assert len(loaded) == 100

        # Check first kline
        assert loaded[0]["symbol"] == "BTCUSDT"
        assert loaded[0]["open"] == Decimal("50000")

    def test_load_klines_with_time_filter(self, temp_storage, sample_klines):
        """Test loading klines with time filter."""
        temp_storage.store_klines(sample_klines)

        start = datetime(2024, 1, 1, 0, 30, 0)
        end = datetime(2024, 1, 1, 0, 45, 0)

        loaded = temp_storage.load_klines(
            "BTCUSDT", "1m",
            start_time=start,
            end_time=end,
        )

        # Should get ~15 klines
        assert 10 <= len(loaded) <= 20

    def test_load_klines_with_limit(self, temp_storage, sample_klines):
        """Test loading klines with limit."""
        temp_storage.store_klines(sample_klines)

        loaded = temp_storage.load_klines("BTCUSDT", "1m", limit=10)
        assert len(loaded) == 10

    def test_count_klines(self, temp_storage, sample_klines):
        """Test counting klines."""
        temp_storage.store_klines(sample_klines)

        count = temp_storage.count_klines("BTCUSDT", "1m")
        assert count == 100

        # Non-existent symbol
        count = temp_storage.count_klines("ETHUSDT", "1m")
        assert count == 0

    def test_get_data_range(self, temp_storage, sample_klines):
        """Test getting data range."""
        temp_storage.store_klines(sample_klines)

        start, end = temp_storage.get_data_range("BTCUSDT", "1m")

        assert start is not None
        assert end is not None
        assert start < end

    def test_get_available_data(self, temp_storage, sample_klines):
        """Test getting available data summary."""
        temp_storage.store_klines(sample_klines)

        # Add some 5m data
        klines_5m = [
            {
                **k,
                "interval": "5m",
            }
            for k in sample_klines[:20]
        ]
        temp_storage.store_klines(klines_5m)

        available = temp_storage.get_available_data()

        assert "BTCUSDT" in available
        assert "1m" in available["BTCUSDT"]
        assert "5m" in available["BTCUSDT"]

    def test_delete_klines(self, temp_storage, sample_klines):
        """Test deleting klines."""
        temp_storage.store_klines(sample_klines)

        assert temp_storage.count_klines("BTCUSDT", "1m") == 100

        # Delete half
        deleted = temp_storage.delete_klines(
            "BTCUSDT", "1m",
            start_time=datetime(2024, 1, 1, 0, 50, 0),
        )

        assert deleted > 0
        assert temp_storage.count_klines("BTCUSDT", "1m") < 100

    def test_csv_save_and_load(self, temp_storage, sample_klines, tmp_path):
        """Test CSV save and load."""
        # Save to CSV
        csv_path = temp_storage.save_klines_csv(
            sample_klines,
            "BTCUSDT",
            "1m",
            output_dir=tmp_path,
        )

        assert csv_path.exists()

        # Load from CSV
        loaded = temp_storage.load_klines_csv(csv_path)
        assert len(loaded) == 100

    def test_csv_streaming(self, temp_storage, sample_klines, tmp_path):
        """Test streaming CSV load."""
        csv_path = temp_storage.save_klines_csv(
            sample_klines,
            "BTCUSDT",
            "1m",
            output_dir=tmp_path,
        )

        # Stream load
        count = 0
        for kline in temp_storage.load_klines_csv_stream(csv_path):
            count += 1
            assert "open" in kline

        assert count == 100

    def test_store_and_load_trades(self, temp_storage):
        """Test storing and loading trades."""
        trades = [
            {
                "symbol": "BTCUSDT",
                "agg_trade_id": 12345,
                "price": Decimal("50000"),
                "quantity": Decimal("1.5"),
                "first_trade_id": 1000,
                "last_trade_id": 1010,
                "timestamp": datetime(2024, 1, 1, 12, 0, 0),
                "is_buyer_maker": True,
            },
            {
                "symbol": "BTCUSDT",
                "agg_trade_id": 12346,
                "price": Decimal("50001"),
                "quantity": Decimal("0.5"),
                "first_trade_id": 1011,
                "last_trade_id": 1015,
                "timestamp": datetime(2024, 1, 1, 12, 0, 1),
                "is_buyer_maker": False,
            },
        ]

        stored = temp_storage.store_trades(trades)
        assert stored == 2

        loaded = temp_storage.load_trades("BTCUSDT")
        assert len(loaded) == 2
        assert loaded[0]["price"] == Decimal("50000")

    def test_upsert_klines(self, temp_storage, sample_klines):
        """Test upserting klines (update on conflict)."""
        # Store initial klines
        temp_storage.store_klines(sample_klines)
        assert temp_storage.count_klines("BTCUSDT", "1m") == 100

        # Modify first kline
        modified_klines = [
            {
                **sample_klines[0],
                "close": Decimal("99999"),
            }
        ]

        # Store again (should update)
        temp_storage.store_klines(modified_klines)

        # Count should still be 100
        assert temp_storage.count_klines("BTCUSDT", "1m") == 100

        # Check value was updated
        loaded = temp_storage.load_klines("BTCUSDT", "1m", limit=1)
        assert loaded[0]["close"] == Decimal("99999")


class TestDataStorageEdgeCases:
    """Edge case tests for DataStorage."""

    def test_empty_database(self, tmp_path):
        """Test operations on empty database."""
        storage = DataStorage(db_path=tmp_path / "empty.db")

        assert storage.count_klines("BTCUSDT", "1m") == 0
        assert storage.load_klines("BTCUSDT", "1m") == []
        assert storage.get_data_range("BTCUSDT", "1m") == (None, None)
        assert storage.get_available_data() == {}

        storage.close()

    def test_invalid_kline_handling(self, tmp_path):
        """Test handling of invalid klines."""
        storage = DataStorage(db_path=tmp_path / "test.db")

        # Missing required field
        invalid_klines = [
            {
                "symbol": "BTCUSDT",
                # Missing other fields
            }
        ]

        # Should handle gracefully
        stored = storage.store_klines(invalid_klines)
        assert stored == 0

        storage.close()

    def test_close_and_reopen(self, tmp_path, sample_klines=None):
        """Test closing and reopening connection."""
        db_path = tmp_path / "reopen.db"

        # Create and store data
        storage1 = DataStorage(db_path=db_path)
        klines = [
            {
                "symbol": "BTCUSDT",
                "interval": "1m",
                "open_time": datetime(2024, 1, 1),
                "close_time": datetime(2024, 1, 1, 0, 1),
                "open": Decimal("50000"),
                "high": Decimal("50100"),
                "low": Decimal("49900"),
                "close": Decimal("50050"),
                "volume": Decimal("100"),
                "quote_volume": Decimal("5000000"),
                "trades": 1000,
                "taker_buy_volume": Decimal("50"),
                "taker_buy_quote_volume": Decimal("2500000"),
            }
        ]
        storage1.store_klines(klines)
        storage1.close()

        # Reopen and verify data
        storage2 = DataStorage(db_path=db_path)
        count = storage2.count_klines("BTCUSDT", "1m")
        assert count == 1
        storage2.close()
