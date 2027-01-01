# Airflow, OpenLineage and NovaFabric after the same incident

**Status: experimental. Run once, on 2026-12-24.** The questions, the scoring and the expected
losses below were written before that run, so that a result cannot shape them.

An agent task writes a wrong answer, fails and is retried. Somebody then asks what happened.
`run.py` causes that incident on a real Airflow 3.4.1, three times per arm, and asks each
arm's own stored data the same questions.

## Result of 2026-12-24

**By the rule set before the run, NovaFabric loses the comparison as a whole**, unless somebody
has to check the record without trusting whoever keeps it. OpenLineage with 19 lines of the
author's code answered more cases than NovaFabric alone, and as many as NovaFabric beside
Airflow, in about a seventh of the time per task and without a wrong answer.

| Store | Correct | Wrong | No answer | Median task time |
|---|---|---|---|---|
| `openlineage+code`, alone or beside Airflow | 15 of 19 | 0 | 4 | 0.133 s |
| `novafabric & airflow` | 15 of 19 | **1** | 3 | 0.960 s |
| `airflow+code` | 13 of 19 | 2 | 4 | 0.098 s |
| `novafabric` | 12 of 19 | **1** | 6 | 0.960 s |
| `openlineage & airflow` | 8 of 19 | 0 | 11 | 0.133 s |
| `openlineage` | 7 of 19 | 0 | 12 | 0.133 s |
| `airflow` | 6 of 19 | 2 | 11 | 0.113 s |

**Only NovaFabric answered "altered later":** right in 3 of 4 cases, from the exported files, a
CA certificate and `nova verify`. It noticed the edited failure and the record sealed with
another key, and called the untouched store untouched.

**It got the fourth case wrong.** Two tries were swapped, and NovaFabric said "not altered" in
every round. That is worse than no answer. This page predicted it before the run (below). A
sealed capsule does not say which try it belongs to; only its unsigned receipt does.

**Airflow plus 11 lines of code answers these just as well or better.** If they are all you
need, you do not need NovaFabric:

- which try wrote a file, also a file written by a shell and one nobody wrote, where NovaFabric
  has no answer
- why the first try failed: plain Airflow has that with no code at all
- what the retry changed, also in its input, which NovaFabric does not record
- which record was lost, as long as Airflow's own rows are there. With the rows of the last try
  or of a mapped index removed too, both Airflow stores said wrongly that nothing was lost

NovaFabric alone cannot say that nothing was lost, or that the last try or a mapped index is
missing: it has no list of tries. Beside Airflow it answered all six cases.

**What it costs.** NovaFabric took 0.96 s for a task that takes 0.11 s in plain Airflow, so about
0.85 s more for every try. It installed 39 packages and 114 MB (OpenLineage: 4 and 10 MB; Airflow
with code: none) and stored 21 kB per try. Checking one capsule offline took 0.321 s (median of
60 checks).

Every round gave the same answers. The median task time of a round lay between 0.958 and
0.961 s for NovaFabric, 0.112 and 0.113 s for Airflow, and 0.131 and 0.133 s for OpenLineage.

### The measured tables

As `run.py` wrote them. There were three rounds, so "3 correct" means correct each time.

| Question | Case | airflow | airflow+code | openlineage | openlineage+code | novafabric | openlineage & airflow | openlineage+code & airflow | novafabric & airflow |
|---|---|---|---|---|---|---|---|---|---|
| origin | failed try | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct |
| origin | last try | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct |
| origin | written by a shell | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 no answer | 3 no answer | 3 correct | 3 no answer |
| origin | mapped task | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct |
| origin | written by nobody | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 no answer | 3 no answer | 3 correct | 3 no answer |
| reason | failed try | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct |
| retry changed | exit_codes | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct |
| retry changed | output | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct |
| retry changed | input | 3 no answer | 3 correct | 3 no answer | 3 correct | 3 no answer | 3 no answer | 3 correct | 3 no answer |
| lost | nothing lost | 3 correct | 3 correct | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct | 3 correct |
| lost | end of try 1 | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct |
| lost | end of try 2 | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct |
| lost | all of try 1 | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct | 3 correct |
| lost | all of try 2 | 3 wrong | 3 wrong | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct | 3 correct |
| lost | all of one index | 3 wrong | 3 wrong | 3 correct | 3 correct | 3 no answer | 3 correct | 3 correct | 3 correct |
| altered later | untouched | 3 no answer | 3 no answer | 3 no answer | 3 no answer | 3 correct | 3 no answer | 3 no answer | 3 correct |
| altered later | outcome edited | 3 no answer | 3 no answer | 3 no answer | 3 no answer | 3 correct | 3 no answer | 3 no answer | 3 correct |
| altered later | tries swapped | 3 no answer | 3 no answer | 3 no answer | 3 no answer | 3 wrong | 3 no answer | 3 no answer | 3 wrong |
| altered later | replaced by another key's | 3 no answer | 3 no answer | 3 no answer | 3 no answer | 3 correct | 3 no answer | 3 no answer | 3 correct |

