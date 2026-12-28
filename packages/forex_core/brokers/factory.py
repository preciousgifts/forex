"""BrokerAdapter factory selecting Paper, cTrader, IBKR, or MT5 Bridge from settings."""

import os
from collections.abc import Mapping

from forex_core.brokers.base import BrokerAdapter
from forex_core.brokers.ctrader import CTraderAdapter
from forex_core.brokers.ibkr import IBKRAdapter
from forex_core.brokers.mt5 import MT5BridgeAdapter
from forex_core.brokers.paper import PaperSimulatorAdapter
from forex_core.contracts.enums import BrokerType
from forex_core.contracts.market import PairSpec
from forex_core.settings import Settings


def create_broker_adapter(
    settings: Settings,
    pair_specs: Mapping[str, PairSpec],
) -> BrokerAdapter:
    """Instantiate the configured BrokerAdapter implementation."""
    broker = settings.active_broker
    if broker == BrokerType.PAPER:
        return PaperSimulatorAdapter(
            account_id=settings.default_account_id,
            pair_specs=pair_specs,
        )
    if broker == BrokerType.CTRADER:
        return CTraderAdapter(
            client_id=os.getenv("CTRADER_CLIENT_ID", ""),
            client_secret=os.getenv("CTRADER_CLIENT_SECRET", ""),
            access_token=os.getenv("CTRADER_ACCESS_TOKEN", ""),
            account_id=os.getenv("CTRADER_ACCOUNT_ID", settings.default_account_id),
            env=os.getenv("CTRADER_ENV", "demo"),
        )
    if broker == BrokerType.IBKR:
        return IBKRAdapter(
            host=os.getenv("IBKR_HOST", "ib-gateway"),
            port=int(os.getenv("IBKR_PORT", "4002")),
            client_id=int(os.getenv("IBKR_CLIENT_ID", "11")),
            account_id=os.getenv("IBKR_ACCOUNT_ID", settings.default_account_id),
        )
    if broker == BrokerType.MT5:
        return MT5BridgeAdapter(
            bridge_url=os.getenv("MT5_BRIDGE_URL", ""),
            api_key=os.getenv("MT5_BRIDGE_API_KEY", ""),
            account_id=settings.default_account_id,
        )
    raise ValueError(f"Unsupported broker type: {broker}")
