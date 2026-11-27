"""Strict local review records, exact money and Pocket Ledger interchange."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
from datetime import date as calendar_date


CATEGORIES = (
    "food", "groceries", "transport", "housing", "utilities", "shopping",
    "health", "entertainment", "income", "fees", "transfer", "other",
)
SUPPORTED_CURRENCIES = (
    "CAD", "USD", "EUR", "GBP", "AUD", "NZD", "CHF", "INR", "CNY", "SGD", "HKD",
)
MAX_AMOUNT_MINOR = 99_999_999_999
MAX_TRANSACTIONS = 50_000
MAX_FILE_BYTES = 10 * 1024 * 1024
CSV_FIELDS = ("id", "date", "amount", "currency", "category", "description", "created_at")
_HEX32 = re.compile(r"[0-9a-f]{32}\Z")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_MONEY = re.compile(r"([+-]?)(\d+|\d{1,3}(?:,\d{3})+)(?:\.(\d{1,2}))?\Z")
_MONTHS = (
    "January", "February", "March", "April", "May", "June", "July", "August",
    "September", "October", "November", "December",
)


def parse_money(value: str) -> int:
    """Parse signed decimal text to cents without binary floating point."""
    if not isinstance(value, str):
        raise ValueError("Amount must be decimal text, such as 12.50.")
    match = _MONEY.fullmatch(value.strip())
    if not match:
        raise ValueError("Amount must use a decimal point and at most two decimal places.")
    sign, whole, fraction = match.groups()
    # Bound before int conversion (also avoids excessive integer input work).
    digits = whole.replace(",", "").lstrip("0") or "0"
    if len(digits) > 9:
        raise ValueError("Amount cannot exceed 999999999.99.")
    result = int(digits) * 100 + int((fraction or "").ljust(2, "0"))
    if result > MAX_AMOUNT_MINOR:
        raise ValueError("Amount cannot exceed 999999999.99.")
    return -result if sign == "-" else result


def _text(value, label: str, limit: int, *, multiline: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text.")
    if any((ord(char) < 32 and not (multiline and char in "\t\r\n")) or ord(char) == 127 for char in value):
        raise ValueError(f"{label} contains control characters.")
    normalized = " ".join(value.split())
    if not 1 <= len(normalized) <= limit:
        raise ValueError(f"{label} must contain 1 to {limit} characters.")
    return normalized


def _date(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Date must use YYYY-MM-DD.")
    try:
        calendar_date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Date must be a valid calendar date.") from exc
    return value


def _integer(value, label: str, *, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer between {minimum} and {maximum}.")
    return value


def _strings(value, label: str) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_TRANSACTIONS:
        raise ValueError(f"{label} must be a list of at most {MAX_TRANSACTIONS} messages.")
    return [_text(item, label, 1000, multiline=True) for item in value]


def _choice(value, choices, label: str) -> str:
    if not isinstance(value, str) or value not in choices:
        raise ValueError(f"{label} must be one of: {', '.join(choices)}.")
    return value


def _transaction(value: dict, currency: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Each transaction must be an object.")
    required = {"id", "date", "description", "amount_minor", "direction", "category", "currency", "page", "evidence", "status", "warnings"}
    if not required.issubset(value):
        raise ValueError("Transaction is missing required fields.")
    identifier = value["id"]
    if not isinstance(identifier, str) or not _HEX32.fullmatch(identifier):
        raise ValueError("Transaction ID must contain 32 lowercase hexadecimal characters.")
    if value["currency"] != currency:
        raise ValueError("Transaction currency differs from the review currency.")
    return {
        "id": identifier,
        "date": _date(value["date"]),
        "description": _text(value["description"], "Description", 240),
        "amount_minor": _integer(value["amount_minor"], "Amount", minimum=1, maximum=MAX_AMOUNT_MINOR),
        "direction": _choice(value["direction"], ("debit", "credit"), "Direction"),
        "category": _choice(value["category"], CATEGORIES, "Category"),
        "currency": currency,
        "page": _integer(value["page"], "Page", minimum=1, maximum=10_000),
        "evidence": _text(value["evidence"], "Evidence", 4000, multiline=True),
        "status": _choice(value["status"], ("pending", "approved", "rejected"), "Status"),
        "warnings": _strings(value["warnings"], "Transaction warnings"),
    }


def validate_review(value: dict) -> dict:
    """Validate a complete review and return an independent normalized copy."""
    if not isinstance(value, dict):
        raise ValueError("Review must be an object.")
    required = {"schema_version", "source_sha256", "source_name", "currency", "model", "transactions", "warnings"}
    if not required.issubset(value):
        raise ValueError("Review is missing required fields.")
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("Unsupported review schema; expected version 1.")
    source_hash = value["source_sha256"]
    if not isinstance(source_hash, str) or not _HEX64.fullmatch(source_hash):
        raise ValueError("Source SHA256 must contain 64 lowercase hexadecimal characters.")
    currency = _choice(value["currency"], SUPPORTED_CURRENCIES, "Currency")
    transactions = value["transactions"]
    if not isinstance(transactions, list) or len(transactions) > MAX_TRANSACTIONS:
        raise ValueError(f"Review must contain at most {MAX_TRANSACTIONS} transactions.")
    rows = [_transaction(row, currency) for row in transactions]
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Review contains duplicate transaction IDs.")
    result = {
        "schema_version": 1,
        "source_sha256": source_hash,
        "source_name": _text(value["source_name"], "Source name", 255),
        "currency": currency,
        "model": _text(value["model"], "Model", 200),
        "transactions": rows,
        "warnings": _strings(value["warnings"], "Review warnings"),
    }
    for key in ("opening_balance_minor", "closing_balance_minor"):
        if key in value:
            result[key] = None if value[key] is None else _integer(value[key], key, minimum=-MAX_AMOUNT_MINOR, maximum=MAX_AMOUNT_MINOR)
    if "extraction_errors" in value:
        result["extraction_errors"] = _strings(value["extraction_errors"], "Extraction errors")
    for key in ("incomplete", "warnings_acknowledged"):
        if key in value:
            if type(value[key]) is not bool:
                raise ValueError(f"{key} must be true or false.")
            result[key] = value[key]
    return result


def _date_in_evidence(iso_date: str, evidence: str, page_text: str) -> bool:
    parsed = calendar_date.fromisoformat(iso_date)
    # For statements with a year only in the heading, require it somewhere on-page.
    if not re.search(rf"(?<!\d){parsed.year}(?!\d)", page_text):
        return False
    month, day, year = parsed.month, parsed.day, parsed.year
    # Canadian statements use both numeric conventions, depending on the bank.
    numeric = (
        rf"{year}[-/]0?{month}[-/]0?{day}",
        rf"0?{month}[-/]0?{day}(?:[-/](?:{year}|{year % 100:02}))?",
        rf"0?{day}[-/]0?{month}(?:[-/](?:{year}|{year % 100:02}))?",
    )
    month_name = _MONTHS[month - 1]
    month_pattern = rf"(?:{month_name}|{month_name[:3]}\.?)"
    # Do not accept a partial month/day match when a different explicit year
    # follows it (the page can contain another year in the statement heading).
    words = (
        rf"{month_pattern}\s+0?{day}(?:,?\s+{year})?(?!,?\s+\d{{4}}\b)",
        rf"0?{day}\s+{month_pattern}(?:\s+{year})?(?!\s+\d{{4}}\b)",
    )
    return any(re.search(rf"(?<![\w/\-])(?:{pattern})(?![\w/\-])", evidence, re.I) for pattern in numeric + words)


def _amount_in_evidence(amount_minor: int, evidence: str) -> bool:
    whole, fraction = divmod(amount_minor, 100)
    plain = f"{whole}.{fraction:02}"
    grouped = f"{whole:,}.{fraction:02}"
    return any(re.search(rf"(?<![\d.,]){re.escape(token)}(?![\d.,])", evidence) for token in (plain, grouped))


def _description_in_evidence(description: str, evidence: str) -> bool:
    """Match source-order description words around transaction-column tokens.

    PDF text extraction can place an amount or a blank-column dash between a
    merchant's first line and its wrapped continuation. Only explicit currency,
    money, debit/credit markers and blank-column dashes may be skipped. Dates and
    other merchant/prose words cannot be skipped to join descriptions across rows.
    """
    expected = description.casefold().split()
    source = evidence.casefold().split()
    permitted = {currency.casefold() for currency in SUPPORTED_CURRENCIES} | {"dr", "cr", "-", "$", "€", "£"}
    money = re.compile(r"(?:[$€£])?[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)\.\d{2}\Z")
    for start, token in enumerate(source):
        if token != expected[0]:
            continue
        matched = 1
        if matched == len(expected):
            return True
        for token in source[start + 1:]:
            if token == expected[matched]:
                matched += 1
                if matched == len(expected):
                    return True
            elif token not in permitted and not money.fullmatch(token):
                break
    return False


def validate_candidate(value: dict, page_text: str, page_number: int, currency: str, source_sha256: str, occurrence: int = 0, *, date_context: str = "") -> dict:
    """Ground a model's proposed row in source text and give it a stable identity.

    Grounding detects invented fields, not omitted rows or ambiguous debit/credit
    columns. Every accepted proposal remains pending for human review.
    """
    if not isinstance(value, dict) or not {"date", "description", "amount", "direction", "category", "evidence"}.issubset(value):
        raise ValueError("Model transaction is missing required fields.")
    if not isinstance(page_text, str) or not isinstance(date_context, str):
        raise ValueError("Page text and date context must be text.")
    _integer(page_number, "Page", minimum=1, maximum=10_000)
    _integer(occurrence, "Occurrence", minimum=0, maximum=MAX_TRANSACTIONS)
    _choice(currency, SUPPORTED_CURRENCIES, "Currency")
    if not isinstance(source_sha256, str) or not _HEX64.fullmatch(source_sha256):
        raise ValueError("Source SHA256 must contain 64 lowercase hexadecimal characters.")
    evidence = _text(value["evidence"], "Evidence", 4000, multiline=True)
    normalized_page = " ".join(page_text.split())
    if evidence not in normalized_page:
        raise ValueError("Model evidence does not occur in the source page.")
    description = _text(value["description"], "Description", 240, multiline=True)
    if not _description_in_evidence(description, evidence):
        raise ValueError("Model description does not occur in its evidence.")
    iso_date = _date(value["date"])
    if not _date_in_evidence(iso_date, evidence, normalized_page + " " + date_context):
        raise ValueError("Model date is not supported by source evidence.")
    amount_minor = parse_money(value["amount"])
    if amount_minor <= 0:
        raise ValueError("Model amount must be positive; direction is a separate field.")
    if not _amount_in_evidence(amount_minor, evidence):
        raise ValueError("Model amount is not supported by source evidence.")
    direction = _choice(value["direction"], ("debit", "credit"), "Direction")
    category = _choice(value["category"], CATEGORIES, "Category")
    identity = json.dumps([source_sha256, page_number, evidence, occurrence], ensure_ascii=False, separators=(",", ":"))
    return {
        "id": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:32],
        "date": iso_date,
        "description": description,
        "amount_minor": amount_minor,
        "direction": direction,
        "category": category,
        "currency": currency,
        "page": page_number,
        "evidence": evidence,
        "status": "pending",
        "warnings": [],
    }


def update_transaction(review: dict, identifier: str, *, status=None, date=None, description=None, amount=None, category=None, direction=None) -> dict:
    """Return an updated review; edits invalidate previous approval by default."""
    result = validate_review(review)
    if not isinstance(identifier, str) or not re.fullmatch(r"[0-9a-f]{4,32}", identifier):
        raise ValueError("Use a transaction ID or a unique prefix of at least 4 hex characters.")
    matches = [row for row in result["transactions"] if row["id"].startswith(identifier)]
    if len(matches) != 1:
        raise ValueError("Transaction ID was not found or is ambiguous.")
    row = matches[0]
    edits = {"date": date, "description": description, "category": category, "direction": direction}
    changed = False
    for key, value in edits.items():
        if value is not None and row[key] != value:
            row[key] = value
            changed = True
    if amount is not None:
        amount_minor = parse_money(amount)
        if row["amount_minor"] != amount_minor:
            row["amount_minor"] = amount_minor
            changed = True
    membership_changed = status is not None and (row["status"] == "rejected") != (status == "rejected")
    if status is not None:
        row["status"] = status
    elif changed:
        row["status"] = "pending"
    if changed:
        row["warnings"] = list(dict.fromkeys(row["warnings"] + ["Manually edited: compare this row with the original PDF."]))
    if changed or membership_changed:
        result["warnings_acknowledged"] = False
    return validate_review(result)


def reconcile_balances(review: dict) -> list[str]:
    """Compare statement movement to supplied account balances using exact cents."""
    checked = validate_review(review)
    opening, closing = checked.get("opening_balance_minor"), checked.get("closing_balance_minor")
    if opening is None or closing is None:
        return ["Balance reconciliation unavailable: opening and closing balances are required."]
    movement = sum(row["amount_minor"] * (1 if row["direction"] == "credit" else -1) for row in checked["transactions"] if row["status"] != "rejected")
    if opening + movement != closing:
        return ["Balance mismatch: opening balance plus extracted credits minus debits does not equal closing balance."]
    return []


def _write_bytes(path, content: bytes, *, force: bool) -> None:
    if len(content) > MAX_FILE_BYTES:
        raise ValueError("Output exceeds the 10 MiB file limit.")
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if force:
            os.replace(temporary, target)
        else:
            # Linking makes non-overwrite publication atomic, even with concurrent
            # writers. The temporary file was created with owner-only permissions.
            try:
                os.link(temporary, target)
            except FileExistsError as exc:
                raise ValueError("Output already exists; use --force to replace it.") from exc
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def write_json(path, data: dict, force: bool = False) -> None:
    checked = validate_review(data)
    content = (json.dumps(checked, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes(path, content, force=force)


def write_report_json(path, data: dict, force: bool = False) -> None:
    """Write a generic JSON report with the same private, atomic file semantics."""
    if not isinstance(data, dict):
        raise ValueError("Report must be an object.")
    content = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    _write_bytes(path, content, force=force)


def _spreadsheet_safe(value: str) -> str:
    return "'" + value if value.startswith(("=", "+", "-", "@", "'")) else value


def export_csv(review: dict, path, force: bool = False) -> int:
    """Write approved expenses in Pocket Ledger's lossless seven-column format."""
    checked = validate_review(review)
    if any(row["status"] == "pending" for row in checked["transactions"]):
        raise ValueError("Review every pending transaction before exporting.")
    if checked.get("incomplete", False) and not checked.get("warnings_acknowledged", False):
        raise ValueError("Extraction is incomplete; acknowledge warnings after checking the original PDF.")
    if checked.get("opening_balance_minor") is not None and checked.get("closing_balance_minor") is not None and reconcile_balances(checked) and not checked.get("warnings_acknowledged", False):
        raise ValueError("Balances do not reconcile; acknowledge warnings after checking the original PDF.")
    rows = [row for row in checked["transactions"] if row["status"] == "approved" and row["direction"] == "debit"]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in rows:
        whole, cents = divmod(row["amount_minor"], 100)
        writer.writerow({
            "id": row["id"],
            "date": row["date"],
            "amount": f"{whole}.{cents:02}",
            "currency": row["currency"],
            "category": _spreadsheet_safe(row["category"]),
            "description": _spreadsheet_safe(row["description"]),
            "created_at": row["date"] + "T00:00:00+00:00",
        })
    _write_bytes(path, output.getvalue().encode("utf-8"), force=force)
    return len(rows)
