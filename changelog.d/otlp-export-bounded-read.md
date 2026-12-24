---
section: Fixed
---

- **The OTLP export of a capsule no longer reads its record streams whole into memory** (experimental).
  `export_capsule`, `export_to_mlflow` and `deliver_capsule` held every prompt, result and trace record before
  they counted the spans, about three times the size of the files. They now read a line at a time and keep only
  what a span needs: a 200 MiB `tool-calls.jsonl` took 597 MiB and now takes 3 MiB. `nova capture
  --emit-otel-genai` reads the same way. A line over 16 MiB is left out and counted in `skipped_lines`. A capsule
  over 10,000 spans is still refused, now as soon as the limit is passed, and so is one whose records need more
  than 128 MiB after that, which is about 290,000 plain `trace.jsonl` spans; the `OtlpExportError` says which
  limit it was and that nothing was exported. See
  [What leaves the machine](docs/integrations/langfuse.md#what-leaves-the-machine).
