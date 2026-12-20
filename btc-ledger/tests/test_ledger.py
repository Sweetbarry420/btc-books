import sqlite3
import unittest
from decimal import Decimal

from btcledger import (
    AccountType,
    AmountError,
    DisplayPrefs,
    Entry,
    Ledger,
    LedgerError,
    Line,
    ReferenceKind,
    Unit,
    add_ln_channel_account,
    btc,
    format_amount,
    msat,
    sat,
    seed_default_chart,
    to_decimal_btc,
    trial_balance_text,
)
from btcledger.models import Account

TXID = "a" * 64
TXID2 = "b" * 64
T0 = 1_765_000_000


class UnitTests(unittest.TestCase):
    def test_unit_relationships(self):
        self.assertEqual(sat(1), 1_000)                       # 1 sat = 1,000 msat
        self.assertEqual(btc(1), 100_000_000_000)             # 1 BTC = 1e11 msat
        self.assertEqual(btc("0.00000001"), sat(1))           # 1 sat = 1e-8 BTC
        self.assertEqual(btc("0.00000000001"), msat(1))       # 1 msat = 1e-11 BTC

    def test_spec_example_amount(self):
        # Spec: "You pay 0.00002847 BTC for a $100 invoice."
        self.assertEqual(btc("0.00002847"), sat(2847))

    def test_parsing_is_exact(self):
        self.assertEqual(sat("1,234.567"), 1_234_567)
        self.assertEqual(btc(Decimal("21000000")), 21_000_000 * 10**11)
        with self.assertRaises(AmountError):
            btc("0.000000000001")      # 12 decimals: finer than 1 msat
        with self.assertRaises(AmountError):
            sat("0.0001")
        with self.assertRaises(AmountError):
            btc(0.1)                   # floats refused
        with self.assertRaises(AmountError):
            sat("abc")

    def test_display(self):
        a = sat(324)
        self.assertEqual(format_amount(a), "324 sats")                       # spec default
        self.assertEqual(format_amount(a, DisplayPrefs(Unit.BTC)), "0.00000324 BTC")
        self.assertEqual(format_amount(a, DisplayPrefs(Unit.MSAT)), "324,000 msats")
        self.assertEqual(format_amount(a, DisplayPrefs(Unit.BTC, symbol="₿")), "₿0.00000324")
        self.assertEqual(format_amount(1_234_567), "1,234.567 sats")
        self.assertEqual(format_amount(msat(1), DisplayPrefs(Unit.BTC)), "0.00000000001 BTC")
        self.assertEqual(format_amount(-sat(5)), "-5 sats")
        self.assertEqual(format_amount(btc(1), DisplayPrefs(Unit.BTC, symbol="")), "1.00000000")
        self.assertEqual(to_decimal_btc(sat(2847)), Decimal("0.00002847000"))


class LedgerTestCase(unittest.TestCase):
    def setUp(self):
        self.l = Ledger()
        self.c = seed_default_chart(self.l)

    def acct(self, code):
        return self.c[code].account_id if code in self.c else self.l.account_by_code(code).account_id

    def fund(self, amount=btc(1)):
        return self.l.post(Entry(
            [Line.debit(self.acct("1110"), amount), Line.credit(self.acct("3100"), amount)],
            occurred_at=T0, reference_kind=ReferenceKind.TXID, reference=TXID, block_height=900_000,
            memo="Owner funds wallet",
        ))


