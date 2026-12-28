"""Isolated MT5 Windows/Wine REST bridge server.

Run on the Windows/Wine host where the MetaTrader 5 terminal & `MetaTrader5` package live:
    uvicorn bridges.mt5_windows_bridge.app:app --host 0.0.0.0 --port 8090
"""

import hmac
import os
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, status
from pydantic import BaseModel

app = FastAPI(title="MT5 Windows/Wine Bridge", version="0.1.0")


def _require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    expected = os.getenv("MT5_BRIDGE_API_KEY", "")
    if not expected or not x_api_key or not hmac.compare_digest(x_api_key, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid bridge key")


def _mt5() -> Any:
    import MetaTrader5 as mt5

    if not mt5.initialize():
        raise HTTPException(status_code=503, detail=f"MT5 initialize failed: {mt5.last_error()}")
    return mt5


class OrderPayload(BaseModel):
    idempotency_key: str
    symbol: str
    side: str
    order_type: str = "market"
    lots: float
    sl: float
    tp: float
    price: float | None = None
    comment: str = ""


class SltpPayload(BaseModel):
    sl: float | None = None
    tp: float | None = None


class ClosePayload(BaseModel):
    lots: float | None = None


class FlattenPayload(BaseModel):
    reason: str = "kill_switch"


@app.get("/health", dependencies=[Depends(_require_api_key)])
def health() -> dict[str, str]:
    _mt5()
    return {"status": "ok", "bridge": "mt5"}


@app.get("/account", dependencies=[Depends(_require_api_key)])
def account() -> dict[str, Any]:
    mt5 = _mt5()
    info = mt5.account_info()
    return {
        "currency": info.currency,
        "balance": info.balance,
        "equity": info.equity,
        "margin": info.margin,
        "margin_free": info.margin_free,
        "profit": info.profit,
    }


@app.get("/quote", dependencies=[Depends(_require_api_key)])
def quote(symbol: str) -> dict[str, Any]:
    mt5 = _mt5()
    tick = mt5.symbol_info_tick(symbol)
    info = mt5.symbol_info(symbol)
    pip = info.point * 10 if info.digits in (3, 5) else info.point
    return {
        "ts": datetime.fromtimestamp(tick.time, tz=UTC).isoformat(),
        "bid": tick.bid,
        "ask": tick.ask,
        "spread_pips": round((tick.ask - tick.bid) / pip, 2),
    }


@app.get("/positions", dependencies=[Depends(_require_api_key)])
def positions() -> dict[str, Any]:
    mt5 = _mt5()
    raw = mt5.positions_get() or []
    return {
        "positions": [
            {
                "ticket": p.ticket,
                "pair": f"{p.symbol[:3]}/{p.symbol[3:6]}",
                "side": "buy" if p.type == mt5.ORDER_TYPE_BUY else "sell",
                "lots": p.volume,
                "price_open": p.price_open,
                "price_current": p.price_current,
                "sl": p.sl,
                "tp": p.tp,
                "profit": p.profit,
                "swap": p.swap,
                "opened_at": datetime.fromtimestamp(p.time, tz=UTC).isoformat(),
            }
            for p in raw
        ]
    }


@app.post("/orders", dependencies=[Depends(_require_api_key)])
def place_order(body: OrderPayload) -> dict[str, Any]:
    mt5 = _mt5()
    tick = mt5.symbol_info_tick(body.symbol)
    is_buy = body.side.lower() == "buy"
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": body.symbol,
        "volume": body.lots,
        "type": mt5.ORDER_TYPE_BUY if is_buy else mt5.ORDER_TYPE_SELL,
        "price": tick.ask if is_buy else tick.bid,
        "sl": body.sl,
        "tp": body.tp,
        "deviation": 20,
        "comment": body.comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    res = mt5.order_send(req)
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(status_code=400, detail=f"MT5 order_send failed: {res.retcode}")
    return {"order": res.order, "deal": res.deal, "price": res.price, "state": "filled"}


@app.patch("/positions/{ticket}/sltp", dependencies=[Depends(_require_api_key)])
def modify_sltp(ticket: int, body: SltpPayload) -> dict[str, Any]:
    mt5 = _mt5()
    res = mt5.order_send(
        {"action": mt5.TRADE_ACTION_SLTP, "position": ticket, "sl": body.sl, "tp": body.tp}
    )
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(status_code=400, detail=f"MT5 SLTP modify failed: {res.retcode}")
    return {"status": "ok"}


@app.post("/positions/{ticket}/close", dependencies=[Depends(_require_api_key)])
def close_position(ticket: int, body: ClosePayload) -> dict[str, Any]:
    mt5 = _mt5()
    pos_list = mt5.positions_get(ticket=ticket)
    if not pos_list:
        raise HTTPException(status_code=404, detail="Position not found")
    pos = pos_list[0]
    tick = mt5.symbol_info_tick(pos.symbol)
    opp_type = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
    price = tick.bid if pos.type == mt5.ORDER_TYPE_BUY else tick.ask
    res = mt5.order_send(
        {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": body.lots or pos.volume,
            "type": opp_type,
            "position": ticket,
            "price": price,
            "deviation": 20,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
    )
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        raise HTTPException(status_code=400, detail=f"MT5 close failed: {res.retcode}")
    return {"price": res.price, "ticket": ticket}


@app.post("/positions/close-all", dependencies=[Depends(_require_api_key)])
def close_all(body: FlattenPayload) -> dict[str, Any]:
    mt5 = _mt5()
    closed = []
    for pos in mt5.positions_get() or []:
        closed.append(close_position(pos.ticket, ClosePayload()))
    return {"reason": body.reason, "closed": closed}
