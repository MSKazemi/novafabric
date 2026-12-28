---
section: Fixed
---

- **The signed system card includes the run's scores.** It read only `eval_result.json`, so a
  score recorded with `nova score submit` and the other score writers was left out and the card
  said `"evaluation": null`. The card now has an additional `scores` field, built from the
  capsule's `scores.jsonl` and the score store, with withdrawn and superseded records left out
  and each record marked with what covers it (`sealed`, `listed_digest`, `digest_mismatch` or
  `not_covered`). `evaluation` is unchanged. A score log that holds an invalid record now stops
  the export. Cards signed earlier still verify; they have no `scores` field, which does not
  mean that their run had no score.
