# On-device Bank Statement Parser

Turn a PDF bank statement into reviewed expenses for [Pocket Ledger](https://github.com/Soumil-Makhija/pocket-ledger). A small local language model extracts transactions and suggests categories. You inspect the source evidence, correct mistakes, and approve expenses before exporting.

**Python 3.10+ · Local Ollama · Exact cents · No bank connection or hosted API**

```text
PDF -> local text extraction -> local model -> pending review -> approved CSV
                                                   |
                                          correct / add / reject
```

This is a companion project; it does not change Pocket Ledger or write to your ledger. It targets English, text-based Canadian deposit-account statements. The evaluation uses invented institutions and synthetic CAD transactions, not actual bank templates. Named-bank compatibility has not been established.

## Install

```sh
git clone https://github.com/Soumil-Makhija/on-device-bank-statement-parser.git
cd on-device-bank-statement-parser
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
bank-statement --help
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. You can also run `python -m bank_statement_parser` from the checkout.

Install [Ollama](https://ollama.com/) separately and download the model once with `ollama pull qwen3:4b-instruct`. Run its server bound to loopback, with cloud disabled:

```sh
OLLAMA_HOST=127.0.0.1:11434 OLLAMA_NO_CLOUD=1 ollama serve
```

Use an existing local server if one is running. Downloading tools and models requires internet access; parsing uses the installed local model. The parser never downloads models. `--model`, `--base-url`, and `--timeout` configure inference. Only HTTP loopback origins are accepted; proxies and redirects are disabled. Before sending statement text, a metadata request verifies the selected model is a local GGUF model and rejects cloud model metadata.

## Try a synthetic statement

```sh
bank-statement parse evaluation/fixtures/coast-maple.pdf -o private/demo.review.json
bank-statement review private/demo.review.json
```

The review shows each transaction's date, amount, debit/credit direction, category, status, page, and quoted source row. Compare it with the PDF, including checking for missing transactions. Every model proposal starts **pending**. Approval is your decision, and quoted evidence cannot guarantee correct interpretation.

Correct or reject rows using the displayed ID prefix (at least four characters):

```sh
bank-statement edit private/demo.review.json TRANSACTION_ID --category food
bank-statement review private/demo.review.json --reject TRANSACTION_ID
bank-statement review private/demo.review.json --approve TRANSACTION_ID
```

Replace `TRANSACTION_ID` with an actual ID. An edit returns an approved row to pending and preserves its ID. Multiple `--approve` or `--reject` flags are supported. After checking all rows and every source page, approve the remaining pending rows and export:

```sh
bank-statement review private/demo.review.json --approve-all
bank-statement export private/demo.review.json -o private/expenses.csv
```

Export requires a decision on **every row**, including credits. It writes **approved debits only**; deposits, refunds and other credits remain in the review. Transfers classified as debits are included when approved, so reject transfers you do not want counted as spending.

If model proposals fail validation or account balances disagree, inspect the source PDF and correct or add missing rows. Use `review --acknowledge-warnings` only after this check. Export blocks incomplete extraction or a balance mismatch until explicitly acknowledged. An acknowledgement is recorded in the review; it does not repair an extraction error.

Add a missed transaction with evidence copied from its source page:

```sh
bank-statement add private/demo.review.json \
  --pdf evaluation/fixtures/coast-maple.pdf --page 1 \
  --date 2026-10-02 --description "Harbour Coffee" --amount 4.85 \
  --direction debit --category food \
  --evidence "COPY THE EXACT ROW FROM YOUR SOURCE PAGE"
```

The supplied PDF must match the review's SHA-256 fingerprint; the date, description and amount must occur in the evidence. Adding a row or editing values clears prior warning acknowledgement. For encrypted PDFs, `parse --password` and `add --password` prompt securely rather than accepting a password in shell history.

Output files refuse replacement unless `--force` is supplied. Review/edit/add commands update their selected review atomically. Review files and exports contain private plain text; keep real data in a private folder outside the checkout. The `private/` folder is ignored as a convenience, not a security boundary.

## Import into Pocket Ledger

The CSV contains `id,date,amount,currency,category,description,created_at`, matching Pocket Ledger's seven-column import schema. Amounts are positive decimal expenses; dates are ISO. IDs are stable for the same source PDF and evidence, with an occurrence index to retain identical purchases. Re-importing an unchanged export skips existing IDs. Re-exporting edits after an import causes Pocket Ledger to report an ID conflict; correct the existing ledger entry with Pocket Ledger's `edit` command instead.

From a checkout with Pocket Ledger next to this repository:

```sh
python ../pocket-ledger/expense.py --data-dir private/demo-ledger import private/expenses.csv --dry-run
python ../pocket-ledger/expense.py --data-dir private/demo-ledger import private/expenses.csv
```

Use a separate ledger to explore synthetic data. Pocket Ledger uses one currency per ledger. The parser defaults to CAD and supports Pocket Ledger's other two-decimal currencies via `parse --currency`: USD, EUR, GBP, AUD, NZD, CHF, INR, CNY, SGD, HKD. This flag declares the statement currency; it does not convert amounts or detect foreign-exchange transactions.

## Accuracy and reproducibility

[The CC0 evaluation dataset](evaluation/DATASET.md) has 18 independently labeled transactions across three fictional institutions and four pages. It includes debit/credit columns, DR/CR markers, wrapped descriptions, month-name dates, duplicate purchases, fees, transfers, payroll and refunds. Labels are never sent to the model.

```sh
python -m pip install '.[dev]'
python scripts/generate_fixtures.py --check
bank-statement evaluate --dataset evaluation/manifest.json \
  --model qwen3:4b-instruct -o private/evaluation.json
```

Evaluation runs the production PDF, inference and validation pipeline. It reports exact extraction precision/recall/F1 using a multiset of date, normalized description, amount and direction. Category accuracy uses correctly extracted rows as its denominator; end-to-end category recall also counts missing rows. The report records dataset hash, model, time, thresholds, per-case counts and failures. A failed reference threshold returns exit code 1 while still saving the report.

Recorded results and their runtime details are in [evaluation/results](evaluation/results). The default Qwen3 4B model achieved **94.4% extraction F1**, **94.1% category accuracy** on exact matches, and **88.9% end-to-end category recall**. One wrapped description was incomplete and one matched row had the wrong category. The smaller Qwen2.5 1.5B model failed the reference checks (59.3% F1, 37.5% category accuracy); its report is retained.

This is a development evaluation used during implementation and model selection, not a held-out validation set. It measures the included synthetic layouts and cannot establish accuracy on your bank's PDFs. Temperature zero improves reproducibility but does not guarantee identical output across runtime, hardware or model versions.

## Validation and privacy

- Money uses integer cents throughout; floats, zero/negative expense amounts, invalid dates and mixed currencies are rejected.
- Source evidence must occur on the source page after whitespace normalization. The proposed date, amount and description must be supported by that evidence. Invalid proposals are reported, not silently accepted.
- Separate identical rows retain separate IDs. Duplicate model proposals exceeding the evidence's source occurrences are rejected.
- Opening and closing balances are checked with `opening + credits - debits = closing`. Missing balances are reported as unavailable. Credit-card debt balances use different conventions and require manual checking.
- The model receives local PDF text, not the ground-truth labels. The application has no telemetry, bank login, remote model provider or upload route. Keep the local runtime trusted and cloud disabled.
- Review and export writes use owner-only temporary files and atomic publication. Existing output files are protected unless replacement was requested. Files are not encrypted.
- Parse errors and model failures omit statement text. `review` deliberately prints financial details to your terminal; use it in a private session.

## Limits

Scanned/image-only PDFs need a separately run local OCR tool first. French statements, decimal-comma amounts, arbitrary bank templates, automatic foreign-currency handling, password/encryption variants beyond pypdf support, and unattended approval are outside the validated scope. Evidence validation cannot prove a row is complete or its direction/category correct. Model omissions can escape balance checks, particularly when balances are missing or errors cancel out. Always compare the entire PDF before approving.

Inputs are limited to 20 MiB, 40 pages, 20,000 extracted characters per page, 200,000 total characters, and 5 MiB decompressed content per page. Large/complex PDFs can still consume memory during PDF decompression. Reviews/exports are capped at 10 MiB and 50,000 rows. Each model request has a configurable timeout up to 180 seconds. Large pages that exceed model output limits fail without saving a partial review.

Overlapping statement periods or regenerated PDFs may produce different IDs for the same purchase. There is no cross-statement deduplication or ledger synchronization. Existing reviews are local editable files, not signed audit records. Concurrent editing of the same review from multiple processes is unsupported.

## Development

```sh
python -m pip install '.[dev]'
python -m unittest discover -s tests -v
python scripts/generate_fixtures.py --check
python scripts/verify_pocket_ledger.py --pocket-ledger ../pocket-ledger
```

CI tests Python 3.10 and 3.14 on Linux, macOS and Windows, including installation and the console entry point. Deterministic tests use synthetic PDFs and provider responses; CI does not download or run a model. The separate recorded evaluation provides real-model evidence.

`pdf.py` extracts bounded local text; `model.py` wraps Ollama's structured JSON API; `pipeline.py` validates source-grounded proposals; `core.py` owns review, money, reconciliation and CSV rules; `cli.py` exposes the workflow; `evaluation.py` measures it against independent labels.

Code: [MIT](LICENSE). Synthetic PDF fixtures and labels: [CC0-1.0](evaluation/DATASET.md).