| Cost | airflow | airflow+code | openlineage | openlineage+code | novafabric |
|---|---|---|---|---|---|
| samples | 30 | 30 | 30 | 30 | 30 |
| task_p50_s | 0.113 | 0.098 | 0.133 | 0.133 | 0.960 |
| task_p95_s | 0.117 | 0.101 | 0.137 | 0.136 | 0.971 |
| own_bytes_per_attempt | 0 | 0 | 15334 | 20188 | 20782 |
| task_log_bytes_per_attempt | 5392 | 3349 | 8372 | 7576 | 3236 |
| extra_packages | 0 | 0 | 4 | 4 | 39 |
| extra_install_bytes | 0 | 0 | 10177630 | 10177630 | 114302648 |
| extra_install_s | 0 | 0 | 3.1 | 3.1 | 12.3 |
| settings | 0 | 0 | 3 | 3 | 0 |
| commands | 0 | 0 | 1 | 1 | 3 |
| dag_lines | 0 | 11 | 0 | 19 | 4 |

### What was measured

- Commit `2ca3a506a4b`, built from source. It calls itself 0.123.0, a version that was never
  published.
- Airflow 3.4.1, Task SDK 1.4.1, OpenLineage provider 2.21.2 and client 1.55.0, Python 3.12.3.
- One AWS virtual machine: x86_64, 32 processors, 66 GB of memory, Linux 7.0.0-1021-aws.
- 3 rounds, 10 cost samples per round and store, 20 s between the tries, 591 s in all.
- The exported stores of this run were not kept, so nobody can score it again from the records.

### Changed since

- **Swapped tries should now be noticed**, by the start time in each sealed capsule: a later try
  must have started later. The completeness gate then answers `UNKNOWN`, and this harness
  "altered". The measured version did not have this. The tables above stay as they were measured,
  and the next run will be shown beside them.
- **Still not noticed:** a capsule filed under another task or map index. That needs the try
  inside the sealed capsule, which is a change of its format. A worker's wrong clock can hide a
  swap, or look like one.
- `run.py` now also writes the commit, the offline check time, the spread of the rounds, and an
  archive of the stores.
- It now also measures processor time, and gives each median a 95 % interval. Neither was in the
  run of 2026-12-24.

## The arms

| Store | What it is |
|---|---|
| `airflow` | the REST API's task tries and event log, and the task logs; plain `BashOperator` |
| `airflow+code` | the same, and the DAG author logs the digests and the exit status |
| `openlineage` | the events of the OpenLineage provider, written by its file transport |
| `openlineage+code` | the same, and the author emits datasets with their versions |
| `novafabric` | the capsules and receipts of `NovaCaptureOperator` |
| `… & airflow` | the store beside Airflow's own data, which every deployment has |

Each arm has its own Airflow, home and database. The arms change places from round to round.

## The questions

The program itself appends what really happened to a file that no arm reads. An answer is
**correct** if it equals that truth, **wrong** if it differs, and **no answer** if the store
does not say. The same functions in `score.py` answer for every store; nobody judges a text.

| Question | Asked as | Correct is |
|---|---|---|
| origin | the SHA-256 of an output: which try wrote it? For the failed try, the last try, a file written by a shell, a mapped task, and a file nobody wrote | exactly that try, or "none" |
| lost | after a record was cut or removed: which try has no complete record? Also with nothing lost | exactly the missing try, or "none" |
| reason | the program's own error line of the failed try | the same text |
| retry changed | exit status, output and input of try 1 against try 2 | each part alone |
| altered later | was the exported store changed? Untouched, a failure edited to a success, two tries swapped, a record replaced by one sealed with another key | yes or no |

- "None was lost" counts only if the store holds a list of tries apart from the records.
- "Nobody wrote it" counts only if the store knows every output of every try.
- The damage is done to copies of the exported stores, by somebody who knows the format.
- For `altered later`, Airflow and OpenLineage are scored "no answer": we know of no
  signature or digest over their own records. If there is one, tell us and it will be used.

## Where NovaFabric should lose

