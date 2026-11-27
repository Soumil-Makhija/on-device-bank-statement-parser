import contextlib
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bank_statement_parser.cli import main, load_review
from bank_statement_parser.core import validate_candidate, write_json


def sample_review():
    row = validate_candidate({
        "date": "2026-10-02", "description": "Coffee", "amount": "4.85",
        "direction": "debit", "category": "food", "evidence": "2026-10-02 Coffee 4.85 DR",
    }, "2026-10-02 Coffee 4.85 DR", 1, "CAD", "a" * 64)
    credit = validate_candidate({
        "date": "2026-10-03", "description": "Payroll", "amount": "100.00",
        "direction": "credit", "category": "income", "evidence": "2026-10-03 Payroll 100.00 CR",
    }, "2026-10-03 Payroll 100.00 CR", 1, "CAD", "a" * 64)
    return {"schema_version": 1, "source_sha256": "a" * 64, "source_name": "fictional.pdf",
            "currency": "CAD", "model": "test-only", "transactions": [row, credit], "warnings": []}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "statement.review.json"
        self.output = Path(self.directory.name) / "expenses.csv"
        write_json(self.path, sample_review())

    def call(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main([str(arg) for arg in args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_inspect_approve_export_and_edit(self):
        code, out, _ = self.call("review", self.path)
        self.assertEqual(code, 0)
        self.assertIn("Coffee", out)
        self.assertEqual(self.call("export", self.path, "-o", self.output)[0], 1)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.call("review", self.path, "--approve-all")[0], 0)
        self.assertEqual(self.call("export", self.path, "-o", self.output)[0], 0)
        with self.output.open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["amount"], "4.85")
        row_id = rows[0]["id"]
        self.assertEqual(self.call("edit", self.path, row_id[:8], "--amount", "5.00")[0], 0)
        row = load_review(self.path)["transactions"][0]
        self.assertEqual(row["amount_minor"], 500)
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["id"], row_id)
        self.assertEqual(self.call("export", self.path, "-o", self.output, "--force")[0], 1)

    def test_incomplete_requires_explicit_acknowledgement(self):
        review = sample_review()
        review.update(incomplete=True, extraction_errors=["Page 1, proposed row 3 failed validation."])
        write_json(self.path, review, force=True)
        self.assertEqual(self.call("review", self.path, "--approve-all")[0], 1)
        self.assertEqual(self.call("review", self.path, "--approve-all", "--acknowledge-warnings")[0], 0)
        self.assertEqual(self.call("export", self.path, "-o", self.output)[0], 0)

    def test_reject_row_and_conflicting_selection_is_atomic(self):
        row_id = sample_review()["transactions"][0]["id"]
        before = self.path.read_bytes()
        self.assertEqual(self.call("review", self.path, "--approve", row_id, "--reject", row_id)[0], 1)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.call("review", self.path, "--reject", row_id)[0], 0)
        self.assertEqual(load_review(self.path)["transactions"][0]["status"], "rejected")

    def test_parse_does_not_overwrite_or_send_before_check(self):
        with patch("bank_statement_parser.cli.parse_statement") as parse:
            self.assertEqual(self.call("parse", "missing.pdf", "-o", self.path)[0], 1)
            parse.assert_not_called()

    def test_invalid_json_prints_no_source_contents(self):
        self.path.write_text('{"private merchant":', encoding="utf-8")
        code, out, err = self.call("review", self.path)
        self.assertEqual(code, 1)
        self.assertNotIn("private merchant", out + err)
        self.assertNotIn("Traceback", err)

    def test_invalid_remote_model_fails_before_pdf_read(self):
        code, _, err = self.call("parse", "missing.pdf", "-o", self.output, "--base-url", "https://example.com")
        self.assertEqual(code, 1)
        self.assertIn("loopback", err)

    def test_empty_edit_and_unknown_id_leave_file_unchanged(self):
        before = self.path.read_bytes()
        self.assertEqual(self.call("edit", self.path, "aaaa")[0], 1)
        self.assertEqual(self.call("review", self.path, "--approve", "ffff")[0], 1)
        self.assertEqual(self.path.read_bytes(), before)

    def test_evaluation_saves_report_and_fails_thresholds_without_review_schema(self):
        report = {"schema_version": 1, "totals": {"extraction_f1": 0.5},
                  "meets_reference_thresholds": False}
        report_path = Path(self.directory.name) / "results.json"
        with patch("bank_statement_parser.evaluation.evaluate_dataset", return_value=report):
            code, _, err = self.call("evaluate", "--output", report_path)
        self.assertEqual(code, 1)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(report_path.read_text()), report)

    def test_reject_and_acknowledge_together_persist_final_decision(self):
        review = sample_review()
        review.update(incomplete=True, warnings_acknowledged=False)
        write_json(self.path, review, force=True)
        row_id = review["transactions"][0]["id"]
        code, _, _ = self.call("review", self.path, "--reject", row_id, "--acknowledge-warnings")
        self.assertEqual(code, 0)
        self.assertTrue(load_review(self.path)["warnings_acknowledged"])

    def test_default_is_measured_four_billion_parameter_model(self):
        from bank_statement_parser.cli import make_parser
        self.assertEqual(make_parser().parse_args(["parse", "x.pdf", "-o", "x.json"]).model,
                         "qwen3:4b-instruct")


if __name__ == "__main__":
    unittest.main()
