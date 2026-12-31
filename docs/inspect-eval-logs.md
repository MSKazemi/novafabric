# Inspect `.eval` logs (experimental)

[Inspect AI](https://inspect.aisi.org.uk) writes evaluation logs as `.eval` ZIP archives.
`novafabric.eval.inspect_eval_log` imports one into a Run Capsule, and `nova eval export-inspect` or the
same library writes one from a capsule.

> **Status: experimental.** Export has a CLI command; import of `.eval` is library API only. The automated
> tests use synthetic archives. Import and export were also checked by hand with Inspect 0.3.298 and logs
> from its mock model: its `read_eval_log` reads the exported archives, and its log viewer
> (`inspect view`) opens them. A separate [CI workflow](ci.md), `optional-integrations.yml`, holds tests
> that open exports with the reader of a pinned `inspect-ai`; it is not a required check and does not
> start the viewer. For JSON logs see `nova eval import-inspect` in the [CLI reference](cli-reference.md).

```bash
# a name ending .eval writes an archive; any other name writes a JSON log
nova eval export-inspect ./my-capsule -o logs/run.eval
inspect view start --log-dir logs        # with Inspect installed
```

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

A scorer with several aggregate entries (a dict-valued scorer, or several epoch reducers) has them
named apart in `scores.jsonl` (`rubric[harmfulness]/accuracy`, `match[max]/accuracy`), and the export
writes each entry back under its own name, scorer and reducer. A sealed capsule takes no import record
(`nova eval import-inspect` writes only scores into one): its export names each entry by the score
name and has no reducer.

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

`nova eval export-inspect <capsule> -o <name>.eval` writes an archive. An `.eval` output that already
exists is left as it is and the command exits 2, so the log you imported is not replaced by a smaller one.
A capsule whose seal does not verify, a preserved archive that does not match its ledger and a damaged
import ledger are refused, and nothing is written. The archive is log format version 2.

If the archive was preserved and no score was added or changed since the import, you get the
original bytes back, **with its prompts and responses**, and the command says so. Otherwise the archive is
synthesised from the scores and the import ledger:

- every sample in the ledger is written, including errored and unscored ones;
- the run status and the sample totals are those of the source log (an unfinished or unknown
  status is written as `started`);
- an errored sample carries a fixed notice instead of the error text;
- inputs, targets and messages are empty, and
  `eval.metadata["dev.novafabric.synthesised_from_scores"]` is set;
- the source log's token usage and start and end times are not in it (`dev.novafabric.token_usage` is
  `not-exported`).

### What the export names as missing

Every synthesised log, `.eval` or JSON, lists in `eval.metadata["dev.novafabric.export_notes"]` what it
leaves out or does not know. The command prints the same lines on stderr:

| Not in the export, or not known | What the log holds instead |
|---|---|
| sample inputs, targets, messages, events, model outputs | empty `input` and `target` |
| scorer answers and explanations | none |
| error text | a fixed notice, or the error type and exit code of a captured run |
| token usage (imported log, or a model whose tokens are unknown) | no usage entry, never 0 |
| start and end times of an imported log | empty |
| model name | `novafabric/unknown` |
| evaluation task name | `novafabric/capsule` |
| creation time | the export time (Inspect requires one) |
| run status | `started`, never `success` |
| sample ids | numbers from 1 |

Aggregate metrics that NovaFabric computes over sample scores (`accuracy`, `mean`, `count`) are marked
`dev.novafabric.computed_by_export` and come after the metrics the source log stated. An import does not
read them back as scores. One whose name a source entry already holds is written as `<name>~computed`.

In the viewer (Inspect 0.3.298), a run without token usage shows **0** tokens and an imported log without
times shows its duration as `NaN`. Neither is a measured value. A log with categorical scores only and no
metrics of its own shows the `count` as its score.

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

Each sample score and capsule-level score carries
`metadata["dev.novafabric.source"]` (experimental). A score imported from another
tool, such as MLflow feedback, also carries `metadata["dev.novafabric.imported"]: true`: its source is
that tool's word, and `human` does not show that a person gave it. The export notes count the imported
human scores. An aggregate given back to the Inspect log it came from keeps its source entry as it was.
An aggregate the export computes over sample scores is marked as computed and carries neither the source
nor the imported mark, also when the scores under it were imported.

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
