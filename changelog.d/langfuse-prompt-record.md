---
section: Added
---

- **A capsule can record the Langfuse prompt a run loaded (experimental).**
  `record.external_prompt` now also takes a Langfuse prompt object, named as
  `langfuse-prompt:<name>@<label-or-version>`. It records the version, a SHA-256 of the text, the
  label asked for and whether the SDK handed out its fallback. The text is not stored.
  `record.skill(..., prompt=)` compares a skill file with such a prompt, or with an MLflow one.
