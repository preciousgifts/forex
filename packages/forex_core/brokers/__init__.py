"""Broker adapter exports."""

from forex_core.brokers.base import BrokerAdapter
from forex_core.brokers.paper import ClosedTradeRecord, PaperSimulatorAdapter

__all__ = ["BrokerAdapter", "ClosedTradeRecord", "PaperSimulatorAdapter"]
