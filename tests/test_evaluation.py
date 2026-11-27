import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bank_statement_parser.evaluation import evaluate_dataset, score_transactions


def row(description="Coffee", category="food"):
    return {"date": "2026-10-02", "description": description, "amount_minor": 485,
            "direction": "debit", "category": category}


class ScoreTests(unittest.TestCase):
    def test_duplicate_occurrences_are_not_deduplicated(self):
        score = score_transactions([row(), row()], [row()])
        self.assertEqual((score["tp"], score["fp"], score["fn"]), (1, 0, 1))
        self.assertEqual(score["extraction_recall"], 0.5)
        self.assertEqual(score["end_to_end_category_recall"], 0.5)

    def test_missing_extra_and_wrong_category_have_separate_denominators(self):
        expected = [row(), row("Grocer", "groceries"), row("Bus", "transport")]
        predicted = [row(), row("Grocer", "other"), row("Invented", "other")]
        score = score_transactions(expected, predicted)
        self.assertEqual((score["tp"], score["fp"], score["fn"]), (2, 1, 1))
        self.assertAlmostEqual(score["extraction_f1"], 2 / 3)
        self.assertEqual(score["category_accuracy"], 0.5)
        self.assertAlmostEqual(score["end_to_end_category_recall"], 1 / 3)

    def test_duplicate_category_matching_is_order_independent(self):
        score = score_transactions([row(category="food"), row(category="other")],
                                   [row(category="other"), row(category="food")])
        self.assertEqual(score["category_correct"], 2)

    def test_only_description_whitespace_and_case_are_normalized(self):
        score = score_transactions([row("Cafe    Coffee")], [row("cafe\ncoffee")])
        self.assertEqual(score["tp"], 1)
        wrong_amount = row("Cafe Coffee")
        wrong_amount["amount_minor"] = 486
        self.assertEqual(score_transactions([row("Cafe Coffee")], [wrong_amount])["tp"], 0)

    def test_no_predictions_fails_nonempty_dataset(self):
        score = score_transactions([row()], [])
        self.assertEqual(score["extraction_f1"], 0)
        self.assertEqual(score["category_accuracy"], 0)

    def test_extra_duplicate_is_false_positive(self):
        score = score_transactions([row()], [row(), row()])
        self.assertEqual((score["tp"], score["fp"], score["fn"]), (1, 1, 0))


class DatasetTests(unittest.TestCase):
    def test_pdf_signature_ignores_serialization_but_detects_layout_change(self):
        from pypdf import PdfReader, PdfWriter
        from scripts.generate_fixtures import pdf_signature

        source = Path(__file__).resolve().parents[1] / "evaluation" / "fixtures" / "coast-maple.pdf"
        with tempfile.TemporaryDirectory() as temp:
            rewritten = Path(temp) / "rewritten.pdf"
            writer = PdfWriter()
            writer.clone_document_from_reader(PdfReader(source))
            writer.write(rewritten)
            self.assertNotEqual(source.read_bytes(), rewritten.read_bytes())
            self.assertEqual(pdf_signature(source), pdf_signature(rewritten))
            writer.pages[0].mediabox.upper_right = (500, 792)
            writer.write(rewritten)
            self.assertNotEqual(pdf_signature(source), pdf_signature(rewritten))

    @patch("bank_statement_parser.pipeline.parse_statement")
    def test_micro_average_and_incomplete_guard(self, parse):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            (base / "example.pdf").write_bytes(b"synthetic test PDF placeholder")
            manifest = {"schema_version": 1, "license": "CC0-1.0", "cases": [
                {"id": "a", "pdf": "example.pdf", "transactions": [row(), row()]},
                {"id": "b", "pdf": "example.pdf", "transactions": [row()]},
            ]}
            manifest_path = base / "manifest.json"
            manifest_path.write_text(json.dumps(manifest))
            parse.side_effect = [
                {"transactions": [row(), row()], "incomplete": False},
                {"transactions": [row()], "incomplete": True, "extraction_errors": ["test"]},
            ]
            client = type("TestClient", (), {"model": "unit-test-stub", "base_url": "not-a-live-run"})()
            report = evaluate_dataset(manifest_path, client)
            self.assertEqual(report["totals"]["tp"], 3)
            self.assertEqual(report["totals"]["extraction_f1"], 1)
            self.assertFalse(report["meets_reference_thresholds"])
            self.assertEqual(report["model"], "unit-test-stub")
            self.assertEqual(len(report["dataset_sha256"]), 64)
            metadata = report["reproducibility"]
            self.assertEqual(len(metadata["system_prompt_sha256"]), 64)
            self.assertEqual(len(metadata["response_schema_sha256"]), 64)
            self.assertEqual(metadata["client_class"], "TestClient")
            self.assertIn("python_version", metadata)
            self.assertIn("pypdf_version", metadata)
            self.assertNotIn("node", metadata["platform"])
            self.assertNotIn(str(Path.home()), json.dumps(metadata))

    def test_checked_in_dataset_contains_real_pdf_signatures_and_balanced_labels(self):
        manifest_path = Path(__file__).resolve().parents[1] / "evaluation" / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        self.assertEqual(len(manifest["cases"]), 3)
        self.assertEqual(sum(len(case["transactions"]) for case in manifest["cases"]), 18)
        for case in manifest["cases"]:
            self.assertTrue((manifest_path.parent / case["pdf"]).read_bytes().startswith(b"%PDF-"))
            net = sum(row["amount_minor"] * (1 if row["direction"] == "credit" else -1)
                      for row in case["transactions"])
            self.assertEqual(case["opening_balance_minor"] + net, case["closing_balance_minor"])


if __name__ == "__main__":
    unittest.main()
