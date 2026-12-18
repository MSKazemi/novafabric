---
section: Fixed
---

- **Evidence the seal does not cover** (works today). `nova assure` no longer reports PASS on a file
  added or changed after sealing: the check reports SKIP, insufficient evidence. A
  `redaction-proof.json` the seal does not cover is not counted elsewhere either: the trust radar
  scores it as unusable, `nova scan-secrets --fail-on` exits non-zero, the EU AI Act export says
  `not_covered_by_seal`, and `nova export-evidence` and `nova export-blob` refuse the capsule unless
  `--allow-unsafe-skips` is given.
  A broken seal covers nothing: `nova export-blob` now refuses a capsule whose seal fails
  verification (exit 2), with or without the flag. Replay does not compare streams on a proof the
  seal does not cover, and the dashboard's proof and redaction views say so. A capsule sealed
  before per-file digests now gets SKIP, not PASS, from every `nova assure` check that reads a file
  other than `capsule.yaml` (of LLM02, LLM03, LLM04, LLM05, LLM07, LLM08 and LLM09, those whose
  file the capsule holds). This coverage check compares file digests; it is not signature
  verification. Only `nova verify` with trust anchors proves who sealed a capsule.
