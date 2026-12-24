---
section: Fixed
---

- **An Inspect export of a captured run states its outcome, model and token usage** *(experimental)*.
  `nova eval export-inspect` and the `.eval` export wrote a failed run as `success`, with model
  `novafabric/unknown`, no token usage and no sample unless a span was scored. The run is now one
  sample. Token usage a provider did not report is named as unknown, never written as 0
  ([mapping](docs/inspect-eval-logs.md#a-run-novafabric-captured-itself)).
- **Two scores of one name on one subject are both exported to Inspect.** The second replaced the
  first; it is now written as `name~2`.
- **The JSON Inspect export has the fields Inspect requires.** Samples lacked `input` and `target`,
  the header lacked `config` and could have an empty `created`, and a categorical run-level score was
  written as a metric, which must be a number.
