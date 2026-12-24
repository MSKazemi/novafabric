---
section: Added
---

- **Experimental: the promotion dossier shows tool and lineage records** (Python only). It reads the
  recorded schema verdict of each tool call, tool permission decisions, and the declared inputs compared
  with a lineage store. These signals and the evaluation count passed, failed, unevaluable and missing
  separately. Prompt and model lineage and tool behaviour rules stay in `not_assessed`, because those
  records cannot show that they are complete.
