---
section: Added
---

- **Experimental: `record.external_prompt` records which MLflow prompt version a run loaded.** Pass the
  object `mlflow.genai.load_prompt` returned and the URI you asked for; the capsule keeps the name,
  version, alias and a SHA-256 of the template, never the template. It is what your application
  reported: no `mlflow` import, no connection and no later lookup. What cannot be bound is recorded as
  `unknown`, and `nova diff` compares these apart from local prompts of the same name. Checked against
  one real MLflow (3.19.0).
