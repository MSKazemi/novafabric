---
section: Fixed
---

- **The EU AI Act log export no longer counts an unreadable `model-calls.jsonl` as an
  `output_record`** (works today). At least one line must be a JSON object; a line over the
  read limits is named under `not_examined`.
- **Safety-case Markdown keeps case text from adding headings, rows or HTML** (works
  today), in the `markdown`, `annex-iv` and `nist-rmf` formats. `json` is unchanged.
