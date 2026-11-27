# Recorded local-model evaluation

These reports were produced by real Ollama inference on the checked-in synthetic
PDFs through the production parser, with no manual corrections. Ground-truth
labels did not enter prompts. The same development dataset was used to inspect
failures and choose between two already-installed models; it is not held out.

| Model | Exact matches | Extraction F1 | Category accuracy on matches | End-to-end category recall | Reference checks |
| --- | ---: | ---: | ---: | ---: | --- |
| Qwen2.5 1.5B | 8 / 18 | 59.3% | 37.5% | 16.7% | Failed |
| Qwen3 4B Instruct (default) | 17 / 18 | 94.4% | 94.1% | 88.9% | Passed |

Qwen3 missed the continuation word of a wrapped merchant description and
miscategorized one otherwise correctly extracted transaction. The first failure
counts as both a false negative and a false positive in the exact-match metric.
Evidence and balances alone did not detect those semantic mistakes. Human review
is required even when a statement has no validation warnings.

The weaker model also produced invalid dates, incomplete evidence, incorrect
directions/categories and invalid balance evidence. Its failures are preserved
in [qwen2.5-1.5b.json](qwen2.5-1.5b.json).

Both models ran on an Apple M2 Mac with 8 GiB unified memory, Ollama 0.40.13,
Python 3.14.2, and pypdf 6.21.4. Installed model metadata:

| Model | Quantization | Ollama manifest SHA-256 |
| --- | --- | --- |
| qwen2.5:1.5b | Q4_K_M | `65ec06548149b04c096a120e4a6da9d4017ea809c91734ea5631e89f96ddc57b` |
| qwen3:4b-instruct | Q4_K_M | `0edcdef34593eac1aa2be9c7d06c432dcf81945adca5eca2f27662c18f168ba0` |

The default model report includes exact prompt/schema hashes and runtime options.
The baseline predates the metadata recorder; its runtime configuration was the
same except for the model. Recorded duration includes model loading, and concurrent
local workload can affect it; these are accuracy checks, not throughput benchmarks.

[The live CLI smoke check](live-cli-smoke.json) separately ran the default model
on Coast Maple through `parse`, verified all six pending rows against labels,
approved them, and exported five expenses. A Pocket Ledger dry-run created no
storage; the first real import added five records and the second skipped all five.
Both identical purchases retained distinct IDs. All storage was temporary.

Reproduce from the repository root with a trusted, cloud-disabled local Ollama:

```sh
bank-statement evaluate --dataset evaluation/manifest.json \
  --model qwen3:4b-instruct --output private/qwen3-evaluation.json
```

Compare `dataset_sha256` before comparing scores. Each report hashes the exact
manifest and PDF bytes; regenerating with different ReportLab/zlib builds can
change that digest even when decoded document content is identical. The 18-row
dataset cannot establish named-bank coverage or real-world accuracy.
