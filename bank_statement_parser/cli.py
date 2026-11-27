"""An explicit parse, inspect, correct, approve, export workflow."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import sys
from pathlib import Path

from . import __version__
from .core import (
    export_csv, reconcile_balances, update_transaction, validate_candidate,
    validate_review, write_json, write_report_json,
)
from .model import DEFAULT_MODEL, OllamaClient
from .pdf import extract_pdf_bytes, read_pdf_bytes
from .pipeline import parse_statement


def load_review(path: Path) -> dict:
    if path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("Review file exceeds 10 MiB.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("Review file must contain valid UTF-8 JSON.") from exc
    return validate_review(data)


def add_model_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Installed local Ollama model (default {DEFAULT_MODEL})")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434", help="Loopback Ollama URL only")
    parser.add_argument("--timeout", type=float, default=120, help="Request timeout in seconds (1-180)")


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bank-statement", description="Parse locally. Review every row. Export approved expenses."
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    parse = sub.add_parser("parse", help="Extract a PDF with a local model into pending review JSON")
    parse.add_argument("pdf", type=Path)
    parse.add_argument("-o", "--output", type=Path, required=True)
    parse.add_argument("--currency", default="CAD", help="Statement currency (default CAD)")
    parse.add_argument("--password", action="store_true", help="Prompt securely for the PDF password")
    parse.add_argument("--force", action="store_true", help="Replace an existing output")
    add_model_options(parse)
    review = sub.add_parser("review", help="Inspect rows, approve/reject, or acknowledge extraction warnings")
    review.add_argument("file", type=Path)
    review.add_argument("--approve", action="append", default=[], metavar="ID")
    review.add_argument("--reject", action="append", default=[], metavar="ID")
    review.add_argument("--approve-all", action="store_true", help="Approve every pending row after inspecting the PDF")
    review.add_argument("--acknowledge-warnings", action="store_true", help="Confirm you checked missing/invalid rows against the PDF")
    edit = sub.add_parser("edit", help="Correct one row; changes return it to pending review")
    edit.add_argument("file", type=Path)
    edit.add_argument("id")
    field_help = {"date": "YYYY-MM-DD", "amount": "Positive decimal dollars, e.g. 4.85",
                  "description": "Merchant description, up to 240 characters"}
    for field in ("date", "description", "amount"):
        edit.add_argument("--" + field, help=field_help[field])
    from .core import CATEGORIES
    edit.add_argument("--category", choices=CATEGORIES)
    edit.add_argument("--direction", choices=("debit", "credit"))
    edit.add_argument("--approve", action="store_true", help="Approve the corrected values")
    add = sub.add_parser("add", help="Add a missed row, anchored to the original PDF")
    add.add_argument("file", type=Path)
    add.add_argument("--pdf", type=Path, required=True)
    add.add_argument("--page", type=int, required=True)
    for field in ("date", "description", "amount", "evidence"):
        add.add_argument("--" + field, required=True, help=field_help.get(field, "Exact complete row from the source page"))
    add.add_argument("--category", choices=CATEGORIES, required=True)
    add.add_argument("--direction", choices=("debit", "credit"), required=True)
    add.add_argument("--password", action="store_true")
    export = sub.add_parser("export", help="Export approved debits to Pocket Ledger CSV")
    export.add_argument("file", type=Path)
    export.add_argument("-o", "--output", type=Path, required=True)
    export.add_argument("--force", action="store_true")
    evaluate = sub.add_parser("evaluate", help="Measure real local inference against synthetic ground truth")
    evaluate.add_argument("--dataset", type=Path, default=Path("evaluation/manifest.json"))
    evaluate.add_argument("-o", "--output", type=Path, required=True)
    evaluate.add_argument("--force", action="store_true")
    add_model_options(evaluate)
    return parser


def resolve_id(review: dict, prefix: str) -> str:
    if len(prefix) < 4:
        raise ValueError("Use at least four characters of a transaction ID.")
    matches = [row["id"] for row in review["transactions"] if row["id"].startswith(prefix)]
    if len(matches) != 1:
        raise ValueError("Transaction ID must match exactly one row.")
    return matches[0]


def print_review(review: dict) -> None:
    print(f"STATEMENT REVIEW / {review['currency']} / {len(review['transactions'])} rows")
    print("ID            DATE        FLOW    AMOUNT       STATUS    CATEGORY       DESCRIPTION")
    for row in review["transactions"]:
        amount = f"{row['amount_minor'] // 100}.{row['amount_minor'] % 100:02d}"
        print(f"{row['id'][:12]}  {row['date']}  {row['direction']:<6}  {amount:>10}  "
              f"{row['status']:<8}  {row['category']:<13}  {row['description']}")
        print(f"  p.{row['page']} | {row['evidence']}")
        for warning in row.get("warnings", []):
            print(f"  Warning: {warning}")
    for warning in dict.fromkeys(review.get("warnings", []) + review.get("extraction_errors", []) + reconcile_balances(review)):
        print(f"Warning: {warning}")
    if review.get("incomplete"):
        print("Extraction had errors. Compare every page and add missed rows before acknowledging warnings.")
    if review.get("warnings_acknowledged"):
        print("Extraction warnings acknowledged by the reviewer.")
    print("Credits stay in this review; Pocket Ledger CSV contains approved debits only.")


def client_for(args: argparse.Namespace) -> OllamaClient:
    return OllamaClient(base_url=args.base_url, model=args.model, timeout=args.timeout)


def run(args: argparse.Namespace) -> int:
    if args.command in {"parse", "export", "evaluate"}:
        if args.output.exists() and not args.force:
            raise ValueError("Output exists; choose another path or pass --force.")
        source = args.pdf if args.command == "parse" else args.file if args.command == "export" else args.dataset
        if source.resolve() == args.output.resolve():
            raise ValueError("Output must differ from the input.")
    if args.command == "parse":
        password = getpass.getpass("PDF password: ") if args.password else None
        result = parse_statement(args.pdf, client_for(args), currency=args.currency, password=password)
        write_json(args.output, result, force=args.force)
        print(f"Saved {len(result['transactions'])} pending rows. Inspect with: bank-statement review {args.output}")
        if result.get("incomplete"):
            print("Extraction errors require review; no expenses are approved.", file=sys.stderr)
        return 0
    if args.command == "evaluate":
        from .evaluation import evaluate_dataset
        result = evaluate_dataset(args.dataset, client_for(args))
        write_report_json(args.output, result, force=args.force)
        print(json.dumps(result, indent=2))
        return 0 if result["meets_reference_thresholds"] else 1
    review = load_review(args.file)
    if args.command == "review":
        mutated = bool(args.approve or args.reject or args.approve_all or args.acknowledge_warnings)
        approve_ids = {resolve_id(review, item) for item in args.approve}
        reject_ids = {resolve_id(review, item) for item in args.reject}
        if approve_ids & reject_ids or (args.approve_all and reject_ids):
            raise ValueError("Approval and rejection selections must not overlap.")
        if (approve_ids or args.approve_all) and review.get("incomplete") and not (review.get("warnings_acknowledged") or args.acknowledge_warnings):
            raise ValueError("Check extraction errors against the PDF, then use --acknowledge-warnings.")
        if args.approve_all:
            approve_ids.update(row["id"] for row in review["transactions"] if row["status"] == "pending")
        for row_id in approve_ids:
            review = update_transaction(review, row_id, status="approved")
        for row_id in reject_ids:
            review = update_transaction(review, row_id, status="rejected")
        if args.acknowledge_warnings:
            review["warnings_acknowledged"] = True
        if mutated:
            write_json(args.file, validate_review(review), force=True)
        print_review(review)
    elif args.command == "edit":
        fields = {field: getattr(args, field) for field in ("date", "description", "amount", "category", "direction")
                  if getattr(args, field) is not None}
        if not fields:
            raise ValueError("Supply at least one field to correct.")
        if args.approve:
            if review.get("incomplete") and not review.get("warnings_acknowledged"):
                raise ValueError("Acknowledge extraction warnings before approving corrected rows.")
            fields["status"] = "approved"
        review = update_transaction(review, resolve_id(review, args.id), **fields)
        write_json(args.file, review, force=True)
        print("Correction saved.")
    elif args.command == "add":
        data = read_pdf_bytes(args.pdf)
        if hashlib.sha256(data).hexdigest() != review["source_sha256"]:
            raise ValueError("PDF does not match this review's source fingerprint.")
        pages = extract_pdf_bytes(data, password=getpass.getpass("PDF password: ") if args.password else None)
        if not 1 <= args.page <= len(pages):
            raise ValueError("Page is outside the PDF.")
        candidate = {field: getattr(args, field) for field in ("date", "description", "amount", "category", "direction", "evidence")}
        from .pipeline import _header_context
        row = validate_candidate(candidate, pages[args.page - 1], args.page, review["currency"], review["source_sha256"], occurrence=len(review["transactions"]), date_context=_header_context(pages[0]))
        review["transactions"].append(row)
        review["warnings_acknowledged"] = False
        write_json(args.file, validate_review(review), force=True)
        print(f"Added pending row {row['id'][:12]}.")
    elif args.command == "export":
        export_csv(review, args.output, force=args.force)
        count = sum(row["status"] == "approved" and row["direction"] == "debit" for row in review["transactions"])
        print(f"Exported {count} approved expenses. Credits were excluded.")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = make_parser().parse_args(argv)
    try:
        return run(args)
    except (OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted; no pending output was saved.", file=sys.stderr)
        return 130
