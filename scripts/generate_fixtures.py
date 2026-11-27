#!/usr/bin/env python3
"""Regenerate the CC0 synthetic evaluation PDFs and their independent labels."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import tempfile

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, StreamObject


ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evaluation"


def transaction(date, description, amount, direction, category):
    return {
        "date": date, "description": description, "amount_minor": amount,
        "direction": direction, "category": category,
    }


CASES = [
    {
        "id": "coast-maple-columns", "pdf": "fixtures/coast-maple.pdf", "currency": "CAD",
        "institution": "Coast Maple Bank", "layout": "columns", "month": "October 2026",
        "opening_balance_minor": 100000, "closing_balance_minor": 329778,
        "transactions": [
            transaction("2026-10-02", "Harbour Coffee", 485, "debit", "food"),
            transaction("2026-10-03", "Maple Grocery Market", 8267, "debit", "groceries"),
            transaction("2026-10-05", "Employer Payroll", 250000, "credit", "income"),
            transaction("2026-10-08", "City Transit Pass", 10500, "debit", "transport"),
            transaction("2026-10-12", "Harbour Coffee", 485, "debit", "food"),
            transaction("2026-10-12", "Harbour Coffee", 485, "debit", "food"),
        ],
    },
    {
        "id": "north-pine-multipage", "pdf": "fixtures/north-pine.pdf", "currency": "CAD",
        "institution": "North Pine Credit Union", "layout": "wrapped", "month": "October 2026",
        "opening_balance_minor": 200000, "closing_balance_minor": 260802,
        "transactions": [
            transaction("2026-10-01", "Apartment Rent", 120000, "debit", "housing"),
            transaction("2026-10-06", "Northern Electric Utility", 6480, "debit", "utilities"),
            transaction("2026-10-09", "Pine Pharmacy", 2199, "debit", "health"),
            transaction("2026-10-15", "Employer Payroll", 200000, "credit", "income"),
            transaction("2026-10-18", "Cinema Ticket", 1800, "debit", "entertainment"),
            transaction("2026-10-22", "Trail Clothing Store", 8719, "debit", "shopping"),
        ],
    },
    {
        "id": "cedar-coast-dr-cr", "pdf": "fixtures/cedar-coast.pdf", "currency": "CAD",
        "institution": "Cedar Coast Bank", "layout": "drcr", "month": "November 2026",
        "opening_balance_minor": 50000, "closing_balance_minor": 103626,
        "transactions": [
            transaction("2026-11-02", "Monthly Account Fee", 1295, "debit", "fees"),
            transaction("2026-11-04", "Savings Transfer", 60000, "credit", "transfer"),
            transaction("2026-11-05", "Cedar Grocery Market", 4260, "debit", "groceries"),
            transaction("2026-11-07", "Book Shop", 2999, "debit", "shopping"),
            transaction("2026-11-10", "Grocery Refund", 4260, "credit", "groceries"),
            transaction("2026-11-12", "Lunch Cafe", 2080, "debit", "food"),
        ],
    },
]


def money(cents):
    return f"{cents // 100:,}.{cents % 100:02d}"


def header(pdf, case, page, total):
    pdf.setFillColor(colors.HexColor("#15352f"))
    pdf.rect(0, 704, 612, 88, fill=1, stroke=0)
    pdf.setFillColor(colors.white)
    pdf.setFont("Helvetica-Bold", 21)
    pdf.drawString(42, 753, case["institution"])
    pdf.setFont("Helvetica", 10)
    pdf.drawString(42, 731, f"Chequing account statement | {case['month']} | CAD")
    pdf.setFillColor(colors.HexColor("#283731"))
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawString(42, 681, "SYNTHETIC EVALUATION ONLY - NOT A REAL BANK STATEMENT")
    pdf.setFont("Helvetica", 10)
    pdf.drawString(42, 661, "Fictional customer: Alex Example | Account: DEMO-0000")
    pdf.drawString(42, 643, f"Statement year: 2026 | Page {page} of {total}")
    pdf.setFont("Helvetica", 9)
    pdf.setFillColor(colors.HexColor("#5d6861"))
    pdf.drawString(42, 44, "All institutions, accounts and transactions are fictional. CC0-1.0.")
    pdf.drawRightString(570, 44, f"{page} / {total}")
    pdf.setFillColor(colors.HexColor("#152b23"))


def draw_case(case, output):
    path = output / case["pdf"]
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = canvas.Canvas(str(path), pagesize=letter, invariant=1, pageCompression=1)
    pdf.setTitle(f"Synthetic statement: {case['id']}")
    pdf.setAuthor("On-device bank statement parser synthetic dataset")
    total = 2 if case["layout"] == "wrapped" else 1
    groups = [case["transactions"]] if total == 1 else [case["transactions"][:3], case["transactions"][3:]]
    for page_no, rows in enumerate(groups, 1):
        header(pdf, case, page_no, total)
        y = 611
        pdf.setFont("Helvetica-Bold", 10)
        if page_no == 1:
            pdf.drawString(42, y, f"Opening balance: CAD {money(case['opening_balance_minor'])}")
            y -= 35
        if case["layout"] == "columns":
            pdf.setFont("Courier-Bold", 10)
            pdf.drawString(42, y, f"{'Date':<12}{'Description':<27}{'Debit':>10}{'Credit':>10}")
            y -= 26
            pdf.setFont("Courier", 10)
            for row in rows:
                debit = money(row["amount_minor"]) if row["direction"] == "debit" else "-"
                credit = money(row["amount_minor"]) if row["direction"] == "credit" else "-"
                pdf.drawString(42, y, f"{row['date']:<12}{row['description']:<27}{debit:>10}{credit:>10}")
                y -= 35
        elif case["layout"] == "wrapped":
            pdf.setFont("Courier-Bold", 10)
            pdf.drawString(42, y, "Date     Description                    Withdrawal    Deposit")
            y -= 26
            pdf.setFont("Courier", 10)
            for row in rows:
                date = "Oct " + row["date"][-2:]
                debit = money(row["amount_minor"]) if row["direction"] == "debit" else "-"
                credit = money(row["amount_minor"]) if row["direction"] == "credit" else "-"
                desc = row["description"]
                if desc == "Northern Electric Utility":
                    pdf.drawString(42, y, f"{date:<9}{'Northern Electric':<31}{debit:>10}{credit:>11}")
                    y -= 14
                    pdf.drawString(42, y, "         Utility")
                else:
                    pdf.drawString(42, y, f"{date:<9}{desc:<31}{debit:>10}{credit:>11}")
                y -= 40
        else:
            pdf.setFont("Courier-Bold", 10)
            pdf.drawString(42, y, "Date          Description                   Amount   DR/CR")
            y -= 26
            pdf.setFont("Courier", 10)
            for row in rows:
                date = row["date"][-2:] + " Nov 2026"
                marker = "DR" if row["direction"] == "debit" else "CR"
                pdf.drawString(42, y, f"{date:<14}{row['description']:<27}{money(row['amount_minor']):>10}   {marker}")
                y -= 35
        if page_no == total:
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawString(42, y - 24, f"Closing balance: CAD {money(case['closing_balance_minor'])}")
        else:
            pdf.setFont("Helvetica-Oblique", 10)
            pdf.drawString(42, y - 24, "Transactions continue on the next page.")
        pdf.showPage()
    pdf.save()


def generate(output):
    output.mkdir(parents=True, exist_ok=True)
    for case in CASES:
        # The labels and displayed balances must agree before publishing fixtures.
        net = sum(row["amount_minor"] * (1 if row["direction"] == "credit" else -1) for row in case["transactions"])
        assert case["opening_balance_minor"] + net == case["closing_balance_minor"], case["id"]
        draw_case(case, output)
    manifest = {
        "schema_version": 1, "license": "CC0-1.0",
        "description": "18 fictional CAD transactions in three invented Canadian bank-style statements, four pages.",
        "cases": [{k: v for k, v in case.items() if k not in {"institution", "layout", "month"}} for case in CASES],
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _pdf_value(value):
    """Compare PDF resources by value, independent of object IDs/compression."""
    if isinstance(value, IndirectObject):
        return _pdf_value(value.get_object())
    if isinstance(value, StreamObject):
        return {
            "decoded_stream_sha256": hashlib.sha256(value.get_data()).hexdigest(),
            "dictionary": {str(key): _pdf_value(item) for key, item in value.items()
                           if str(key) not in {"/Length", "/Filter", "/DecodeParms"}},
        }
    if isinstance(value, DictionaryObject):
        return {str(key): _pdf_value(item) for key, item in value.items()}
    if isinstance(value, ArrayObject):
        return [_pdf_value(item) for item in value]
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def pdf_signature(path):
    """Fingerprint decoded drawing instructions, layout, fonts, text, metadata.

    ReportLab invariant mode fixes dates/IDs but zlib can emit different compressed
    bytes on different operating systems. Comparing decoded instructions and all
    resources preserves meaningful layout/content checks without requiring one
    system's DEFLATE implementation.
    """
    reader = PdfReader(path)
    return {
        "metadata": _pdf_value(reader.metadata or DictionaryObject()),
        "pages": [{
            "mediabox": [str(value) for value in page.mediabox],
            "cropbox": [str(value) for value in page.cropbox],
            "rotation": str(page.get("/Rotate", 0)),
            "decoded_content_sha256": hashlib.sha256(page.get_contents().get_data()).hexdigest(),
            "resources": _pdf_value(page["/Resources"]),
            "text": page.extract_text(),
        } for page in reader.pages],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument("--check", action="store_true", help="verify identical PDF drawing instructions, layout, text, metadata and labels without rewriting")
    checks.add_argument("--check-bytes", action="store_true", help="require byte-identical PDFs too (same ReportLab/zlib build)")
    args = parser.parse_args()
    if args.check or args.check_bytes:
        with tempfile.TemporaryDirectory(prefix="bank-statement-fixtures-") as temp:
            generated = Path(temp)
            generate(generated)
            mismatches = []
            manifest = Path("manifest.json")
            if not (OUT / manifest).is_file() or (OUT / manifest).read_bytes() != (generated / manifest).read_bytes():
                mismatches.append(str(manifest))
            for case in CASES:
                path = Path(case["pdf"])
                if not (OUT / path).is_file():
                    mismatches.append(str(path))
                elif args.check_bytes:
                    if (OUT / path).read_bytes() != (generated / path).read_bytes():
                        mismatches.append(str(path))
                elif pdf_signature(OUT / path) != pdf_signature(generated / path):
                    mismatches.append(str(path))
            if mismatches:
                parser.exit(1, "Fixture " + ("bytes" if args.check_bytes else "content/layout/metadata")
                            + " differ: " + ", ".join(mismatches) + "\n")
        print("Verified 3 synthetic PDFs and manifest: "
              + ("byte-identical." if args.check_bytes else "identical decoded drawing instructions, layout, resources, text and metadata."))
        return
    generate(OUT)
    print("Generated 3 synthetic statements (4 pages) and 18 transaction labels.")


if __name__ == "__main__":
    main()
