---
section: Fixed
---

- **The system card no longer counts an unreadable line as a lineage edge.** `edge_count` counted every non-blank
  line of `lineage.jsonl`; a line that is not a JSON object now refuses the card, as it already did for
  `model-calls.jsonl`. An `eval_result.json` nested too deeply is refused by name instead of with a traceback.
