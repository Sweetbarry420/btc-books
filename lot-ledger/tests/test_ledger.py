from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from satledger import LedgerError, LotLedger, Output, btc, sats, utxo_id
from satledger.report import build_rows, is_long_term, to_csv, totals
from satledger.units import split_cents, value_usd

UTC = timezone.utc


def t(y, m, d, h=12):
    return datetime(y, m, d, h, tzinfo=UTC)


def three_lots(scope="wallet"):
    """Cold wallet with three purchases, each on its own UTXO.
    L1 1 BTC @ $30,000 (2023-01-10)
    L2 1 BTC @ $60,000 (2024-03-01)
    L3 1 BTC @ $45,000 (2025-02-01)"""
    lg = LotLedger(id_scope=scope)
    lg.add_wallet("cold")
    lg.acquire(t(2023, 1, 10), "cold", utxo_id("a1", 0), btc("1"), "purchased", "a1", cost_usd="30000")
    lg.acquire(t(2024, 3, 1), "cold", utxo_id("a2", 0), btc("1"), "purchased", "a2", cost_usd="60000")
    lg.acquire(t(2025, 2, 1), "cold", utxo_id("a3", 0), btc("1"), "purchased", "a3", cost_usd="45000")
    return lg


def pay_half(lg, method=None, lots=None, identified_at=None, inputs=("utxo:a3:0",)):
    """Pay 0.5 BTC to a vendor from UTXO a3, fee 1,000 sats, change back."""
    fee = sats(1000)
    return lg.spend_tx("p1", t(2025, 6, 1), "cold", list(inputs),
                       [Output(0, btc("0.5"), "external"),
                        Output(1, btc("1") - btc("0.5") - fee, "change")],
                       fee, usd_per_btc="100000", method=method, lots=lots,
                       identified_at=identified_at)


# ------------------------------------------------------------ selection methods
@pytest.mark.parametrize("method,expected_lot,expected_basis", [
    ("fifo", "L000001", D("15000.30")),   # 0.50001 BTC of the $30k lot
    ("lifo", "L000003", D("22500.45")),   # 0.50001 BTC of the $45k lot
    ("hifo", "L000002", D("30000.60")),   # 0.50001 BTC of the $60k lot
])
def test_methods_pick_expected_lot(method, expected_lot, expected_basis):
    lg = three_lots()
    ds = pay_half(lg, method=method)
    assert [d.lot_id for d in ds] == [expected_lot]
    assert ds[0].qty_msat == btc("0.5") + sats(1000)
    assert ds[0].basis_usd == expected_basis
    # Proceeds = value of what the vendor got: 0.5 BTC x $100k. Fee units carry no extra proceeds.
    assert ds[0].proceeds_usd == D("50000.00")
    lg.check_invariants()


def test_default_is_fifo_without_any_choice():
    lg = three_lots()
    ds = pay_half(lg)
    assert ds[0].lot_id == "L000001" and ds[0].method_used.value == "fifo"


def test_standing_order_applies_only_after_it_was_recorded():
    lg = three_lots()
    lg.set_standing_order("cold", "hifo", t(2025, 7, 1))   # after the June payment
    ds = pay_half(lg)
    assert ds[0].lot_id == "L000001"                       # FIFO still
    lg2 = three_lots()
    lg2.set_standing_order("cold", "hifo", t(2025, 5, 1))
    assert pay_half(lg2)[0].lot_id == "L000002"


def test_late_specific_identification_is_ignored_with_warning():
    lg = three_lots()
    q = btc("0.5") + sats(1000)
    ds = pay_half(lg, lots=[("L000002", q)], identified_at=t(2025, 6, 2))
    assert ds[0].lot_id == "L000001"
    assert lg.s.warnings and "after the transaction" in lg.s.warnings[0].message


def test_specific_id_across_lots():
    lg = three_lots()
    ds = pay_half(lg, lots=[("L000002", btc("0.3")), ("L000003", btc("0.2") + sats(1000))])
    assert [(d.lot_id, d.qty_msat) for d in ds] == [("L000002", btc("0.3")),
                                                     ("L000003", btc("0.2") + sats(1000))]
    # Proceeds split by quantity and add back to the total exactly.
    assert sum(d.proceeds_usd for d in ds) == D("50000.00")
    lg.check_invariants()


def test_specific_id_must_cover_exact_amount():
    lg = three_lots()
    with pytest.raises(LedgerError):
        pay_half(lg, lots=[("L000002", btc("0.5"))])   # forgot the fee units
    lg.check_invariants()                                # failed call left books untouched
    assert not lg.s.disposals


# --------------------------------------------------------- UTXO <-> lot mapping
def test_change_inherits_leftover_lots_when_lot_is_on_input():
    lg = three_lots()
    pay_half(lg, method="lifo")                 # L3 sits on the spent input a3
    change = utxo_id("p1", 1)
    assert lg.s.mapping[change] == {"L000003": btc("0.5") - sats(1000)}
    assert lg.s.containers["utxo:a3:0"].spent
    lg.check_invariants()


