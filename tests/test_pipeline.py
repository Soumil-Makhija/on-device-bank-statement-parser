import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from bank_statement_parser.model import (
    MAX_RESPONSE_BYTES, ModelError, OllamaClient, _NoRedirects, validate_base_url,
)
from bank_statement_parser.pdf import PDFError, extract_pdf_bytes, read_pdf
from bank_statement_parser.pipeline import parse_statement


def make_pdf(lines, password=None):
    writer = PdfWriter()
    for text in lines:
        page = writer.add_blank_page(width=612, height=792)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({
                NameObject("/F1"): DictionaryObject({
                    NameObject("/Type"): NameObject("/Font"),
                    NameObject("/Subtype"): NameObject("/Type1"),
                    NameObject("/BaseFont"): NameObject("/Helvetica"),
                }),
            }),
        })
        stream = DecodedStreamObject()
        commands = ["BT /F1 10 Tf 50 740 Td"]
        for line in text.splitlines():
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            commands.extend(["(" + escaped + ") Tj", "0 -14 Td"])
        commands.append("ET")
        stream.set_data("\n".join(commands).encode("ascii"))
        page[NameObject("/Contents")] = stream
    if password:
        writer.encrypt(password)
    destination = io.BytesIO()
    writer.write(destination)
    return destination.getvalue()


class FakeOpener:
    def __init__(self, payload, show_payload=None):
        self.payload = payload
        self.show_payload = show_payload if show_payload is not None else b'{"details":{"format":"gguf"}}'
        self.request = None
        self.timeout = None
        self.requests = []

    def open(self, request, timeout):
        self.request = request
        self.timeout = timeout
        self.requests.append(request)
        return io.BytesIO(self.show_payload if request.full_url.endswith("/api/show") else self.payload)


class ModelTests(unittest.TestCase):
    def test_local_endpoint_validation_and_pinning(self):
        self.assertEqual(validate_base_url("http://localhost:11434/"), "http://127.0.0.1:11434")
        self.assertEqual(validate_base_url("http://[::1]:8000"), "http://[::1]:8000")
        for address in [
            "https://api.example.com", "http://192.168.1.1", "http://127.0.0.1.example.com",
            "http://example.com", "http://localhost/api", "http://user:password@localhost",
            "http://localhost?next=https://example.com", "http://localhost#fragment",
            "file:///tmp/model", "http://localhost:0", "http://localhost:99999",
        ]:
            with self.subTest(address=address), self.assertRaises(ModelError):
                OllamaClient(address)

    def test_redirects_cannot_upload_statement_to_other_host(self):
        with self.assertRaises(ModelError):
            _NoRedirects().redirect_request(Request("http://127.0.0.1"), None, 307, "", {}, "https://example.com")

    def test_bounded_configuration(self):
        for timeout in [0, -1, 181, True, "120"]:
            with self.assertRaises(ModelError):
                OllamaClient(timeout=timeout)
        for model in ["", "\nmodel", "a" * 201]:
            with self.assertRaises(ModelError):
                OllamaClient(model=model)

    def test_cloud_model_names_are_rejected_before_any_connection(self):
        for model in ["qwen3:cloud", "remote-model-cloud", "remote:CLOUD "]:
            with self.assertRaisesRegex(ModelError, "Cloud"):
                OllamaClient(model=model)

    def test_remote_or_unverifiable_metadata_prevents_statement_request(self):
        for metadata in [
            {}, {"details": {}}, {"details": {"format": "safetensors"}},
            {"details": {"format": "gguf"}, "remote_host": "https://example.com"},
            {"details": {"format": "gguf"}, "remote_model": "cloud-model"},
            {"details": {"format": "gguf", "remote_host": "https://example.com"}},
        ]:
            client = OllamaClient()
            client._opener = FakeOpener(b"{}", show_payload=json.dumps(metadata).encode())
            with self.subTest(metadata=metadata), self.assertRaises(ModelError):
                client.extract("PRIVATE ACCOUNT DATA", "CAD", 1)
            self.assertEqual(len(client._opener.requests), 1)
            self.assertTrue(client._opener.request.full_url.endswith("/api/show"))
            self.assertNotIn(b"PRIVATE ACCOUNT DATA", client._opener.request.data)

    def test_local_model_preflight_runs_once_per_model_and_never_contains_statement(self):
        result = {"transactions": []}
        client = OllamaClient(model="qwen2.5:1.5b")
        client._opener = FakeOpener(json.dumps({"done": True, "message": {"content": json.dumps(result)}}).encode())
        client.extract("PRIVATE ACCOUNT DATA", "CAD", 1)
        client.extract("SECOND PAGE", "CAD", 2)
        self.assertEqual([request.full_url.rsplit("/", 1)[-1] for request in client._opener.requests], ["show", "chat", "chat"])
        self.assertEqual(json.loads(client._opener.requests[0].data), {"model": "qwen2.5:1.5b"})
        client.model = "another-local-model"
        client.extract("THIRD PAGE", "CAD", 3)
        self.assertTrue(client._opener.requests[-2].full_url.endswith("/api/show"))

    def test_schema_request_and_valid_response(self):
        result = {"transactions": [], "opening_balance": None, "closing_balance": None}
        client = OllamaClient(model="test-model")
        client.statement_context = "Statement November 2026"
        client._opener = FakeOpener(json.dumps({"done": True, "done_reason": "stop", "message": {"content": json.dumps(result)}}).encode())
        self.assertEqual(client.extract("local confidential sample", "CAD", 2), result)
        request = client._opener.request
        payload = json.loads(request.data)
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(payload["model"], "test-model")
        self.assertEqual(payload["options"]["temperature"], 0)
        self.assertIs(payload["stream"], False)
        self.assertIn("properties", payload["format"])
        self.assertIn("local confidential sample", payload["messages"][1]["content"])

    def test_invalid_responses_fail_without_echoing_content(self):
        secret = "PRIVATE ACCOUNT CONTENT"
        invalid = [
            secret.encode(),
            json.dumps({"done": False, "message": {"content": secret}}).encode(),
            json.dumps({"done": True, "done_reason": "length", "message": {"content": "{}"}}).encode(),
            json.dumps({"done": True, "message": {"content": '{"transactions":false}'}}).encode(),
            b"x" * (MAX_RESPONSE_BYTES + 1),
        ]
        for response in invalid:
            client = OllamaClient()
            client._opener = FakeOpener(response)
            with self.subTest(size=len(response)), self.assertRaises(ModelError) as error:
                client.extract(secret, "CAD", 1)
            self.assertNotIn(secret, str(error.exception))

    def test_connection_and_http_errors_are_sanitized(self):
        for error in [URLError("PRIVATE ACCOUNT"), HTTPError("http://local", 500, "PRIVATE ACCOUNT", {}, None)]:
            client = OllamaClient()
            with patch.object(client._opener, "open", side_effect=error):
                with self.assertRaises(ModelError) as raised:
                    client.extract("PRIVATE ACCOUNT", "CAD", 1)
            self.assertNotIn("PRIVATE ACCOUNT", str(raised.exception))


