---
section: Fixed
---

- **A mocked replay that left out unreadable record lines says so, and is never `faithful`.** A line of
  `model-calls.jsonl` or `tool-calls.jsonl` that is not a JSON record was only logged, so the replay of such a capsule
  could read `faithful`. The fidelity block of `replay_result.yaml` now has the check `recorded_calls_read`
  (experimental) with the file and the number of lines, `nova replay` prints it, and the verdict is `not_compared`, or
  `diverged` when something differs. `--require-faithful` then exits `4`.
- **`nova replay --mode exact` is not eligible when a recorded call line cannot be read.** The reason names the file and
  the number of lines; before, `exact` could say eligible while such a line was only logged. The MCP tool
  `replay_support` gives the same answer (blocker `call_lines_not_read`). `forensic`, `semantic` and `intervention`
  still run and name the lines in `env_warnings`. A `model-calls.jsonl` line that is JSON but not an object made
  `exact`, `semantic` and `intervention` stop with a traceback; it is now counted as a line that cannot be read.
- **The OTel GenAI span export says how many record lines it left out.** `nova capture --emit-otel-genai` prints the
  number, and the results of `export_capsule`, `export_to_mlflow` and `deliver_capsule` have it in `skipped_lines`.