def test_wallet_scope_swaps_lots_when_identified_lot_was_not_spent():
    """Spend UTXO a3 (holds L3) but FIFO picks L1 (on a1). After the swap:
    a1 holds the rest of L1 plus 0.50001 of L3; change holds 0.49999 of L3."""
    lg = three_lots()
    pay_half(lg, method="fifo")
    sold = btc("0.5") + sats(1000)
    assert lg.s.mapping["utxo:a1:0"] == {"L000001": btc("1") - sold, "L000003": sold}
    assert lg.s.mapping[utxo_id("p1", 1)] == {"L000003": btc("1") - sold}
    lg.check_invariants()
    assert lg.s.lots["L000001"].status == "partially_consumed"
    assert lg.s.lots["L000003"].status == "active"


def test_inputs_scope_only_uses_lots_on_spent_inputs():
    lg = three_lots(scope="inputs")
    ds = pay_half(lg, method="fifo")
    assert ds[0].lot_id == "L000003"
    lg.check_invariants()


def test_utxo_can_hold_many_lots_and_lot_can_span_many_utxos():
    lg = three_lots()
    # Consolidate a1 + a2 into one UTXO, then split it into two outputs.
    fee = sats(500)
    lg.spend_tx("c1", t(2025, 3, 1), "cold", ["utxo:a1:0", "utxo:a2:0"],
                [Output(0, btc("2") - fee, "change")], fee, usd_per_btc="90000", method="fifo")
    assert set(lg.s.mapping["utxo:c1:0"]) == {"L000001", "L000002"}
    lg.spend_tx("c2", t(2025, 3, 2), "cold", ["utxo:c1:0"],
                [Output(0, btc("1.5"), "change"), Output(1, btc("0.5") - fee - fee, "change")],
                fee, usd_per_btc="90000", method="fifo")
    holders_of_l2 = [cid for cid, mp in lg.s.mapping.items() if "L000002" in mp]
    assert len(holders_of_l2) == 2
    lg.check_invariants()


# ----------------------------------------------------------------------- fees
def test_purchase_fee_adds_to_basis():
    lg = LotLedger()
    lg.add_wallet("w")
    lot = lg.acquire(t(2025, 1, 1), "w", "utxo:b:0", btc("0.1"), "purchased", "b",
                     cost_usd="9000", fee_usd="12.50")
    assert lot.cost_usd == D("9012.50")


def test_self_consolidation_fee_is_a_small_disposal():
    lg = three_lots()
    fee = sats(2000)
    ds = lg.spend_tx("c1", t(2025, 6, 1), "cold", ["utxo:a1:0"],
                     [Output(0, btc("1") - fee, "change")], fee, usd_per_btc="100000")
    assert len(ds) == 1 and ds[0].kind == "fee"
    assert ds[0].qty_msat == fee
    assert ds[0].proceeds_usd == D("2.00")     # 2,000 sats at $100k
    assert ds[0].basis_usd == D("0.60")        # 2,000 sats at $30k
    lg.check_invariants()


def test_transfer_to_own_wallet_keeps_basis_and_date():
    lg = three_lots()
    lg.add_wallet("hot")
    fee = sats(1000)
    ds = lg.spend_tx("x1", t(2025, 6, 1), "cold", ["utxo:a1:0"],
                     [Output(0, btc("0.4"), "transfer", to_wallet="hot"),
                      Output(1, btc("0.6") - fee, "change")],
                     fee, usd_per_btc="100000", method="fifo")
    assert [d.kind for d in ds] == ["fee"]
    assert lg.s.mapping["utxo:x1:0"] == {"L000001": btc("0.4")}
    assert lg.s.containers["utxo:x1:0"].wallet_id == "hot"
    # Selling from the hot wallet later uses L1's original date and basis.
    out = lg.spend_tx("x2", t(2025, 7, 1), "hot", ["utxo:x1:0"],
                      [Output(0, btc("0.4") - fee, "external")], fee, usd_per_btc="110000")
    assert out[0].lot_id == "L000001"
    assert out[0].acquired == t(2023, 1, 10)
    assert out[0].basis_usd == D("12000.00")
    lg.check_invariants()


def test_hot_wallet_cannot_use_cold_wallet_lots():
    """Per-wallet pools: a spend can never identify lots in another wallet."""
    lg = three_lots()
    lg.add_wallet("hot")
    lg.acquire(t(2025, 5, 1), "hot", "utxo:h:0", btc("0.1"), "purchased", "h", cost_usd="9500")
    with pytest.raises(LedgerError):
        lg.spend_tx("y", t(2025, 6, 1), "hot", ["utxo:h:0"],
                    [Output(0, btc("0.1") - sats(500), "external")], sats(500),
                    usd_per_btc="100000", lots=[("L000001", btc("0.1"))])


def test_unbalanced_tx_rejected():
    lg = three_lots()
    with pytest.raises(LedgerError):
        lg.spend_tx("bad", t(2025, 6, 1), "cold", ["utxo:a1:0"],
                    [Output(0, btc("0.5"), "external")], sats(100), usd_per_btc="1")


