# Synthetic evaluation dataset

The three institutions, customer, account and all transactions were invented for
this repository. These are Canadian CAD chequing-style examples, not replicas of
real bank forms. They do not establish compatibility with a named Canadian bank.
The PDFs, labels, and dataset documentation are dedicated to the public domain
under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).

`manifest.json` contains independent ground truth for 18 transactions in three
statements and four PDF pages:

| Case | Rows | Pages | Features |
| --- | ---: | ---: | --- |
| Coast Maple | 6 | 1 | ISO dates, debit/credit columns, payroll, two identical purchases |
| North Pine | 6 | 2 | Month/day dates, repeated year and page header, wrapped utility merchant |
| Cedar Coast | 6 | 1 | Day/month/year dates, DR/CR markers, transfer, fee, refund |

Generate the same bytes with:

```sh
python -m pip install 'reportlab>=4,<5'
python scripts/generate_fixtures.py
python scripts/generate_fixtures.py --check
# Optional byte check when using the same ReportLab and zlib build:
python scripts/generate_fixtures.py --check-bytes
```

ReportLab's invariant PDF mode fixes internal dates and document identifiers.
`--check` regenerates into temporary storage and verifies exact labels, decoded
PDF drawing instructions, page dimensions, font/resources, extracted text and
document metadata. The Windows zlib build can compress identical instructions
into different bytes, so cross-platform CI checks decoded content. It does not
rewrite the checked-in PDFs. `--check-bytes` additionally requires identical file
serialization and is intended for matching ReportLab/zlib builds. A report hashes
the manifest, relative PDF filenames, and actual PDF bytes to identify the exact
dataset used for inference. Ground-truth labels never enter model prompts.

Run a real local model through the production PDF and validation pipeline:

```sh
bank-statement evaluate --dataset evaluation/manifest.json --model qwen2.5:1.5b --output local-data/evaluation.json
```

The report includes model/endpoint, runtime, per-case counts, and micro-averaged
scores. Matching requires an exact date, exact integer-cent amount, debit/credit
direction, and merchant description after case/whitespace normalization. A
multiset preserves duplicate purchases. Missing duplicate occurrences are false
negatives; extra occurrences are false positives. Category accuracy is correct
categories divided by exact extraction matches. End-to-end category recall
divides correct categories by all expected transactions, including omissions.

The reference bar is extraction F1 >= 0.90, matched-row category accuracy >= 0.80,
end-to-end category recall >= 0.80, and no rejected candidate rows. These are
engineering acceptance checks for this tiny synthetic dataset, not estimates of
real-world bank coverage. Inspect individual failures and the PDFs. A report
that fails the bar must remain reported as a failure. Local-model outputs may
differ with model/runtime/platform versions despite temperature zero.

CI uses deterministic metric and pipeline tests. It does not download models or
claim real-model inference. Only a separately run, recorded local-model report
is live model evidence. No real bank statement belongs in this public dataset.
