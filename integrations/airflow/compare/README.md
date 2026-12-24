# Airflow, OpenLineage and NovaFabric after the same incident

**Status: experimental. Not run yet: there is no result, and nothing here says who does
better.** The questions, the scoring and the expected losses below were written before the
first run, so that a result cannot shape them.

An agent task writes a wrong answer, fails and is retried. Somebody then asks what happened.
`run.py` causes that incident on a real Airflow 3.4.1, three times per arm, and asks each
arm's own stored data the same questions.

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

If a run does not show these, suspect the harness first.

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
the installation, the settings, the commands, and the lines a DAG author writes. The raw
samples are in `result.json`.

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

It writes `result.json` and `table.md` to the work folder. The exit status is 0 when every
round was measured, whoever does better, and 1 when one was not.

## Limits

- One machine, `airflow standalone`, a small synthetic program: no other executor, no load.
- The "agent" is a program that prints one tool call. No model is called, and the agent
  tracing and durable retries of Airflow's Common AI provider are not covered.
- Wall time only, no processor time. What a store leaks of a prompt or key is not measured.
- NovaFabric is tested without author code, the other two with and without it.
- Three rounds show whether an answer is stable. They give no confidence interval, and the
  p95 of so few samples is close to the slowest one.
- NovaFabric's authors chose the questions. Corrections to the others' set-up are welcome.
