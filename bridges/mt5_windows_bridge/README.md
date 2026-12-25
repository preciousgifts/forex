# MT5 Windows / Wine Bridge (Phase 6 — Priority 3)

The official `MetaTrader5` Python package requires a running MetaTrader 5 terminal on Windows (or Wine). To keep the Linux microservices cluster clean and reliable, MT5 integration runs behind an isolated authenticated HTTP/gRPC bridge implemented here in Phase 6.

`services/execution_svc` communicates with this bridge using the exact same `BrokerAdapter` interface used by `PaperSimulatorAdapter`, `CTraderAdapter`, and `IBKRAdapter`.