class PDFTests(unittest.TestCase):
    def test_extract_multiple_pages_locally(self):
        pages = extract_pdf_bytes(make_pdf(["Statement November 2026", "2026-11-02 Coffee 10.00"]))
        self.assertEqual(len(pages), 2)
        self.assertIn("Coffee", pages[1])

    def test_password_protected_pdf(self):
        data = make_pdf(["Statement November 2026"], password="local-password")
        with self.assertRaisesRegex(PDFError, "encrypted"):
            extract_pdf_bytes(data)
        with self.assertRaisesRegex(PDFError, "password"):
            extract_pdf_bytes(data, password="wrong")
        self.assertIn("Statement", extract_pdf_bytes(data, password="local-password")[0])

    def test_reject_blank_and_invalid_pdf(self):
        with self.assertRaisesRegex(PDFError, "OCR"):
            extract_pdf_bytes(make_pdf([""]))
        with self.assertRaises(PDFError):
            extract_pdf_bytes(b"%PDF-not valid")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "invalid.pdf"
            path.write_text("Private account details")
            with self.assertRaises(PDFError) as error:
                read_pdf(path)
            self.assertNotIn("Private", str(error.exception))

    def test_decompressed_and_text_limits(self):
        data = make_pdf(["Statement November 2026"])
        with patch("bank_statement_parser.pdf.MAX_CONTENT_BYTES", 5):
            with self.assertRaisesRegex(PDFError, "content limit"):
                extract_pdf_bytes(data)
        with patch("bank_statement_parser.pdf.MAX_PAGE_TEXT", 5):
            with self.assertRaisesRegex(PDFError, "text limit"):
                extract_pdf_bytes(data)
        with patch("bank_statement_parser.pdf.MAX_TOTAL_TEXT", 5):
            with self.assertRaisesRegex(PDFError, "total text"):
                extract_pdf_bytes(data)


