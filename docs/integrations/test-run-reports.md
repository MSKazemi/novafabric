# Test-run capsules from promptfoo and garak

**Status: experimental.** Python API only; there is no `nova` command for it yet.

NovaFabric reads a result file that promptfoo or garak has already written and
stores a test-run record in a new run capsule. It never runs either tool, calls a
model or uses the network.

```python
from pathlib import Path

from novafabric.eval.tool_report import (
    parse_garak,
    parse_promptfoo,
    write_test_run_capsule,
)

report = parse_promptfoo("results.json")  # or parse_garak("run.report.jsonl")
capsule_dir, result = write_test_run_capsule(report, Path("runs"))
print(capsule_dir, result.sealed)
```

The capsule is **signed only when NovaSeal is configured**
([configuration](../novaseal-configuration.md)). When `result.sealed` is
`False`, the capsule has digests but no signature. An evidence bundle exported
from the capsule carries the record with the rest of the capsule.

## Capture profile

The record is `extensions/io.novafabric.test_run/report.json`.

| Field | promptfoo | garak |
|---|---|---|
| Input file | `promptfoo eval --output results.json` (results version 3) | `<prefix>.report.jsonl` |
| Tool version | `metadata.promptfooVersion`; `null` if absent | `init.garak_version` |
| Configuration digest | SHA-256 of the `config` object | SHA-256 of the `run.*` and `plugins.*` setup keys |
| One case | one result row | one attempt (`uuid`) |
| Target | `provider.id` | `plugins.target_type`, `plugins.target_name` |
| Verdict | `success`; `failureReason` 2 is `error` | `failed` if any detector score is at or above `run.eval_threshold` |
| Refused when | row count differs from `results.stats` | no `completion` record, or attempt scores do not add up to the `eval` records |

Outcomes are `passed`, `failed`, `error`, `unscored` and `incomplete`; the record
counts each, so no case drops out of the denominator.

The digest is taken over the configuration **as the report states it**. Both
tools may redact or omit settings, and two runs that differ only in an omitted
setting have the same digest.

## Verified and claimed

| NovaFabric computes | The tool claims (copied) | Nobody checks |
|---|---|---|
| Report SHA-256 and size | Tool name and version | That the tool ran |
| Configuration digest | Case identifiers, verdicts, scores | Which system was tested |
| Case counts, checked against the tool's totals | Timestamps | That the report was not edited before import |

The consistency checks catch a truncated or carelessly edited report. They do
not catch someone who changes the rows and the totals together.

## What is not stored

Prompts, outputs, attack strings, test variables, grader reasons and error text
are not copied, and the report file itself is not copied. Keep the original file
if you need to show it later; `source_sha256` identifies it. Case identifiers,
target names and probe and detector names are stored as written.

Having this record does not by itself satisfy any law or certification scheme.
It is a dated record of what a testing tool reported.

## Not covered

PyRIT, COMPL-AI and Giskard are **planned**. promptfoo results version 2 and
garak's `hitlog.jsonl` are not read.
