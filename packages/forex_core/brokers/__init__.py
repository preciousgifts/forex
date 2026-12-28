"""Broker adapter exports."""

from forex_core.brokers.base import BrokerAdapter
from forex_core.brokers.ctrader import CTraderAdapter
from forex_core.brokers.factory import create_broker_adapter
from forex_core.brokers.ibkr import IBKRAdapter
from forex_core.brokers.mt5 import MT5BridgeAdapter
from forex_core.brokers.paper import ClosedTradeRecord, PaperSimulatorAdapter

__all__ = [
    "BrokerAdapter",
    "CTraderAdapter",
    "ClosedTradeRecord",
    "IBKRAdapter",
    "MT5BridgeAdapter",
    "PaperSimulatorAdapter",
    "create_broker_adapter",
]
