#!/usr/bin/env python3
"""Verify companion CSV imports using only synthetic data and a temporary ledger."""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bank_statement_parser.core import export_csv, validate_candidate, validate_review  # noqa: E402
from bank_statement_parser.pdf import read_pdf  # noqa: E402


def synthetic_review():
    """Use manual fixture labels; this is an interchange check, not AI evidence."""
    manifest = json.loads((ROOT / "evaluation" / "manifest.json").read_text(encoding="utf-8"))
    case = manifest["cases"][0]
    pdf = ROOT / "evaluation" / case["pdf"]
    text = read_pdf(pdf)[0]
    fingerprint = hashlib.sha256(pdf.read_bytes()).hexdigest()
    transactions = []
    for occurrence, expected in enumerate(case["transactions"]):
        evidence = next(line for line in text.splitlines()
                        if expected["date"] in line and expected["description"] in line)
        cents = expected["amount_minor"]
        candidate = {
            "date": expected["date"], "description": expected["description"],
            "amount": f"{cents // 100}.{cents % 100:02d}",
            "direction": expected["direction"], "category": expected["category"],
            "evidence": evidence,
        }
        transaction = validate_candidate(candidate, text, 1, "CAD", fingerprint, occurrence=occurrence)
        transaction["status"] = "approved"
        transactions.append(transaction)
    return validate_review({
        "schema_version": 1, "source_sha256": fingerprint, "source_name": pdf.name,
        "currency": "CAD", "model": "manual-synthetic-labels-no-inference",
        "transactions": transactions, "warnings": [],
        "opening_balance_minor": case["opening_balance_minor"],
        "closing_balance_minor": case["closing_balance_minor"],
    })


def verify(ledger_cli):
    ledger_cli = Path(ledger_cli).resolve()
    if ledger_cli.is_dir():
        ledger_cli = ledger_cli / "expense.py"
    if not ledger_cli.is_file():
        raise ValueError("Pocket Ledger expense.py was not found; pass --pocket-ledger PATH.")
    review = synthetic_review()
    expected = [row for row in review["transactions"] if row["direction"] == "debit"]
    with tempfile.TemporaryDirectory(prefix="bank-statement-integration-") as temp:
        directory = Path(temp)
        csv_path = directory / "synthetic-expenses.csv"
        data_dir = directory / "temporary-ledger"
        count = export_csv(review, csv_path)
        if count != len(expected):
            raise ValueError("CSV did not contain exactly the expected debits.")

        def command(*args):
            result = subprocess.run(
                [sys.executable, str(ledger_cli), "--data-dir", str(data_dir), *args, "--json"],
                check=True, capture_output=True, text=True,
            )
            return json.loads(result.stdout)

        preview = command("import", str(csv_path), "--dry-run")
        if preview["added"] != count or preview["skipped"] != 0 or data_dir.exists():
            raise ValueError("Dry-run import changed storage or reported unexpected counts.")
        first = command("import", str(csv_path))
        second = command("import", str(csv_path))
        if (first["added"], first["skipped"], second["added"], second["skipped"]) != (count, 0, 0, count):
            raise ValueError("Repeated import did not preserve stable transaction identity.")
        actual = command("list")["expenses"]
        fields = ("id", "date", "amount_minor", "category", "description")
        key = lambda row: tuple(row[field] for field in fields)
        if Counter(map(key, actual)) != Counter(map(key, expected)):
            raise ValueError("Imported records differ from the approved debit records.")
        duplicates = [row for row in actual if row["date"] == "2026-10-12"
                      and row["description"] == "Harbour Coffee" and row["amount_minor"] == 485]
        if len(duplicates) != 2 or len({row["id"] for row in duplicates}) != 2:
            raise ValueError("The two identical purchases did not survive as distinct records.")
        return {
            "source": "Manually approved synthetic labels; no model inference",
            "exported_debits": count,
            "excluded_credits": len(review["transactions"]) - count,
            "dry_run_added": preview["added"], "dry_run_created_storage": False,
            "first_import_added": first["added"], "second_import_added": second["added"],
            "second_import_skipped": second["skipped"],
            "identical_purchases_preserved": len(duplicates),
            "temporary_ledger_only": True,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pocket-ledger", type=Path, default=ROOT.parent / "pocket-ledger",
                        help="Pocket Ledger checkout directory or expense.py path")
    args = parser.parse_args()
    try:
        report = verify(args.pocket_ledger)
    except (ValueError, OSError, subprocess.CalledProcessError, KeyError) as error:
        parser.exit(1, f"Integration check failed: {error}\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
