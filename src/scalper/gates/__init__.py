"""Profitability gates - enforce validation before live trading."""

from .validator import GateValidator, GateResult

__all__ = [
    "GateValidator",
    "GateResult",
]
