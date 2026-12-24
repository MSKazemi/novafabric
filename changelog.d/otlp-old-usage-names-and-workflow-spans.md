---
section: Fixed
---

- **The OTLP import counts tokens sent under the older names.** `gen_ai.usage.prompt_tokens` and
  `.completion_tokens`, which some instrumentations sent before they moved to `.input_tokens` and
  `.output_tokens`, now count as usage when the current names are absent; such calls showed no
  tokens. A reported total is kept in `nova.usage`. When both names are sent, the current one is
  the count and the other value stays under `otlp.unmapped`.
- **A workflow span is no longer imported as a model call.** An `invoke_workflow` span that also
  named a model became a call of its own, and its token counts were added to those of the calls
  inside it. It is now only counted as skipped. The user guide says what is not kept of it.
