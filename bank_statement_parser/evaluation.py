"""Exact, duplicate-aware measurement against independent synthetic labels."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import platform
import time


COUNT_FIELDS = (
    "expected_count", "predicted_count", "matched_count", "missing_count",
    "spurious_count", "category_correct_count",
)


def _normalized(value):
    return " ".join(str(value).split()).casefold()


def _key(row):
    return (row["date"], _normalized(row["description"]), row["amount_minor"], row["direction"])


def _rates(counts):
    expected = counts["expected_count"]
    predicted = counts["predicted_count"]
    matched = counts["matched_count"]
    correct = counts["category_correct_count"]
    precision = matched / predicted if predicted else float(expected == 0)
    recall = matched / expected if expected else 1.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        **counts,
        "tp": matched, "fp": counts["spurious_count"], "fn": counts["missing_count"],
        "category_correct": correct,
        "extraction_precision": precision,
        "extraction_recall": recall,
        "extraction_f1": f1,
        "category_accuracy": correct / matched if matched else float(expected == predicted == 0),
        "end_to_end_category_recall": correct / expected if expected else 1.0,
    }


def score_transactions(expected, predicted):
    """Match date, normalized merchant, positive cents and debit/credit as a multiset.

    Within otherwise identical purchases, category credit is also multiset based.
    A missing duplicate is a false negative; an extra duplicate is a false positive.
    Category accuracy's denominator is matched transactions, while end-to-end
    category recall includes every labeled transaction, including missing rows.
    """
    expected_groups = defaultdict(Counter)
    predicted_groups = defaultdict(Counter)
    for row in expected:
        expected_groups[_key(row)][_normalized(row["category"])] += 1
    for row in predicted:
        predicted_groups[_key(row)][_normalized(row["category"])] += 1
    matched = 0
    correct = 0
    for key in expected_groups.keys() | predicted_groups.keys():
        left, right = expected_groups[key], predicted_groups[key]
        matched += min(sum(left.values()), sum(right.values()))
        correct += sum((left & right).values())
    return _rates({
        "expected_count": len(expected), "predicted_count": len(predicted),
        "matched_count": matched, "missing_count": len(expected) - matched,
        "spurious_count": len(predicted) - matched, "category_correct_count": correct,
    })


def reproducibility_metadata(client):
    """Identify the runtime and exact prompt/schema without recording host paths."""
    from pypdf import __version__ as pypdf_version
    from .model import RESPONSE_SCHEMA, SYSTEM_PROMPT

    schema_bytes = json.dumps(
        RESPONSE_SCHEMA, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    ).encode("utf-8")
    return {
        "python_version": platform.python_version(),
        "platform": {
            "system": platform.system(), "release": platform.release(),
            "machine": platform.machine(),
        },
        "pypdf_version": pypdf_version,
        "system_prompt_sha256": hashlib.sha256(SYSTEM_PROMPT.encode("utf-8")).hexdigest(),
        "response_schema_sha256": hashlib.sha256(schema_bytes).hexdigest(),
        "response_schema_serialization": "UTF-8 JSON; sorted keys; separators comma/colon; ensure_ascii false",
        "inference_options": {"temperature": 0, "seed": 0, "num_ctx": 8192, "num_predict": 6000},
        "inference_options_source": "OllamaClient.extract request options",
        "timeout_seconds": getattr(client, "timeout", None),
        "client_class": type(client).__name__,
    }


def evaluate_dataset(manifest_path, client):
    """Run the production pipeline. Never supply labels to the model.

    A report is evidence of the client actually passed by its caller. Deterministic
    unit tests patch the parser and do not publish their reports as live results.
    """
    from .pipeline import parse_statement

    reproducibility = reproducibility_metadata(client)
    manifest_path = Path(manifest_path)
    manifest_bytes = manifest_path.read_bytes()
    manifest = json.loads(manifest_bytes)
    if manifest.get("schema_version") != 1 or not manifest.get("cases"):
        raise ValueError("Unsupported or empty evaluation manifest")
    digest = hashlib.sha256(manifest_bytes)
    paths = []
    for case in manifest["cases"]:
        pdf = (manifest_path.parent / case["pdf"]).resolve()
        try:
            pdf.relative_to(manifest_path.parent.resolve())
        except ValueError:
            raise ValueError("Evaluation PDFs must remain inside the dataset directory") from None
        digest.update(case["pdf"].encode("utf-8"))
        digest.update(pdf.read_bytes())
        paths.append(pdf)
    started = time.perf_counter()
    case_reports = []
    for index, (case, pdf) in enumerate(zip(manifest["cases"], paths), 1):
        case_started = time.perf_counter()
        review = parse_statement(pdf, client, currency=case.get("currency", "CAD"))
        case_reports.append({
            "id": case["id"],
            **score_transactions(case["transactions"], review["transactions"]),
            "incomplete": bool(review.get("incomplete", False)),
            "extraction_error_count": len(review.get("extraction_errors", [])),
            "duration_seconds": round(time.perf_counter() - case_started, 3),
        })
    totals = _rates({key: sum(case[key] for case in case_reports) for key in COUNT_FIELDS})
    thresholds = {"extraction_f1": 0.90, "category_accuracy": 0.80, "end_to_end_category_recall": 0.80}
    return {
        "schema_version": 1,
        "evaluated_at_utc": datetime.now(timezone.utc).isoformat(),
        "model": getattr(client, "model", "unspecified"),
        "endpoint": getattr(client, "base_url", "unspecified"),
        "dataset_sha256": digest.hexdigest(),
        "dataset_license": manifest.get("license", "unspecified"),
        "reproducibility": reproducibility,
        "method": "Production PDF/model pipeline; exact duplicate-aware extraction; independent labels",
        "duration_seconds": round(time.perf_counter() - started, 3),
        "thresholds": thresholds,
        "meets_reference_thresholds": all(totals[key] >= value for key, value in thresholds.items())
        and not any(case["incomplete"] for case in case_reports),
        "totals": totals,
        "cases": case_reports,
    }
