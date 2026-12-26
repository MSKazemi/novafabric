---
section: Fixed
---

- **Experimental OTLP trace export: a span without a time is now reported.** A start or end time
  that was missing or unreadable was left out of the span while the export could still say
  `accepted`, with nothing to show it. The result of `export_capsule`, `export_to_mlflow` and the
  delivery queue now counts such spans in `untimed_spans`. A time before 1970 or after 2554, which
  OTLP cannot carry, is left out the same way instead of being sent. Fixture-tested only.
