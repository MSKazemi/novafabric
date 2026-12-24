# Inspect `.eval` logs (experimental)

[Inspect AI](https://inspect.aisi.org.uk) writes evaluation logs as `.eval` ZIP archives.
`novafabric.eval.inspect_eval_log` imports one into a Run Capsule and writes one from a capsule.

> **Status: experimental.** Library API only; there is no CLI command. The automated tests use
> synthetic archives. Import and export were also checked by hand with Inspect 0.3.297, using logs
> from its mock model, and its `read_eval_log` reads the exported archives. A separate [CI workflow](ci.md),
> `optional-integrations.yml`, holds a test that opens the export of a captured run with the reader of
> a pinned `inspect-ai`; it is not a required check. Exports have **not** been opened in Inspect's
> viewer. For JSON logs see `nova eval import-inspect` in the
> [CLI reference](cli-reference.md).

```python
from pathlib import Path

from novafabric.eval.inspect_eval_log import export_eval_archive, import_eval_archive

capsule = Path("my-capsule")
report = import_eval_archive(Path("log.eval"), capsule, include_content=True)
byte_identical = export_eval_archive(capsule, Path("roundtrip.eval"))
```

## What is imported

| Archive content | Default | `include_content=True` |
|---|---|---|
| Sample and aggregate scores | `scores.jsonl` | `scores.jsonl` |
| Every member's name, size and SHA-256 | ledger | ledger |
| Sample id, epoch, uuid, errored, scored | ledger | ledger |
| `results` block, other score and header fields | ledger, secrets masked | ledger, secrets masked |
| Inputs, targets, messages, events, outputs, attachments | **not copied**, named in the ledger | stored unchanged with the archive |

The ledger lists each member as `mapped`, `not-mapped` (kept only with `include_content=True`) or
`superseded` (a repeated name; the last one is used). `_journal/start.json` is `mapped` only when no
`header.json` exists, and the ledger records `complete: false` in that case.

Secret-scanner matches in sample ids, uuids, member names, field names, status, score and metric names
and score values are masked in the ledger and `scores.jsonl`, and in error messages. A masked sample id
gets a short suffix, and names that mask to the same string are numbered (`~2`), so samples and scores
stay distinct. Ids and member names are matched against prefixed secret formats only, so a hexadecimal
dataset id is kept.

The ledger is `extensions/org.inspect/eval-import.json`; the preserved archive is
`extensions/org.inspect/source.eval`. Only `include_content=True` is lossless.

The preserved archive holds full prompts and responses, and the capsule's redaction proof does not
cover it. The import is refused if the secret scanner matches anything in it. A pattern scanner
does not find personal or confidential data: review what you import.

Import **before** sealing: a sealed capsule is refused. So is a capsule that holds a symlink; nothing is
written. An Evidence Bundle built from the capsule
afterwards signs the ledger and the preserved archive with every other capsule file.

## Export

If the archive was preserved and `scores.jsonl` has not changed since the import, you get the
original bytes back. Otherwise the archive is synthesised from the scores and the import ledger:

- every sample in the ledger is written, including errored and unscored ones;
- the run status and the sample totals are those of the source log (an unfinished or unknown
  status is written as `started`);
- an errored sample carries a fixed notice instead of the error text;
- inputs, targets and messages are empty, and
  `eval.metadata["dev.novafabric.synthesised_from_scores"]` is set;
- the source log's token usage is not in it (`dev.novafabric.token_usage` is `not-exported`).

### A run NovaFabric captured itself

A capsule with no imported log is exported from its own run (experimental), here and by
`nova eval export-inspect`. The run is one sample, with the run id as its id:

| Inspect field | Source |
|---|---|
| `status` | `success`; `failure` → `error`; `aborted` → `cancelled`; `partial` → `started` |
| `eval.model` | the requested model; `novafabric/multiple` for several, `novafabric/unknown` for none |
| `model_usage` (log and sample) | tokens per model, summed over the run's model calls |
| `error` | the error's type and the exit code; the error text is not copied |
| `scores` | the run-level scores; a second score of one name is written as `name~2` |

A scored span is a further sample of its own, without usage.

**Unknown usage is never written as 0.** Inspect's usage record cannot say "not reported", so a model
with a call whose tokens are unknown has no `model_usage` entry. It is named with its call counts in
the sample's `metadata["dev.novafabric.unknown_usage"]`, and `eval.metadata["dev.novafabric.token_usage"]`
is `recorded`, `partly-unknown`, `unknown` or `no-model-calls`. If a call could not be read at all, or
`capture-health.json` says capture lost one, no model has an entry and the call is counted under
`novafabric/unknown`. If that report is damaged, or the manifest lists it and it is gone, usage is
`unknown` and the sample has `metadata["dev.novafabric.lost_model_calls"]: "unknown"`. A run that lost
nothing has no such report.

Inspect counts cached tokens beside the input. They are taken out of the input for OpenAI and Gemini
and are already beside it for Anthropic. For any other provider the input is passed on as reported and
no cache count is given.

## Versions and limits

Log format version 2 only; mapping version `1.0.0`. Archives are bounded (512 MiB on disk, 1 GiB
uncompressed, 256 MiB per member), and a member nested more than 512 levels is refused, as is
one of more than 16,000,000 JSON values (a list or object counts two, a comma or colon one).
Members must be stored, deflated or Zstandard-compressed; Zstandard needs Python 3.14, or
`pip install 'novafabric[ocs-compress]'`.

Foreign scores are not NovaFabric evaluations: importing and signing a log shows what the file
contained, not that the run happened as it describes.

Header configuration written by hand (`task_args`, `solver_args`, `model_args`,
`model_generate_config`, `metadata`, `scorers`) and a sample's `error`, `files`, `setup` and
`sandbox` are named in the ledger and not copied into it, in either mode. With
`include_content=True` they remain in the preserved archive.
