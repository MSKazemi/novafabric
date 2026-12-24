---
section: Fixed
---

- **One bad message no longer stalls or aborts event ingestion** (experimental). A deeply
  nested JSON message made the NATS consumer leave its whole batch unsettled; it is now
  dead-lettered on its own. `collector rebuild` no longer stops on a payload that is too deeply
  nested, is not valid UTF-8 or has an unpaired surrogate in `run_id`; such a payload is kept in
  the `_unattributed` partition.
- **CloudEvents round-trip keeps the producer's context attributes.** `from_cloudevents()`
  followed by `to_cloudevents()` (Python) no longer drops `subject`, or replaces a foreign
  `dataschema` or `datacontenttype` with NovaFabric's own.
