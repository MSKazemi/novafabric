---
section: Fixed
---

- **The input and output of a Langfuse SDK `tool` observation are no longer lost in the OTLP import**
  (experimental). The tool call record said nothing about them, at any capture level. They are now
  treated as the arguments and result of a tool call: the shape and a keyed digest by default, and the
  text only at `NOVA_CAPTURE_LEVEL=forensic` or `air_gapped`, where model messages were already kept.
  Capsules that were imported before do not change.
