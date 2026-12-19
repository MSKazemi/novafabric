---
section: Fixed
---
- `nova eval score add` and `nova eval import-inspect` no longer add files to a sealed capsule.
  `score add` refuses a `--scores-file` or `--capsule` path inside one (the capsule itself and its
  own `scores.jsonl` still go to the score store). `import-inspect` puts the scores in the score
  store and does not write the import record or dataset facet, which it says.