class PostingTests(LedgerTestCase):
    def test_split_entry_payment_plus_fee(self):
        """The case the spec's one-debit/one-credit Entry could not hold."""
        self.fund()
        self.l.post(Entry(
            [
                Line.debit(self.acct("5900"), sat(2847), "Vendor invoice $100"),
                Line.debit(self.acct("5200"), sat(500), "Network fee"),
                Line.credit(self.acct("1110"), sat(3347)),
            ],
            occurred_at=T0 + 60, reference_kind=ReferenceKind.TXID, reference=TXID2, block_height=900_001,
        ))
        self.assertEqual(self.l.balance(self.acct("1110")), btc(1) - sat(3347))
        self.assertEqual(self.l.balance(self.acct("5200")), sat(500))
        self.assertEqual(self.l.balance(self.acct("5000")), sat(3347))  # rollup of expenses
        tb = self.l.trial_balance()
        self.assertTrue(tb.is_balanced)
        self.assertTrue(tb.equation_holds)

    def test_unbalanced_rejected_and_nothing_written(self):
        with self.assertRaisesRegex(LedgerError, "off by 1"):
            self.l.post(Entry(
                [Line.debit(self.acct("1110"), sat(100)), Line.credit(self.acct("3100"), sat(100) - 1)],
                occurred_at=T0,
            ))
        self.assertEqual(self.l.entries(), [])

    def test_rule_checks(self):
        a, e = self.acct("1110"), self.acct("3100")
        bad = [
            ([Line.debit(a, sat(1))], "at least two"),
            ([Line.debit(a, 0), Line.credit(e, 0)], "positive"),
            ([Line.debit(a, -5), Line.credit(e, -5)], "positive"),
            ([Line.debit(self.acct("1000"), sat(1)), Line.credit(e, sat(1))], "group account"),
            ([Line.debit(a, 1500), Line.credit(e, 1500)], "whole sats"),
            ([Line.debit(a, btc(21_000_001)), Line.credit(e, btc(21_000_001))], "21M"),
            ([Line.debit("nope", sat(1)), Line.credit(e, sat(1))], "unknown account"),
        ]
        for lines, msg in bad:
            with self.subTest(msg=msg), self.assertRaisesRegex(LedgerError, msg):
                self.l.post(Entry(lines, occurred_at=T0))

    def test_txid_rules(self):
        self.fund()
        with self.assertRaisesRegex(LedgerError, "already posted"):
            self.fund()
        with self.assertRaisesRegex(LedgerError, "64 hex"):
            self.l.post(Entry([Line.debit(self.acct("1110"), sat(1)), Line.credit(self.acct("3100"), sat(1))],
                              occurred_at=T0, reference_kind=ReferenceKind.TXID, reference="xyz", block_height=1))
        with self.assertRaisesRegex(LedgerError, "block height"):
            self.l.post(Entry([Line.debit(self.acct("1110"), sat(1)), Line.credit(self.acct("3100"), sat(1))],
                              occurred_at=T0, reference_kind=ReferenceKind.TXID, reference=TXID2))

    def test_closed_account_rejected(self):
        self.l.deactivate_account(self.acct("5500"))
        with self.assertRaisesRegex(LedgerError, "closed"):
            self.l.post(Entry([Line.debit(self.acct("5500"), sat(1)), Line.credit(self.acct("3100"), sat(1))],
                              occurred_at=T0))

    def test_entries_are_immutable_in_the_database(self):
        e = self.fund()
        with self.assertRaises(sqlite3.IntegrityError):
            self.l.db.execute("UPDATE lines SET amount_msat = 1")
        with self.assertRaises(sqlite3.IntegrityError):
            self.l.db.execute("DELETE FROM entries")
        self.assertEqual(self.l.get_entry(e.entry_id).lines[0].amount_msat, btc(1))

    def test_reversal(self):
        e = self.fund()
        r = self.l.reverse(e.entry_id, occurred_at=T0 + 10)
        self.assertEqual(self.l.balance(self.acct("1110")), 0)
        self.assertEqual(r.reverses_entry_id, e.entry_id)
        with self.assertRaisesRegex(LedgerError, "already been reversed"):
            self.l.reverse(e.entry_id, occurred_at=T0 + 20)
        with self.assertRaisesRegex(LedgerError, "reversal"):
            self.l.reverse(r.entry_id, occurred_at=T0 + 20)

    def test_as_of_balances(self):
        self.fund()
        self.l.post(Entry([Line.debit(self.acct("5400"), sat(10_000)), Line.credit(self.acct("1110"), sat(10_000))],
                          occurred_at=T0 + 86_400))
        self.assertEqual(self.l.balance(self.acct("1110"), as_of=T0), btc(1))
        self.assertEqual(self.l.balance(self.acct("1110")), btc(1) - sat(10_000))
        self.assertTrue(self.l.trial_balance(as_of=T0).is_balanced)

    def test_child_type_must_match_parent(self):
        with self.assertRaisesRegex(LedgerError, "must match"):
            self.l.add_account(Account("1999", "Oops", AccountType.EXPENSE, parent_id=self.acct("1000")))

    def test_duplicate_code_rejected(self):
        with self.assertRaises(LedgerError):
            self.l.add_account(Account("1110", "Dup", AccountType.ASSET))

    def test_persists_to_file(self):
        import os, tempfile
        path = os.path.join(tempfile.mkdtemp(), "books.sqlite")
        l1 = Ledger(path)
        c = seed_default_chart(l1)
        l1.post(Entry([Line.debit(c["1110"].account_id, sat(5)), Line.credit(c["3100"].account_id, sat(5))],
                      occurred_at=T0))
        l1.close()
        l2 = Ledger(path)
        self.assertEqual(l2.balance(l2.account_by_code("1110").account_id), sat(5))
        l2.close()


