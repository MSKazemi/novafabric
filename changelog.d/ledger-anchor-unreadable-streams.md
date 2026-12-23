---
section: Fixed
---

- **`nova evidence attest-replay --anchor` and `nova ledger anchor` report a stream they cannot
  chain.** A `*.jsonl` that is a directory or cannot be read, or a chain file left from a stream that
  is gone, is now refused with the cause, before any line is appended. It could end in a traceback
  after the line was written.
