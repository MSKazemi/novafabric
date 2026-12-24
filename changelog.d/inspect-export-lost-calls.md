---
section: Fixed
---

- **An Inspect export counts the model calls capture lost** *(experimental)*. A run with one recorded
  and one lost call was exported with token usage `recorded`, and one with only a lost call as
  `no-model-calls`. Both are now `unknown`, also when `capture-health.json` is damaged or was removed
  ([mapping](docs/inspect-eval-logs.md#a-run-novafabric-captured-itself)).