This list was written before the first run, which showed every point of it. If a run does not show
these, suspect the harness first. Only the swapped tries should now be noticed, see
[Changed since](#changed-since).

- **A file written by a shell:** the capsule records the writes of Python programs only.
- **What the retry read:** a capsule does not record the digest of an input file.
- **Nothing lost, or the last try lost, without Airflow:** receipts hold no list of tries.
- **Two tries swapped:** a receipt is not signed. The capsules still verify, so the answer
  "not altered" is wrong, which is worse than no answer.
- **Cost:** an extra process, environment, capsule and signature for each try.
- **The reason of the failure:** Airflow's own log has it with no set-up at all.

NovaFabric loses the comparison as a whole if `airflow+code` or `openlineage+code` answers as
many cases for less, and nobody needs to check the record without trusting its keeper.

## The cost

Measured per store: the wall time of a task (Airflow's own `duration`, p50 and p95 by nearest
rank), the bytes of the store and of the task log per try, the time, bytes and packages of
the installation, the settings, the commands, and the lines a DAG author writes. For NovaFabric
also the time of one `nova verify` of one capsule. The raw samples are in `result.json`.

Each median has a 95 % interval taken from two of the samples (order statistics, no assumed
distribution), over the samples of all rounds. It treats the samples as independent, which runs on
one machine are only roughly, so read it as a lower estimate of the spread. With fewer than six
samples no such interval exists and the cell says `none`.

**Processor time** (user and system) is measured apart from Airflow, after it is stopped: the same
program alone and under `nova capture`, alternating, and one `nova verify` per capsule, as many
times as `--samples`, in each round of the `novafabric` arm. The table gives its median, the
interval and the p95 by nearest rank. It counts the process and the ones it waited for. It is not the processor time of an Airflow task: what Airflow's own processes use, and
what the OpenLineage listener adds inside them, is not measured.

## Settings and their sources

Each of the others runs with its documented, recommended configuration.

| What | Why | Source |
|---|---|---|
| `pip install apache-airflow-providers-openlineage` | the version in Airflow's own constraints file | [quickstart](https://airflow.apache.org/docs/apache-airflow-providers-openlineage/2.21.2/guides/structure.html) |
| `[openlineage] transport` | set in the Airflow configuration, the recommended method; `file` with `append` needs no server | [provider](https://airflow.apache.org/docs/apache-airflow-providers-openlineage/2.21.2/configurations-ref.html), [client](https://openlineage.io/docs/client/python/configuration) |
| `[openlineage] namespace` | one name for the deployment | [provider](https://airflow.apache.org/docs/apache-airflow-providers-openlineage/2.21.2/configurations-ref.html) |
| `[openlineage] emission_policy` | full task information, in place of the deprecated option | [emission policy](https://airflow.apache.org/docs/apache-airflow-providers-openlineage/2.21.2/emission_policy.html) |
| `pip install novafabric (its own environment)` | the wheel under test | [provider README](../README.md) |
| `pip install ./integrations/airflow` | the operators | [provider README](../README.md) |
| `nova seal init` | the signing key | [provider README](../README.md) |

The author's code uses documented means only:
[task logs](https://airflow.apache.org/docs/apache-airflow/3.4.1/administration-and-deployment/logging-monitoring/logging-tasks.html),
`emit_dataset_lineage` and the
[dataset version facet](https://openlineage.io/docs/spec/facets/dataset-facets/version_facet).
Asset events were not used: Airflow records their `extra` only for a try that succeeded.

The client's documentation calls the file transport "Designed mainly for integration testing".
It stores the same events a server would get. A server's own list, checks and cost are not
measured.

## Run it

Use a throwaway machine with Python 3.12 or later: Airflow listens on the loopback interface,
open to every local user. The network is needed for the installation only.

```bash
python3 integrations/airflow/compare/run.py --work ~/nova-airflow-compare
```

It writes `result.json`, `table.md` and `stores.tar.gz` to the work folder. The archive holds
what every arm stored and what really happened, and no key; keep it with the other two. The exit
status is 0 when every round was measured, whoever does better, and 1 when one was not.

## Limits

- One machine, `airflow standalone`, a small synthetic program: no other executor, no load.
- The "agent" is a program that prints one tool call. No model is called, and the agent
  tracing and durable retries of Airflow's Common AI provider are not covered.
- Replay is not measured for any store. The program calls no model, so no recorded answer could
  be served: `nova replay` is not run, and no result here says what it can repeat.
- Processor time only of the program and of NovaFabric's two commands, not of Airflow's tasks.
  What a store leaks of a prompt or key is not measured.
- NovaFabric is tested without author code, the other two with and without it.
- What happens when capture itself fails is not measured (NovaFabric lets the task go on).
- Three rounds show whether an answer is stable. The interval of a median pools the samples of the
  rounds; the lowest and highest median of a round show how far the rounds differ. The p95 of so
  few samples is close to the slowest one.
- NovaFabric's authors chose the questions. Corrections to the others' set-up are welcome.
