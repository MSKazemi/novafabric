---
section: Changed
---
- **The OTLP log store has a total size.** It takes at most 100,000 stream files and 4 GiB
  together; records past that are reported as rejected in `partialSuccess` (experimental). A store already over 4 GiB rejects every record, and one over 100,000 files rejects the records of new streams.
