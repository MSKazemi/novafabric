---
section: Added
---

- **`scripts/otlp_seeded_corpus.py` runs damaged and hostile OTLP exports against the importer** (experimental).
  Each case in `tests/fixtures/otlp_seeded_faults/manifest.json` has a verdict written by hand. The script runs
  offline and prints the versions, input and output hashes, limits, failures and known limits, and `NOT_RUN`
  with the reason for a producer without a recorded export.
