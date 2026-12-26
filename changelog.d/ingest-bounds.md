---
section: Fixed
---

- **Trace ingest has a span limit.** One export holds at most 100,000 spans (experimental). The
  OTLP traces route answers 400 and writes nothing, and the Python import raises
  `OTLPIngestError`; send larger exports in several batches, or pass `max_spans` in Python.
- **Trace ingest has an element limit.** One export holds at most 1,000,000 list items: resource
  and scope blocks, spans, attributes, events, links and array values (experimental). It is
  refused the same way; `max_elements` raises it in Python.
- **`POST /v0/capsules` requires a string `run_id`.** Any other type is answered 400.
- **The run list keeps a capsule whose manifest has a value it cannot index.** Such a run is now
  listed with status `unreadable` and no counts, and the server log names the field. The same
  holds for bytes (`!!binary`) and very long numbers, on every path that writes the run list; run
  pages and the EU AI Act export answer for such a run, and the export record names the field. A capsule
  holding a decimal number of more than 4,300 digits is still left out of the run list, and the server
  log says why.