class FakeClient:
    model = "unit-test-model"
    statement_context = ""

    def __init__(self, results):
        self.results = results
        self.calls = []

    def extract(self, page_text, currency, page_number):
        self.calls.append((page_text, currency, page_number))
        return self.results[page_number - 1]


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "synthetic.pdf"
        self.row = "2026-11-02 Coffee 10.00"
        self.candidate = {"date": "2026-11-02", "description": "Coffee", "amount": "10.00", "direction": "debit", "category": "food", "evidence": self.row}

    def test_valid_rows_are_pending_with_stable_identity_and_balances(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\nOpening balance 100.00\n" + self.row + "\nClosing balance 90.00"]))
        response = {
            "transactions": [self.candidate],
            "opening_balance": {"amount": "100.00", "evidence": "Opening balance 100.00"},
            "closing_balance": {"amount": "90.00", "evidence": "Closing balance 90.00"},
        }
        client = FakeClient([response])
        review = parse_statement(self.path, client)
        again = parse_statement(self.path, FakeClient([response]))
        self.assertEqual(review["transactions"][0]["status"], "pending")
        self.assertEqual(review["transactions"][0]["id"], again["transactions"][0]["id"])
        self.assertEqual(review["opening_balance_minor"], 10000)
        self.assertEqual(review["closing_balance_minor"], 9000)
        self.assertFalse(review["incomplete"])
        self.assertEqual(len(client.calls), 1)

    def test_hallucinated_row_is_removed_and_review_marked_incomplete(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row]))
        invented = dict(self.candidate, amount="500.00", evidence="2026-11-02 Coffee 500.00")
        result = parse_statement(self.path, FakeClient([{"transactions": [self.candidate, invented]}]))
        self.assertEqual(len(result["transactions"]), 1)
        self.assertTrue(result["incomplete"])
        self.assertEqual(len(result["extraction_errors"]), 1)
        self.assertNotIn("Coffee", result["extraction_errors"][0])

    def test_duplicate_purchases_keep_distinct_ids(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row + "\n" + self.row]))
        result = parse_statement(self.path, FakeClient([{"transactions": [self.candidate, self.candidate]}]))
        self.assertEqual(len(result["transactions"]), 2)
        self.assertNotEqual(result["transactions"][0]["id"], result["transactions"][1]["id"])

    def test_model_cannot_repeat_one_source_row_as_two_purchases(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row]))
        result = parse_statement(self.path, FakeClient([{"transactions": [self.candidate, self.candidate]}]))
        self.assertEqual(len(result["transactions"]), 1)
        self.assertTrue(result["incomplete"])

    def test_balance_mismatch_requires_review(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\nOpening balance 100.00\n" + self.row + "\nClosing balance 80.00"]))
        response = {
            "transactions": [self.candidate],
            "opening_balance": {"amount": "100.00", "evidence": "Opening balance 100.00"},
            "closing_balance": {"amount": "80.00", "evidence": "Closing balance 80.00"},
        }
        result = parse_statement(self.path, FakeClient([response]))
        self.assertTrue(result["incomplete"])
        self.assertTrue(any("balance" in warning.lower() for warning in result["warnings"]))

    def test_multiple_pages_and_header_context(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row, "2026-11-03 Bus 5.00"]))
        second = dict(self.candidate, date="2026-11-03", description="Bus", amount="5.00", category="transport", evidence="2026-11-03 Bus 5.00")
        client = FakeClient([{"transactions": [self.candidate]}, {"transactions": [second]}])
        result = parse_statement(self.path, client)
        self.assertEqual([row["page"] for row in result["transactions"]], [1, 2])
        self.assertIn("Statement November 2026", client.statement_context)
        self.assertNotIn("Coffee", client.statement_context)

    def test_continuation_page_year_comes_from_statement_header(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row, "Nov 03 Bus 5.00"]))
        second = dict(self.candidate, date="2026-11-03", description="Bus", amount="5.00", category="transport", evidence="Nov 03 Bus 5.00")
        client = FakeClient([{"transactions": [self.candidate]}, {"transactions": [second]}])
        result = parse_statement(self.path, client)
        self.assertEqual(len(result["transactions"]), 2)
        self.assertEqual(result["transactions"][1]["date"], "2026-11-03")

    def test_header_context_cannot_anchor_a_transaction_from_another_page(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row, "Nov 03 Bus 5.00"]))
        client = FakeClient([{"transactions": [self.candidate]}, {"transactions": [self.candidate]}])
        result = parse_statement(self.path, client)
        self.assertEqual(len(result["transactions"]), 1)
        self.assertTrue(result["incomplete"])

    def test_empty_model_result_is_incomplete(self):
        self.path.write_bytes(make_pdf(["Statement November 2026\n" + self.row]))
        result = parse_statement(self.path, FakeClient([{"transactions": []}]))
        self.assertTrue(result["incomplete"])

    def test_invalid_currency_fails_before_reading_or_inference(self):
        client = FakeClient([])
        with self.assertRaisesRegex(ValueError, "currency"):
            parse_statement(self.path, client, currency="INVALID")
        self.assertEqual(client.calls, [])


if __name__ == "__main__":
    unittest.main()
