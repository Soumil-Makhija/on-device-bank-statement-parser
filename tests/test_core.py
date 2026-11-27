"""Domain and interchange regression tests use synthetic records only."""

import csv
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

from bank_statement_parser.core import (
    export_csv,
    parse_money,
    reconcile_balances,
    update_transaction,
    validate_candidate,
    validate_review,
    write_json,
    write_report_json,
)


HASH = "a" * 64
EVIDENCE = "2026-10-02 Fictional Coffee 4.85 DR"


def candidate(**changes):
    row = {
        "date": "2026-10-02", "description": "Fictional Coffee", "amount": "4.85",
        "direction": "debit", "category": "food", "evidence": EVIDENCE,
    }
    row.update(changes)
    return row


def transaction(**changes):
    row = validate_candidate(candidate(), EVIDENCE, 1, "CAD", HASH)
    row.update(changes)
    return row


def review(*rows, **changes):
    result = {
        "schema_version": 1, "source_sha256": HASH, "source_name": "synthetic.pdf",
        "currency": "CAD", "model": "synthetic-test", "transactions": list(rows), "warnings": [],
    }
    result.update(changes)
    return result


class MoneyTests(unittest.TestCase):
    def test_exact_signed_money(self):
        for value, expected in [("0.01", 1), ("1.1", 110), ("-42.90", -4290), ("+1,234.56", 123456), ("999999999.99", 99999999999), ("0", 0)]:
            with self.subTest(value=value):
                self.assertEqual(parse_money(value), expected)

    def test_reject_ambiguous_or_inexact_money(self):
        for value in ["1.001", "NaN", "1e3", "1,23", "$1.00", "1 234.56", "1000000000", "", 1.20, True]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_money(value)


class GroundingTests(unittest.TestCase):
    def test_candidate_pending_with_stable_id(self):
        first = transaction()
        self.assertEqual(first["amount_minor"], 485)
        self.assertEqual(first["status"], "pending")
        self.assertEqual(first["id"], transaction()["id"])
        repeated = validate_candidate(candidate(), EVIDENCE, 1, "CAD", HASH, occurrence=1)
        self.assertNotEqual(first["id"], repeated["id"])

    def test_wrapped_whitespace_grounded(self):
        row = validate_candidate(candidate(evidence="2026-10-02\nFictional Coffee\t4.85 DR"), EVIDENCE, 1, "CAD", HASH)
        self.assertEqual(row["evidence"], EVIDENCE)

    def test_supported_statement_dates(self):
        for evidence in ["Oct 02 Fictional Coffee 4.85", "02 October 2026 Fictional Coffee 4.85", "10/02 Fictional Coffee 4.85", "02/10/2026 Fictional Coffee 4.85", "2026/10/02 Fictional Coffee 4.85"]:
            with self.subTest(evidence=evidence):
                row = validate_candidate(candidate(evidence=evidence), "Year 2026 " + evidence, 1, "CAD", HASH)
                self.assertEqual(row["date"], "2026-10-02")

    def test_grouped_amount(self):
        evidence = "2026-10-02 Fictional Coffee 1,234.56"
        row = validate_candidate(candidate(amount="1234.56", evidence=evidence), evidence, 1, "CAD", HASH)
        self.assertEqual(row["amount_minor"], 123456)

    def test_wrapped_merchant_description_around_column_amount(self):
        evidence = "Oct 06 Northern Electric 64.80 - Utility"
        row = validate_candidate(candidate(date="2026-10-06", description="Northern Electric Utility", amount="64.80", category="utilities", evidence=evidence),
                                 "Statement October 2026 " + evidence, 1, "CAD", HASH)
        self.assertEqual(row["description"], "Northern Electric Utility")
        self.assertEqual(row["evidence"], evidence)

    def test_description_can_skip_only_explicit_transaction_column_tokens(self):
        evidence = "2026-10-02 Northern Electric CAD $1,234.56 DR - Utility"
        row = validate_candidate(candidate(description="Northern Electric Utility", amount="1234.56", evidence=evidence), evidence, 1, "CAD", HASH)
        self.assertEqual(row["description"], "Northern Electric Utility")

    def test_description_cannot_invent_words_or_cross_other_description_rows(self):
        cases = [
            ("2026-10-02 Northern Electric 64.80 - Utility", "Northern Electric Invented Utility"),
            ("2026-10-02 Northern Other Merchant Electric 64.80 - Utility", "Northern Electric Utility"),
            ("2026-10-02 Northern Electric 64.80 - 2026-10-03 Utility 12.50", "Northern Electric Utility"),
            ("2026-10-02 Northern Electric 64.80 - Oct 03 Utility 12.50", "Northern Electric Utility"),
            ("2026-10-02 Utility 64.80 - Northern Electric", "Northern Electric Utility"),
        ]
        for evidence, description in cases:
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                validate_candidate(candidate(description=description, amount="64.80", evidence=evidence), evidence, 1, "CAD", HASH)

    def test_hallucinated_evidence_amount_date_and_description_rejected(self):
        for changes in [
            {"evidence": "No such row"}, {"amount": "48.50"}, {"date": "2026-10-03"},
            {"date": "2025-10-02"}, {"description": "Invented Merchant"}, {"amount": "-4.85"},
            {"amount": 4.85}, {"category": "unsupported"}, {"direction": "unknown"},
        ]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_candidate(candidate(**changes), EVIDENCE, 1, "CAD", HASH)

    def test_amount_must_match_whole_token(self):
        evidence = "2026-10-02 Fictional Coffee 14.85"
        with self.assertRaises(ValueError):
            validate_candidate(candidate(evidence=evidence), evidence, 1, "CAD", HASH)

    def test_explicit_conflicting_year_rejected_even_when_heading_matches(self):
        for evidence in ["Oct 02 2025 Fictional Coffee 4.85", "02 October 2025 Fictional Coffee 4.85"]:
            with self.subTest(evidence=evidence), self.assertRaises(ValueError):
                validate_candidate(candidate(evidence=evidence), "Statement year 2026 " + evidence, 1, "CAD", HASH)

    def test_continuation_year_context_does_not_relax_page_evidence(self):
        evidence = "Oct 02 Fictional Coffee 4.85"
        row = validate_candidate(candidate(evidence=evidence), evidence, 2, "CAD", HASH, date_context="Statement period October 2026")
        self.assertEqual(row["date"], "2026-10-02")
        with self.assertRaises(ValueError):
            validate_candidate(candidate(evidence=evidence), "Different page", 2, "CAD", HASH, date_context="2026 " + evidence)


