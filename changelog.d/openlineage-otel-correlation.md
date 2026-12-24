---
section: Fixed
---

- **`nova lineage emit-openlineage --otel-correlation` attaches its facet** (experimental). It
  read `trace_id` and `span_id` from the manifest, which `nova capture` does not write, so the
  facet was silently missing. It now names the `invoke_agent` span that
  `nova capture --emit-otel-genai` writes for the run; ids recorded in a capsule still win.
