---
section: Fixed
---

- **The OTLP export of a capsule refuses a record stream it cannot read** (experimental). A `model-calls.jsonl`,
  `tool-calls.jsonl` or `trace.jsonl` that was a link, a special file or had no read permission was exported as if it
  were empty, with status `accepted`. `export_capsule`, `export_to_mlflow` and `deliver_capsule` now raise
  `OtlpExportError`, also for a read error in the middle of a stream, which ended `ExportQueue.drain()` for the other
  capsules. A stream over 16 MiB whose lines end in a bare carriage return is read line by line; it was left out as
  one line. See [What leaves the machine](docs/integrations/langfuse.md#what-leaves-the-machine).
