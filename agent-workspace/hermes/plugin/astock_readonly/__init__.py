"""AStock read-only Hermes plugin."""

from .client import AStockAPIError, AStockReadOnlyClient
from .plugin import register

__all__ = ["AStockAPIError", "AStockReadOnlyClient", "register"]
