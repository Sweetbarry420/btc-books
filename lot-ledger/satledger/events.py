"""Load a JSON event file and replay it into a ledger.

The event log is the source of truth: the ledger state (lots, mapping,
disposals) is rebuilt by replaying events in order. Same input, same books.
See examples/sample_events.json for the format.
"""
from __future__ import annotations

import json
from datetime import datetime

from .ledger import LotLedger
from .models import Output
from .units import btc, sats


def _amount(d: dict, prefix: str = "") -> int:
    """Amount in msat from one of <prefix>btc, <prefix>sats or <prefix>msat."""
    if f"{prefix}btc" in d:
        return btc(d[f"{prefix}btc"])
    if f"{prefix}sats" in d:
        return sats(d[f"{prefix}sats"])
    if f"{prefix}msat" in d:
        return int(d[f"{prefix}msat"])
    if prefix:
        return 0
    raise ValueError(f"no amount in {d}")


def _t(s: str | None) -> datetime | None:
    if s is None:
        return None
    t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError(f"time needs a timezone: {s}")
    return t


def _lots(v):
    if v is None:
        return None
    return [(lot_id, btc(q) if isinstance(q, str) else int(q)) for lot_id, q in v]


def _container(e: dict) -> str:
    if "container" in e:
        return e["container"]
    return f"utxo:{e['txid']}:{e['vout']}"


def load(data: dict) -> LotLedger:
    st = data.get("settings", {})
    lg = LotLedger(id_scope=st.get("id_scope", "wallet"))
    for w in data.get("wallets", []):
        lg.add_wallet(w["id"], w.get("name"), w.get("custody", "self"),
                      w.get("form_1099da", "none"))
    for so in data.get("standing_orders", []):
        lg.set_standing_order(so["wallet"], so["method"], _t(so["effective_from"]))
    for i, e in enumerate(data.get("events", [])):
        try:
            _apply(lg, e)
        except Exception as ex:
            raise ValueError(f"event #{i} ({e.get('type')} {e.get('txid') or e.get('ref', '')}): {ex}") from ex
    lg.check_invariants()
    return lg


def _apply(lg: LotLedger, e: dict) -> None:
    typ = e["type"]
    if typ == "acquire":
        lg.acquire(_t(e["time"]), e["wallet"], _container(e), _amount(e), e["origin"],
                   e.get("ref") or e.get("txid", ""), e.get("cost_usd"), e.get("usd_per_btc"),
                   e.get("fee_usd", "0"), e.get("purpose", "treasury"), e.get("lot_id"),
                   _t(e.get("origin_date")), e.get("note", ""))
    elif typ == "spend_tx":
        outs = [Output(o["vout"], _amount(o), o["kind"], o.get("to_wallet"), o.get("to_container"))
                for o in e["outputs"]]
        lg.spend_tx(e["txid"], _t(e["time"]), e["wallet"], e["inputs"], outs,
                    _amount(e, "fee_"), e["usd_per_btc"], e.get("proceeds_usd"),
                    e.get("method"), _lots(e.get("lots")), _lots(e.get("transfer_lots")),
                    _t(e.get("identified_at")), e.get("memo", ""))
    elif typ == "sell":
        lg.sell(e["ref"], _t(e["time"]), e["container"], _amount(e), e["proceeds_usd"],
                e.get("fee_usd", "0"), e.get("method"), _lots(e.get("lots")),
                _t(e.get("identified_at")), e.get("memo", ""))
    elif typ == "withdraw":
        lg.withdraw(e["ref"], _t(e["time"]), e["container"], _amount(e), e["to_wallet"],
                    e["to_container"], _amount(e, "fee_"), e["usd_per_btc"], e.get("method"),
                    _lots(e.get("transfer_lots")), _t(e.get("identified_at")), e.get("memo", ""))
    elif typ == "standing_order":
        lg.set_standing_order(e["wallet"], e["method"], _t(e["effective_from"]))
    else:
        raise ValueError(f"unknown event type {typ}")


def load_file(path: str) -> LotLedger:
    with open(path, encoding="utf-8") as f:
        return load(json.load(f))
