"""PDF to a review document. Model proposals are always pending review."""

from __future__ import annotations

from collections import Counter
import hashlib
from pathlib import Path
import re

from .core import SUPPORTED_CURRENCIES, parse_money, validate_candidate, validate_review
from .pdf import extract_pdf_bytes, read_pdf_bytes


def _header_context(first_page: str) -> str:
    """Retain date-bearing header lines, avoiding transaction rows as context."""
    context = []
    for line in first_page.splitlines()[:18]:
        stripped = line.strip()
        if not stripped:
            continue
        if re.search(r"\b(period|statement|year|currency|from|through|ending)\b", stripped, re.I):
            context.append(stripped)
    return "\n".join(context)[:2000]


def _balance(value, text, label):
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {"amount", "evidence"}:
        raise ValueError("Invalid balance")
    evidence = value["evidence"]
    amount = value["amount"]
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 1000:
        raise ValueError("Invalid balance")
    normalized = " ".join(evidence.split())
    if normalized not in " ".join(text.split()):
        raise ValueError("Unanchored balance")
    required_label = r"\b(opening|beginning|previous|balance forward)\b" if label == "opening" else r"\b(closing|ending|new balance)\b"
    if not re.search(required_label, evidence, re.I):
        raise ValueError("Unanchored balance label")
    parsed = parse_money(amount)
    money_tokens = re.findall(r"(?<![\w.])-?\d[\d,]*\.\d{2}(?!\d)", evidence)
    if parsed not in [parse_money(token.replace(",", "")) for token in money_tokens]:
        raise ValueError("Unanchored balance amount")
    return parsed


def parse_statement(path, client, currency="CAD", password=None) -> dict:
    if not isinstance(currency, str) or currency not in SUPPORTED_CURRENCIES:
        raise ValueError("Choose a supported statement currency before parsing.")
    data = read_pdf_bytes(path)
    pages = extract_pdf_bytes(data, password=password)
    source_hash = hashlib.sha256(data).hexdigest()
    review = {
        "schema_version": 1,
        "source_sha256": source_hash,
        "source_name": Path(path).name,
        "currency": currency,
        "model": client.model,
        "transactions": [],
        "warnings": [],
        "extraction_errors": [],
        "incomplete": False,
        "warnings_acknowledged": False,
    }
    if hasattr(client, "statement_context"):
        client.statement_context = _header_context(pages[0])
    date_context = _header_context(pages[0])
    for page_number, page_text in enumerate(pages, 1):
        result = client.extract(page_text, currency, page_number)
        if not isinstance(result, dict) or not isinstance(result.get("transactions"), list):
            raise ValueError("The model did not return a transaction list.")
        occurrences = Counter()
        for row_number, candidate in enumerate(result["transactions"], 1):
            try:
                if not isinstance(candidate, dict):
                    raise ValueError
                evidence_key = " ".join(str(candidate.get("evidence", "")).split())
                occurrence = occurrences[evidence_key]
                if not evidence_key or occurrence >= " ".join(page_text.split()).count(evidence_key):
                    raise ValueError("Proposal repeats evidence more often than it occurs in the source page.")
                transaction = validate_candidate(
                    candidate, page_text, page_number, currency, source_hash,
                    occurrence=occurrence, date_context=date_context,
                )
                occurrences[evidence_key] += 1
            except (ValueError, TypeError, KeyError):
                review["extraction_errors"].append(
                    f"Page {page_number}, proposed row {row_number} failed source or field validation."
                )
                continue
            review["transactions"].append(transaction)
        for label, field in (("opening", "opening_balance_minor"), ("closing", "closing_balance_minor")):
            try:
                amount = _balance(result.get(label + "_balance"), page_text, label)
                if amount is not None:
                    if field in review and review[field] != amount:
                        raise ValueError
                    review[field] = amount
            except (ValueError, TypeError):
                review["extraction_errors"].append(f"Page {page_number} returned an invalid or conflicting {label} balance.")
    if review["extraction_errors"]:
        review["incomplete"] = True
        review["warnings"].append("Some model proposals failed validation. Compare the entire statement before approving this review.")
    if not review["transactions"]:
        review["warnings"].append("No valid transactions were extracted. Check the statement manually.")
        review["incomplete"] = True
    if "opening_balance_minor" in review and "closing_balance_minor" in review:
        movement = sum((1 if row["direction"] == "credit" else -1) * row["amount_minor"] for row in review["transactions"])
        if review["opening_balance_minor"] + movement != review["closing_balance_minor"]:
            review["warnings"].append("Opening balance plus transaction movement does not match the closing balance.")
            review["incomplete"] = True
    return validate_review(review)