# ------------------------------------------------------------ custodial account
def test_exchange_buy_sell_withdraw():
    lg = LotLedger()
    lg.add_wallet("kraken", custody="broker", form_1099da="basis_reported")
    lg.add_wallet("cold")
    acct = "acct:kraken"
    lg.acquire(t(2025, 1, 5), "kraken", acct, btc("0.2"), "purchased", "k1", cost_usd="19000", fee_usd="50")
    lg.acquire(t(2025, 2, 5), "kraken", acct, btc("0.2"), "purchased", "k2", cost_usd="20000", fee_usd="50")
    ds = lg.sell("s1", t(2025, 4, 1), acct, btc("0.1"), proceeds_usd="8500", fee_usd="25", method="hifo")
    assert ds[0].lot_id == "L000002" and ds[0].proceeds_usd == D("8475.00")
    assert ds[0].basis_usd == D("10025.00")
    lg.withdraw("w1", t(2025, 4, 2), acct, btc("0.25"), "cold", "utxo:wd:3", sats(5000),
                usd_per_btc="85000")
    assert lg.wallet_balance("kraken") == btc("0.05") - sats(5000)
    assert lg.wallet_balance("cold") == btc("0.25")
    lg.check_invariants()


# ------------------------------------------------------------------- the report
def test_holding_period_edges():
    from datetime import date
    assert not is_long_term(date(2024, 3, 1), date(2025, 3, 1))   # anniversary: short
    assert is_long_term(date(2024, 3, 1), date(2025, 3, 2))
    assert not is_long_term(date(2024, 2, 29), date(2025, 2, 28))
    assert is_long_term(date(2024, 2, 29), date(2025, 3, 1))


def test_report_boxes_and_totals():
    lg = three_lots()
    pay_half(lg, lots=[("L000001", btc("0.3")), ("L000003", btc("0.2") + sats(1000))])
    rows = build_rows(lg, 2025)
    by_lot = {r.lot_id: r for r in rows}
    assert by_lot["L000001"].part == "II" and by_lot["L000001"].box == "L"   # held > 1 yr, no 1099-DA
    assert by_lot["L000003"].part == "I" and by_lot["L000003"].box == "I"
    assert by_lot["L000001"].description == "0.30000000 BTC"
    tot = totals(rows)
    assert sum(v["proceeds"] for v in tot.values()) == D("50000.00")
    # L1: 0.3 BTC basis $9,000; L3: 0.20001 BTC basis $9,000.45
    assert by_lot["L000001"].basis == D("9000.00")
    assert by_lot["L000003"].basis == D("9000.45")
    csv_text = to_csv(rows)
    assert "TOTAL" in csv_text and "(h) gain or loss" in csv_text


def test_local_date_used_for_year_and_dates():
    lg = LotLedger()
    lg.add_wallet("w")
    lg.acquire(t(2024, 6, 1), "w", "utxo:z:0", btc("0.01"), "purchased", "z", cost_usd="700")
    # 2026-01-01 03:00 UTC is still Dec 31, 2025 in Minnesota.
    lg.spend_tx("nye", datetime(2026, 1, 1, 3, tzinfo=UTC), "w", ["utxo:z:0"],
                [Output(0, btc("0.01") - sats(500), "external")], sats(500), usd_per_btc="90000")
    assert len(build_rows(lg, 2025)) == 1 and not build_rows(lg, 2026)


# ------------------------------------------------------------ money and rounding
def test_basis_pieces_always_add_up_to_lot_cost():
    lg = LotLedger()
    lg.add_wallet("w")
    lg.acquire(t(2024, 1, 1), "w", "utxo:r:0", btc("0.03"), "purchased", "r", cost_usd="100.00")
    cid = "utxo:r:0"
    total_basis = D("0")
    for i in range(3):
        fee = sats(0)
        value = lg.s.containers[cid].value_msat
        outs = [Output(0, btc("0.01"), "external")]
        if value > btc("0.01"):
            outs.append(Output(1, value - btc("0.01"), "change"))
        ds = lg.spend_tx(f"r{i}", t(2025, 1, 1 + i), "w", [cid], outs, fee, usd_per_btc="1")
        total_basis += sum(d.basis_usd for d in ds)
        cid = utxo_id(f"r{i}", 1)
    assert total_basis == D("100.00")       # 33.33 + 33.33 + 33.34
    lg.check_invariants()


def test_split_cents_exact():
    parts = split_cents(D("100.00"), [1, 1, 1])
    assert sum(parts) == D("100.00") and sorted(parts) == [D("33.33"), D("33.33"), D("33.34")]


def test_msat_precision_and_income_lot():
    lg = LotLedger()
    lg.add_wallet("ln")
    lot = lg.acquire(t(2025, 1, 1), "ln", "acct:ln-node", 1_234_567, "earned", "routing",
                     usd_per_btc="100000")
    assert lot.cost_usd == value_usd(1_234_567, "100000") == D("1.23")