class ReviewTests(unittest.TestCase):
    def test_validation_copies_rows(self):
        original = review(transaction())
        checked = validate_review(original)
        checked["transactions"][0]["warnings"].append("Changed")
        self.assertEqual(original["transactions"][0]["warnings"], [])

    def test_reject_bool_cents_invalid_dates_and_mixed_currency(self):
        for changes in [{"amount_minor": True}, {"amount_minor": 0}, {"date": "2026-02-30"}, {"currency": "USD"}, {"page": True}, {"description": "bad\x00text"}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_review(review(transaction(**changes)))

    def test_schema_and_optional_fields(self):
        for changes in [{"schema_version": True}, {"schema_version": 2}, {"source_sha256": "bad"}, {"incomplete": 1}, {"warnings_acknowledged": "yes"}, {"extraction_errors": [False]}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                validate_review(review(transaction(), **changes))
        checked = validate_review(review(transaction(), extraction_errors=["Page 1 rejected row"], incomplete=True, warnings_acknowledged=False))
        self.assertTrue(checked["incomplete"])

    def test_duplicate_identifiers_rejected(self):
        row = transaction()
        with self.assertRaises(ValueError):
            validate_review(review(row, row))

    def test_edit_retains_identity_and_invalidates_approval(self):
        row = transaction(status="approved")
        original = review(row, warnings_acknowledged=True)
        edited = update_transaction(original, row["id"][:8], amount="5.00", category="other")
        self.assertEqual(edited["transactions"][0]["id"], row["id"])
        self.assertEqual(edited["transactions"][0]["amount_minor"], 500)
        self.assertEqual(edited["transactions"][0]["status"], "pending")
        self.assertFalse(edited["warnings_acknowledged"])
        self.assertEqual(original["transactions"][0]["amount_minor"], 485)
        approved = update_transaction(edited, row["id"], status="approved")
        self.assertEqual(approved["transactions"][0]["status"], "approved")

    def test_edit_and_approve_in_one_call(self):
        row = transaction()
        edited = update_transaction(review(row), row["id"], amount="5.00", status="approved")
        self.assertEqual(edited["transactions"][0]["status"], "approved")
        with self.assertRaises(ValueError):
            update_transaction(review(row), "ffff")
        with self.assertRaises(ValueError):
            update_transaction(review(row), row["id"], amount="0")

    def test_rejecting_or_restoring_row_clears_previous_acknowledgement(self):
        row = transaction(status="approved")
        original = review(row, warnings_acknowledged=True)
        rejected = update_transaction(original, row["id"], status="rejected")
        self.assertFalse(rejected["warnings_acknowledged"])
        rejected["warnings_acknowledged"] = True
        restored = update_transaction(rejected, row["id"], status="approved")
        self.assertFalse(restored["warnings_acknowledged"])

    def test_balances_exact_and_rejected_rows_ignored(self):
        debit = transaction()
        credit = transaction(id="b" * 32, amount_minor=1000, direction="credit")
        ignored = transaction(id="c" * 32, status="rejected")
        self.assertEqual(reconcile_balances(review(debit, credit, ignored, opening_balance_minor=10000, closing_balance_minor=10515)), [])
        self.assertTrue(reconcile_balances(review(debit, opening_balance_minor=10000, closing_balance_minor=10000)))
        self.assertTrue(reconcile_balances(review(debit)))


class PersistenceTests(unittest.TestCase):
    def test_generic_report_atomic_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "report.json"
            report = {"totals": {"extraction_f1": 0.9}, "model": "synthetic-test"}
            write_report_json(target, report)
            self.assertEqual(json.loads(target.read_text()), report)
            with self.assertRaises(ValueError):
                write_report_json(target, {})
            with self.assertRaises(ValueError):
                write_report_json(target, {"score": float("nan")}, force=True)
            self.assertEqual(json.loads(target.read_text()), report)

    def test_atomic_nonoverwrite_and_force(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "review.json"
            first = review(transaction())
            write_json(target, first)
            original = target.read_bytes()
            with self.assertRaises(ValueError):
                write_json(target, review())
            self.assertEqual(target.read_bytes(), original)
            write_json(target, review(), force=True)
            self.assertEqual(json.loads(target.read_text())["transactions"], [])
            self.assertEqual(list(Path(directory).glob("*.tmp")), [])
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)

    def test_invalid_data_creates_no_output(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "review.json"
            with self.assertRaises(ValueError):
                write_json(target, review(transaction(amount_minor=False)))
            self.assertFalse(target.exists())

    def test_export_requires_review_and_acknowledgement(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "expenses.csv"
            with self.assertRaises(ValueError):
                export_csv(review(transaction()), target)
            with self.assertRaises(ValueError):
                export_csv(review(transaction(status="approved"), incomplete=True), target)
            self.assertFalse(target.exists())
            export_csv(review(transaction(status="approved"), incomplete=True, warnings_acknowledged=True), target)
            self.assertTrue(target.exists())

    def test_export_blocks_current_balance_mismatch_after_rejection_or_edit(self):
        row = transaction(status="approved")
        balanced = review(row, opening_balance_minor=10000, closing_balance_minor=9515)
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "expenses.csv"
            self.assertEqual(export_csv(balanced, target), 1)
            # A model omission is detectable even though every returned row was approved.
            missing = review(row, opening_balance_minor=10000, closing_balance_minor=9015)
            with self.assertRaises(ValueError):
                export_csv(missing, target, force=True)
            # Rejecting a real row changes movement and must not reuse a prior acknowledgement.
            balanced["warnings_acknowledged"] = True
            rejected = update_transaction(balanced, row["id"], status="rejected")
            with self.assertRaises(ValueError):
                export_csv(rejected, target, force=True)
            rejected["warnings_acknowledged"] = True
            self.assertEqual(export_csv(rejected, target, force=True), 0)
            # An edited, explicitly approved amount still requires checking the mismatch.
            edited = update_transaction(balanced, row["id"], amount="5.00", status="approved")
            with self.assertRaises(ValueError):
                export_csv(edited, target, force=True)
            # Missing balances are an informational warning, rather than an export gate.
            self.assertEqual(export_csv(review(row), target, force=True), 1)

    def test_export_approved_debits_only_with_stable_identity(self):
        debit = transaction(status="approved")
        credit = transaction(id="b" * 32, direction="credit", status="approved")
        rejected = transaction(id="c" * 32, status="rejected")
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "expenses.csv"
            self.assertEqual(export_csv(review(debit, credit, rejected), target), 1)
            rows = list(csv.DictReader(io.StringIO(target.read_text())))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["amount"], "4.85")
            self.assertEqual(rows[0]["id"], debit["id"])
            self.assertEqual(rows[0]["created_at"], "2026-10-02T00:00:00+00:00")
            with self.assertRaises(ValueError):
                export_csv(review(debit), target)

    def test_csv_formula_and_apostrophe_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            for description in ["=SUM(A1:A2)", "+formula", "-formula", "@formula", "'literal"]:
                target = Path(directory) / "expenses.csv"
                export_csv(review(transaction(status="approved", description=description)), target, force=True)
                rows = list(csv.DictReader(io.StringIO(target.read_text())))
                self.assertEqual(rows[0]["description"], "'" + description)


if __name__ == "__main__":
    unittest.main()
