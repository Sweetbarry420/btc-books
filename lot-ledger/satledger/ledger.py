"""The cost-basis lot ledger engine.

Lots are accounting units. Containers (UTXOs, exchange accounts) are where the
coins physically sit. The mapping between them is many-to-many, as the spec
asks: a UTXO can hold pieces of several lots, and a lot can be spread over
several UTXOs.

Which lots a spend consumes is decided by the identification method (FIFO,
LIFO, HIFO, specific ID), not by which UTXOs the wallet's coin selection
happened to pick. The spec says "coin selection is not an accounting event";
US rules since 2025 agree: you may identify any units held in the same wallet
(Treas. Reg. 1.1012-1(j)). When the chosen lots sit on UTXOs that were not
spent, the mapping is rebalanced by swapping lot pieces between UTXOs, so the
mapping always adds up on both sides.

Set id_scope="inputs" for the stricter reading of the spec, where only lots
mapped to the spent inputs can be consumed.
"""
from __future__ import annotations

import copy
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Iterable

from .models import (
    Container, Custody, Disposal, LedgerState, Lot, Method, Origin, Output,
    Report1099DA, Wallet, Warning,
)
from .units import split_cents, usd, value_usd


class LedgerError(Exception):
    pass


def utxo_id(txid: str, vout: int) -> str:
    return f"utxo:{txid}:{vout}"


