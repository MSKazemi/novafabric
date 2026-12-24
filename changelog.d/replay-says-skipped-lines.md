---
section: Fixed
---

- **A mocked replay that left out unreadable record lines says so, and is never `faithful`.** A line of
  `model-calls.jsonl` or `tool-calls.jsonl` that is not a JSON record was only logged, so the replay of such a capsule
  could read `faithful`. The fidelity block of `replay_result.yaml` now has the check `recorded_calls_read`
  (experimental) with the file and the number of lines, `nova replay` prints it, and the verdict is `not_compared`, or
  `diverged` when something differs. `--require-faithful` then exits `4`.
- **The OTel GenAI span export says how many record lines it left out.** `nova capture --emit-otel-genai` prints the
  number, and the results of `export_capsule`, `export_to_mlflow` and `deliver_capsule` have it in `skipped_lines`.
