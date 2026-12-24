# Failing runs to regression datasets

**Status: experimental.** Python API only; there is no `nova` command for it.

When a reviewer confirms that a run failed, `promote_failure` turns the reviewer's minimal case
into one line of a local JSONL dataset, tied to the capsule it came from.

```python
from novafabric.eval.regression_bridge import ReviewedCase, promote_failure

result = promote_failure(
    "path/to/failing-capsule",
    ReviewedCase(
        input="What is two plus two?",   # written or redacted by the reviewer
        expected="4",
        reviewer="reviewer-1",
        data_license="CC0-1.0",
        rubric="exact match",
        group="incident-17",             # keeps one incident on one side of a split
        synthetic_or_redacted=True,
        pii_reviewed=True,
    ),
    "regressions.jsonl",
    holdout_paths=["holdout.jsonl"],
)
print(result.status, result.reasons)
```

The file is an ordinary experiment dataset: the existing experiment runner loads it as it is.
Each item's `metadata["novafabric.regression_case"]` holds the source capsule digest, seal
status, run id, reviewer, data license, rubric and group.

## What is excluded

An excluded case is returned with its reasons and nothing is written: `not_reviewed`,
`replay_unsupported`, `no_expected`, `answer_in_input`, `secret_detected`, `email_detected`,
`holdout_overlap`, `unchanged_captured_text`, `capture_not_checked`, `seal_invalid`,
`capsule_incomplete`, `capsule_unreadable`.

`unchanged_captured_text` means that the input is text the capsule holds, so it was neither
written nor redacted by the reviewer. If the captured text itself is fit to share, set
`captured_text_approved=True`: the comparison is skipped and the item's provenance records the
approval. `capture_not_checked` means that the comparison could not be made, for example because a
capsule file is larger than 64 MiB or holds JSON text nested inside JSON text more than 4 levels deep.

## Limits

- No text is copied from the capsule. The reviewer writes the case.
- The secret and e-mail checks are pattern matches. Only `reviewer` may be an address. They do not find names, addresses or other
  personal data, so the reviewer's review is what makes a case safe.
- The comparison with the capsule ignores case and spacing. An input shorter than 40 characters
  must equal a whole captured string; a longer one is also found inside a longer text. An input
  that adds to or changes the captured text is not detected, nor is text that the capsule holds
  only as a digest. `expected` is not compared.
- Holdout overlap means the same input (ignoring case and spacing), or the same `group`,
  `trace_id`, run id or capsule digest. Paraphrases from another run are not detected.
- `answer_in_input` is a whole-word match, so a short expected value such as `4` or `yes` is
  excluded whenever the input uses that word.
- A command that uses the `{expected}` placeholder gives the target the answer; a score from such
  a run says nothing about capability. To see this on your dataset, run a command that only echoes
  its argument twice, once with `{input}` and once with `{expected}`: the second scores 100%.
  NovaFabric does not detect or reject answer-fed commands.
- One writer per dataset file.
- Nothing is uploaded to MLflow, Hugging Face or anywhere else.