class LightningTests(LedgerTestCase):
    """The spec's channel accounting table, end to end, with msat amounts."""

    def test_channel_lifecycle(self):
        self.fund()
        alice = add_ln_channel_account(self.l, "alice", 101)
        bob = add_ln_channel_account(self.l, "bob", 102)
        a, b = alice.account_id, bob.account_id
        w = self.acct("1110")
        txids = iter(f"{i:064x}" for i in range(1, 10))

        def onchain(lines, memo):
            return self.l.post(Entry(lines, occurred_at=T0, reference_kind=ReferenceKind.TXID,
                                     reference=next(txids), block_height=900_010, memo=memo))

        def offchain(lines, ref, kind=ReferenceKind.INVOICE):
            return self.l.post(Entry(lines, occurred_at=T0, reference_kind=kind, reference=ref))

        # Channel open: wallet -> LN channel, fee to network fees
        onchain([Line.debit(a, sat(1_000_000)), Line.debit(self.acct("5200"), sat(300)),
                 Line.credit(w, sat(1_000_300))], "open alice")
        onchain([Line.debit(b, sat(500_000)), Line.debit(self.acct("5200"), sat(300)),
                 Line.credit(w, sat(500_300))], "open bob")
        # Payment received (msat precision)
        offchain([Line.debit(a, msat(1_500_250)), Line.credit(self.acct("4100"), msat(1_500_250))], "inv-1")
        # Payment sent
        offchain([Line.debit(self.acct("5100"), msat(200_001)), Line.debit(self.acct("5300"), msat(3)),
                  Line.credit(b, msat(200_004))], "inv-2")
        # Routing forward: in on alice 10,000.5 sats, out on bob 10,000 sats, fee 0.5 sat
        offchain([Line.debit(a, msat(10_000_500)), Line.credit(b, msat(10_000_000)),
                  Line.credit(self.acct("4200"), msat(500))], "101:7", ReferenceKind.HTLC)

        self.assertEqual(self.l.balance(self.acct("4200")), 500)
        expected_ln = sat(1_500_000) + msat(1_500_250) - msat(200_004) + msat(500)
        self.assertEqual(self.l.balance(self.acct("1200")), expected_ln)

        # Cooperative close of alice: channel balance -> wallet. On-chain is
        # whole sats, so the sub-sat remainder (dust msats) must go somewhere.
        alice_bal = self.l.balance(a)
        whole, dust = divmod(alice_bal, 1000)
        close_fee = sat(250)
        onchain([Line.debit(w, whole * 1000 - close_fee), Line.debit(self.acct("5200"), close_fee),
                 Line.debit(self.acct("5300"), dust), Line.credit(a, alice_bal)], "close alice")
        self.assertEqual(self.l.balance(a), 0)

        tb = self.l.trial_balance()
        self.assertTrue(tb.is_balanced)
        self.assertTrue(tb.equation_holds)
        text = trial_balance_text(self.l)
        self.assertIn("Balanced", text)
        self.assertIn("LN Channel: bob", text)


if __name__ == "__main__":
    unittest.main()
