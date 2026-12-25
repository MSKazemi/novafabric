---
section: Fixed
---

- **Redacting a run with many signed thinking blocks takes linear time (works today).** The scan at the end of a
  capture and `nova redact` put each signature back with a pass over the whole `model-calls.jsonl`, so a 1.6 MB file
  of short blocks took about 15 seconds of CPU; it now takes about 4. All signatures are put back in one pass. The
  result is unchanged. How long a redaction takes, by kind of run, is
  [measured](docs/benchmarks.md#redacting-a-run-of-tiny-values), and `scripts/bench_redact.py` repeats it.
