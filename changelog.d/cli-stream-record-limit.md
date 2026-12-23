---
section: Fixed
---

- **A small capsule of very many tiny records no longer exhausts memory in `nova replay`, `nova diff`
  and `nova diagnose`.** A 40 MB `tool-calls.jsonl` of 5 million records needed more than 4 GB and
  ended in a `MemoryError` after about three minutes. A record file with more than 1,000,000 records
  is now refused whole, with a message that names it; nothing is read in part. To read a longer one,
  set `NOVAFABRIC_MAX_STREAM_RECORDS` on a machine with the memory for it.