class LotLedger:
    def __init__(self, id_scope: str = "wallet"):
        if id_scope not in ("wallet", "inputs"):
            raise ValueError("id_scope must be 'wallet' or 'inputs'")
        self.id_scope = id_scope
        self.s = LedgerState()
        self._lot_seq = 0

    # ------------------------------------------------------------------ setup
    def add_wallet(self, wallet_id: str, name: str | None = None,
                   custody: Custody | str = Custody.SELF,
                   form_1099da: Report1099DA | str = Report1099DA.NONE) -> Wallet:
        w = Wallet(wallet_id, name or wallet_id, Custody(custody), Report1099DA(form_1099da))
        self.s.wallets[wallet_id] = w
        return w

    def set_standing_order(self, wallet_id: str, method: Method | str,
                           effective_from: datetime) -> None:
        """Record a standing lot-selection order for a wallet. It only applies
        to disposals at or after effective_from, so it must be recorded before
        the sale it covers."""
        self._wallet(wallet_id)
        m = Method(method)
        if m == Method.SPECIFIC:
            raise LedgerError("a standing order must be fifo, lifo or hifo")
        orders = self.s.standing_orders.setdefault(wallet_id, [])
        orders.append((effective_from, m))
        orders.sort(key=lambda t: t[0])

    # ---------------------------------------------------------------- acquire
    def acquire(self, time: datetime, wallet_id: str, container_id: str,
                qty_msat: int, origin: Origin | str, origin_ref: str,
                cost_usd: Decimal | str | None = None,
                usd_per_btc: Decimal | str | None = None,
                fee_usd: Decimal | str = "0", purpose: str = "treasury",
                lot_id: str | None = None, origin_date: datetime | None = None,
                note: str = "") -> Lot:
        """Create a lot and map it to the container that received the coins.

        Basis:
          purchased     cost_usd + fee_usd (Treas. Reg. 1.1012-1(h))
          mined/received/earned/fee_refund
                        fair market value when received (qty x usd_per_btc),
                        unless cost_usd is given
          opening       cost_usd as carried in; pass origin_date for the
                        original acquisition date
        """
        self._wallet(wallet_id)
        origin = Origin(origin)
        if qty_msat <= 0:
            raise LedgerError("quantity must be positive")
        if cost_usd is not None:
            basis = usd(cost_usd) + usd(fee_usd)
        elif origin == Origin.PURCHASED:
            raise LedgerError("a purchase needs cost_usd")
        elif origin == Origin.OPENING:
            raise LedgerError("an opening lot needs cost_usd")
        else:
            if usd_per_btc is None:
                raise LedgerError(f"{origin.value} needs usd_per_btc to set fair market value")
            basis = value_usd(qty_msat, usd_per_btc) + usd(fee_usd)

        if lot_id is None:
            self._lot_seq += 1
            lot_id = f"L{self._lot_seq:06d}"
        if lot_id in self.s.lots:
            raise LedgerError(f"duplicate lot id {lot_id}")
        lot = Lot(lot_id, origin, origin_ref, origin_date or time, qty_msat, basis,
                  purpose=purpose, note=note)
        self.s.lots[lot_id] = lot

        c = self.s.containers.get(container_id)
        if c is None:
            c = Container(container_id, wallet_id, self._kind_of(container_id))
            self.s.containers[container_id] = c
        elif c.wallet_id != wallet_id:
            raise LedgerError(f"{container_id} belongs to wallet {c.wallet_id}")
        elif c.spent:
            raise LedgerError(f"{container_id} is already spent")
        c.value_msat += qty_msat
        self._add_map(container_id, lot_id, qty_msat)
        return lot

    # ------------------------------------------------------------ on-chain tx
    def spend_tx(self, txid: str, time: datetime, wallet_id: str,
                 inputs: Iterable[str], outputs: Iterable[Output], fee_msat: int,
                 usd_per_btc: Decimal | str, proceeds_usd: Decimal | str | None = None,
                 method: Method | str | None = None,
                 lots: list[tuple[str, int]] | None = None,
                 transfer_lots: list[tuple[str, int]] | None = None,
                 identified_at: datetime | None = None, memo: str = "") -> list[Disposal]:
        """Post a confirmed on-chain transaction that spends from wallet_id.

        outputs: every output of the tx that matters to us.
          external  paid to someone else -> disposal
          change    back to this wallet  -> inherits leftover lots
          transfer  to another wallet you own -> lots move, basis and date kept
          burn      value sent to OP_RETURN / unspendable -> disposal, $0 proceeds
        fee_msat: network fee. Its units are disposed of too.
        usd_per_btc: the rate used to value the payment (the payment service's
          rate, per the spec). proceeds_usd overrides the value of the
          external outputs, e.g. the exact USD invoice you paid off.
        """
        inputs = list(inputs)
        outputs = list(outputs)
        w = self._wallet(wallet_id)
        if not inputs:
            raise LedgerError("a spend needs inputs")
        in_total = 0
        for cid in inputs:
            c = self.s.containers.get(cid)
            if c is None:
                raise LedgerError(f"unknown input {cid}")
            if c.wallet_id != wallet_id:
                raise LedgerError(f"input {cid} belongs to wallet {c.wallet_id}")
            if c.spent:
                raise LedgerError(f"input {cid} already spent by {c.spent_by}")
            if c.kind != "utxo":
                raise LedgerError(f"{cid} is not a UTXO; use sell() or withdraw()")
            in_total += c.value_msat
        out_total = sum(o.value_msat for o in outputs)
        if in_total != out_total + fee_msat:
            raise LedgerError(
                f"{txid}: inputs {in_total} msat != outputs {out_total} + fee {fee_msat}")

        ext = sum(o.value_msat for o in outputs if o.kind == "external")
        burn = sum(o.value_msat for o in outputs if o.kind == "burn")
        xfer = sum(o.value_msat for o in outputs if o.kind == "transfer")
        for o in outputs:
            if o.kind not in ("external", "change", "transfer", "burn"):
                raise LedgerError(f"unknown output kind {o.kind}")
            if o.kind == "transfer" and not o.to_wallet:
                raise LedgerError("a transfer output needs to_wallet")

        dispose = ext + burn + fee_msat
        if ext > 0:
            kind = "payment"
            proceeds = usd(proceeds_usd) if proceeds_usd is not None else value_usd(ext, usd_per_btc)
        else:
            # No outside payment: only the fee (and any burn) leaves. The fee
            # units are disposed of for the miner's service, at market value.
            kind = "fee"
            proceeds = value_usd(fee_msat, usd_per_btc)

        dest_change = [(utxo_id(txid, o.vout), wallet_id, o.value_msat)
                       for o in outputs if o.kind == "change"]
        dest_xfer = [(o.to_container or utxo_id(txid, o.vout), o.to_wallet, o.value_msat)
                     for o in outputs if o.kind == "transfer"]

        return self._execute(txid, time, w, inputs, dispose, xfer, dest_change, dest_xfer,
                             proceeds, kind, method, lots, transfer_lots, identified_at, memo)

    # ------------------------------------------------------- custodial account
    def sell(self, ref: str, time: datetime, container_id: str, qty_msat: int,
             proceeds_usd: Decimal | str, fee_usd: Decimal | str = "0",
             method: Method | str | None = None, lots: list[tuple[str, int]] | None = None,
             identified_at: datetime | None = None, memo: str = "") -> list[Disposal]:
        """Sell from a custodial account for cash. A USD fee reduces proceeds
        (Treas. Reg. 1.1001-7(b)(2))."""
        c = self._account(container_id)
        w = self._wallet(c.wallet_id)
        if qty_msat > c.value_msat:
            raise LedgerError(f"{container_id} holds {c.value_msat} msat, cannot sell {qty_msat}")
        proceeds = usd(proceeds_usd) - usd(fee_usd)
        keep = c.value_msat - qty_msat
        dest_change = [(container_id, c.wallet_id, keep)] if keep else []
        return self._execute(ref, time, w, [container_id], qty_msat, 0, dest_change, [],
                             proceeds, "sale", method, lots, None, identified_at, memo)

    def withdraw(self, ref: str, time: datetime, container_id: str, qty_msat: int,
                 to_wallet: str, to_container: str, fee_msat: int,
                 usd_per_btc: Decimal | str, method: Method | str | None = None,
                 transfer_lots: list[tuple[str, int]] | None = None,
                 identified_at: datetime | None = None, memo: str = "") -> list[Disposal]:
        """Move qty_msat from a custodial account to another wallet you own.
        fee_msat is withheld by the exchange on top of qty_msat; those units
        are disposed of (IRS digital asset FAQ 81)."""
        c = self._account(container_id)
        w = self._wallet(c.wallet_id)
        self._wallet(to_wallet)
        if qty_msat + fee_msat > c.value_msat:
            raise LedgerError(f"{container_id} holds {c.value_msat} msat")
        keep = c.value_msat - qty_msat - fee_msat
        dest_change = [(container_id, c.wallet_id, keep)] if keep else []
        proceeds = value_usd(fee_msat, usd_per_btc)
        return self._execute(ref, time, w, [container_id], fee_msat, qty_msat, dest_change,
                             [(to_container, to_wallet, qty_msat)], proceeds, "fee",
                             method, None, transfer_lots, identified_at, memo)

    # --------------------------------------------------------------- the core
    def _execute(self, ref, time, w: Wallet, inputs, dispose_msat, xfer_msat,
                 dest_change, dest_xfer, proceeds: Decimal, kind: str,
                 method, lots, transfer_lots, identified_at, memo) -> list[Disposal]:
        backup = copy.deepcopy(self.s)  # all-or-nothing: restore on any error
        try:
            return self._execute_inner(ref, time, w, inputs, dispose_msat, xfer_msat,
                                       dest_change, dest_xfer, proceeds, kind, method,
                                       lots, transfer_lots, identified_at, memo)
        except Exception:
            self.s = backup
            raise

    def _execute_inner(self, ref, time, w, inputs, dispose_msat, xfer_msat, dest_change,
                       dest_xfer, proceeds, kind, method, lots, transfer_lots,
                       identified_at, memo) -> list[Disposal]:
        m = self._resolve_method(ref, time, w.wallet_id, method, lots, transfer_lots, identified_at)

        pool = self._pool(w.wallet_id, inputs)
        # 1) disposal pieces, 2) transfer pieces from what is left.
        d_pieces = self._select(ref, pool, dispose_msat, m, lots if m == Method.SPECIFIC else None)
        for lot_id, q in d_pieces:
            pool[lot_id] -= q
        t_pieces = self._select(ref, pool, xfer_msat, m,
                                transfer_lots if m == Method.SPECIFIC else None)

        # Record disposals; split proceeds across pieces by quantity, exact to the cent.
        disposals: list[Disposal] = []
        if d_pieces:
            shares = split_cents(proceeds, [q for _, q in d_pieces])
            for (lot_id, q), p in zip(d_pieces, shares):
                lot = self.s.lots[lot_id]
                basis = self._consume(lot, q)
                d = Disposal(ref, time, w.wallet_id, lot_id, q, lot.origin_date, basis, p,
                             kind, m, memo)
                disposals.append(d)
                self.s.disposals.append(d)

        # Transferred pieces keep their lot (and so their basis and date); the
        # basis travels with them, nothing is consumed.
        self._rebalance(w.wallet_id, inputs, d_pieces, t_pieces, dest_change, dest_xfer, ref)
        return disposals

    def _resolve_method(self, ref, time, wallet_id, method, lots, transfer_lots,
                        identified_at) -> Method:
        """Decide which identification method governs this event.

        Per-event choices (method or specific lots) count only if recorded no
        later than the event (Treas. Reg. 1.1012-1(j)(2)). If identified_at is
        missing we take it as recorded at the event time. A late identification
        is ignored with a warning, and the wallet's standing order (or the FIFO
        default) applies instead.
        """
        chosen = None
        if lots or transfer_lots:
            chosen = Method.SPECIFIC
        elif method is not None:
            chosen = Method(method)
        if chosen is not None:
            if identified_at is None or identified_at <= time:
                return chosen
            self.s.warnings.append(Warning(
                ref, f"lot choice ({chosen.value}) recorded {identified_at.isoformat()}, "
                     f"after the transaction at {time.isoformat()}; ignored, default applied"))
        order = None
        for eff, m in self.s.standing_orders.get(wallet_id, []):
            if eff <= time:
                order = m
        return order or Method.FIFO

    def _pool(self, wallet_id: str, inputs: list[str]) -> dict[str, int]:
        """Lot quantities eligible for identification."""
        pool: dict[str, int] = defaultdict(int)
        if self.id_scope == "inputs":
            cids = inputs
        else:
            cids = [c.container_id for c in self.s.containers.values()
                    if c.wallet_id == wallet_id and not c.spent]
        for cid in cids:
            for lot_id, q in self.s.mapping.get(cid, {}).items():
                pool[lot_id] += q
        return pool

    def _select(self, ref, pool: dict[str, int], need: int, m: Method,
                specific: list[tuple[str, int]] | None) -> list[tuple[str, int]]:
        if need == 0:
            if specific:
                raise LedgerError(f"{ref}: specific lots given but nothing to identify")
            return []
        if m == Method.SPECIFIC:
            if specific is None:
                raise LedgerError(f"{ref}: specific identification needs a lot list")
            total = sum(q for _, q in specific)
            if total != need:
                raise LedgerError(f"{ref}: specific lots total {total} msat, need {need}")
            avail = dict(pool)
            for lot_id, q in specific:
                if avail.get(lot_id, 0) < q:
                    raise LedgerError(
                        f"{ref}: lot {lot_id} has {avail.get(lot_id, 0)} msat in this wallet, need {q}")
                avail[lot_id] -= q
            return [(l, q) for l, q in specific if q > 0]

        lots = [self.s.lots[l] for l, q in pool.items() if q > 0]
        if m == Method.FIFO:
            lots.sort(key=lambda x: (x.origin_date, x.lot_id))
        elif m == Method.LIFO:
            lots.sort(key=lambda x: (x.origin_date, x.lot_id), reverse=True)
        elif m == Method.HIFO:
            lots.sort(key=lambda x: (-x.unit_cost, x.origin_date, x.lot_id))
        out, left = [], need
        for lot in lots:
            if left == 0:
                break
            q = min(left, pool[lot.lot_id])
            out.append((lot.lot_id, q))
            left -= q
        if left:
            raise LedgerError(f"{ref}: wallet short by {left} msat of identified lots")
        return out

    def _consume(self, lot: Lot, q: int) -> Decimal:
        """Take q msat off a lot; return its share of basis. The last piece
        takes whatever basis is left, so a lot's pieces always add up."""
        if q > lot.remaining_msat:
            raise LedgerError(f"lot {lot.lot_id} over-consumed")
        if q == lot.remaining_msat:
            basis = lot.remaining_basis
        else:
            basis = usd(lot.remaining_basis * q / lot.remaining_msat)
        lot.remaining_msat -= q
        lot.remaining_basis -= basis
        return basis

    def _rebalance(self, wallet_id, inputs, d_pieces, t_pieces, dest_change, dest_xfer, ref):
        """Update the lot-to-container mapping after a spend.

        leftover = (lots on the inputs) - (lots consumed or transferred).
        A negative entry means a lot was identified from a UTXO that was not
        spent; we swap: take that lot off the unspent UTXO and give the UTXO an
        equal amount of the inputs' surplus lots. What remains is exactly the
        change, which inherits it.
        """
        in_map: dict[str, int] = defaultdict(int)
        for cid in inputs:
            for l, q in self.s.mapping.get(cid, {}).items():
                in_map[l] += q
        used: dict[str, int] = defaultdict(int)
        for l, q in list(d_pieces) + list(t_pieces):
            used[l] += q

        diff = {l: in_map.get(l, 0) - used.get(l, 0) for l in set(in_map) | set(used)}
        surplus = [[l, q] for l, q in self._lot_order(diff) if q > 0]
        deficits = [(l, -q) for l, q in self._lot_order(diff) if q < 0]

        def take_surplus(n: int) -> list[tuple[str, int]]:
            got = []
            while n:
                if not surplus:
                    raise LedgerError(f"{ref}: mapping rebalance ran out of surplus")
                l, q = surplus[0]
                t = min(q, n)
                got.append((l, t))
                n -= t
                surplus[0][1] -= t
                if surplus[0][1] == 0:
                    surplus.pop(0)
            return got

        input_set = set(inputs)
        for lot_id, need in deficits:
            holders = sorted(cid for cid, mp in self.s.mapping.items()
                             if lot_id in mp and cid not in input_set
                             and self.s.containers[cid].wallet_id == wallet_id
                             and not self.s.containers[cid].spent)
            for cid in holders:
                if need == 0:
                    break
                t = min(need, self.s.mapping[cid][lot_id])
                self._add_map(cid, lot_id, -t)
                for l, q in take_surplus(t):
                    self._add_map(cid, l, q)
                need -= t
            if need:
                raise LedgerError(f"{ref}: lot {lot_id} not found in wallet for swap")

        # Inputs are spent; their mappings go away.
        for cid in inputs:
            c = self.s.containers[cid]
            self.s.mapping.pop(cid, None)
            if c.kind == "utxo":
                c.spent, c.spent_by = True, ref
            c.value_msat = 0

        # Change inherits the leftover lots, transfers carry their own lots.
        self._fill(dest_change, [(l, q) for l, q in surplus], ref)
        self._fill(dest_xfer, list(t_pieces), ref)

    def _fill(self, dests, pieces, ref):
        pieces = [list(p) for p in pieces if p[1] > 0]
        if sum(v for _, _, v in dests) != sum(q for _, q in pieces):
            raise LedgerError(f"{ref}: lots do not cover outputs")
        for cid, wallet_id, value in dests:
            self._wallet(wallet_id)
            c = self.s.containers.get(cid)
            if c is None:
                c = Container(cid, wallet_id, self._kind_of(cid))
                self.s.containers[cid] = c
            elif c.wallet_id != wallet_id:
                raise LedgerError(f"{cid} belongs to wallet {c.wallet_id}")
            c.value_msat += value
            left = value
            while left:
                l, q = pieces[0]
                t = min(q, left)
                self._add_map(cid, l, t)
                left -= t
                pieces[0][1] -= t
                if pieces[0][1] == 0:
                    pieces.pop(0)

    # ---------------------------------------------------------------- helpers
    def _lot_order(self, d: dict[str, int]):
        return sorted(d.items(), key=lambda kv: (self.s.lots[kv[0]].origin_date, kv[0]))

    def _add_map(self, cid: str, lot_id: str, q: int) -> None:
        mp = self.s.mapping.setdefault(cid, {})
        mp[lot_id] = mp.get(lot_id, 0) + q
        if mp[lot_id] < 0:
            raise LedgerError(f"negative mapping {cid}/{lot_id}")
        if mp[lot_id] == 0:
            del mp[lot_id]

    def _wallet(self, wallet_id: str) -> Wallet:
        w = self.s.wallets.get(wallet_id)
        if w is None:
            raise LedgerError(f"unknown wallet {wallet_id}")
        return w

    def _account(self, cid: str) -> Container:
        c = self.s.containers.get(cid)
        if c is None or c.kind != "account":
            raise LedgerError(f"{cid} is not a known account")
        return c

    @staticmethod
    def _kind_of(cid: str) -> str:
        if cid.startswith("utxo:"):
            return "utxo"
        if cid.startswith("acct:"):
            return "account"
        if cid.startswith("ln:"):
            return "ln_channel"
        raise LedgerError(f"container id must start with utxo:, acct: or ln: ({cid})")

    # ------------------------------------------------------------- read side
    def mapping_rows(self) -> list[dict]:
        """The spec's Lot_UTXO_Mapping table, for live containers."""
        rows = []
        for cid, mp in sorted(self.s.mapping.items()):
            for lot_id, q in sorted(mp.items()):
                rows.append({"container": cid, "lot_id": lot_id, "quantity_msat": q})
        return rows

    def wallet_balance(self, wallet_id: str) -> int:
        return sum(c.value_msat for c in self.s.containers.values()
                   if c.wallet_id == wallet_id and not c.spent)

    def check_invariants(self) -> None:
        """Raises if the books don't tie out."""
        per_lot: dict[str, int] = defaultdict(int)
        for cid, mp in self.s.mapping.items():
            c = self.s.containers[cid]
            if c.spent:
                raise LedgerError(f"spent {cid} still mapped")
            if sum(mp.values()) != c.value_msat:
                raise LedgerError(f"{cid}: mapped {sum(mp.values())} != value {c.value_msat}")
            for l, q in mp.items():
                per_lot[l] += q
        for c in self.s.containers.values():
            if not c.spent and c.value_msat and c.container_id not in self.s.mapping:
                raise LedgerError(f"{c.container_id} has value but no lots")
        for lot in self.s.lots.values():
            if per_lot.get(lot.lot_id, 0) != lot.remaining_msat:
                raise LedgerError(
                    f"lot {lot.lot_id}: mapped {per_lot.get(lot.lot_id, 0)} != remaining {lot.remaining_msat}")
            if lot.remaining_msat == 0 and lot.remaining_basis != 0:
                raise LedgerError(f"lot {lot.lot_id}: basis left on an empty lot")
            if lot.remaining_basis < 0:
                raise LedgerError(f"lot {lot.lot_id}: negative basis")
