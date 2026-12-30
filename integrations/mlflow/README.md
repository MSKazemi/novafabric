# Check the MLflow functions on a real MLflow

**Status: experimental.** Run on 2026-12-30 against MLflow 3.19.0 on one Linux machine, with
NovaFabric installed from a built wheel: all 24 checks passed.

This folder holds a test, not an integration: installing NovaFabric does not install any of it.
To use the functions, read the [MLflow guide](../../docs/integrations/mlflow.md).

`live/check.py` captures synthetic runs while no server exists (no key, no paid model), starts
an MLflow tracking server, calls NovaFabric's functions and reads the results back through MLflow's
REST API. It prints `PASS` or `FAIL` per check and exits 0 only if every check passes:

- run lookup and linking: the two tags, a dry run, the same link again, another capsule, a changed tag
- publishing later: one finished run with only the documented tags; the same capsule again, two
  publishers at once and a lost answer all leave one run
- registered models: a version and an alias, a moved alias, a deleted version and a model made again,
  also from the same run; a reference recorded in an unsealed capsule, and a signed statement about a
  sealed one that names what the registry did not give (its completeness grade)
- run comparison: outcome, tool calls and model calls, with one trace in another experiment, and a
  trace whose spans are gone
- trace export: experiment, nesting, times, names, tokens and errors; the same trace sent again,
  also after a lost answer, is stored once; an experiment that does not exist
- feedback import: once, a correction, a withdrawal, no review text in the scores, a
  value edited in MLflow and a model judge's score, which is not imported
- the regression alarm fed from an MLflow evaluation: failures fire it, a run without a score stops a
  pass, and a scored run that was left out is counted
- score receipts of an MLflow evaluation with a deterministic scorer, and a score changed later
- the drift trigger over those receipts: quiet, triggered, nothing new, a score edited and a score
  deleted
- the prompt version a run loaded, recorded from the object MLflow returned: a moved alias, a chat
  prompt and a reference that names another version; no template in the capsule
- trace import: MLflow's own OTLP exporter to `nova serve`, with and without the GenAI attributes,
  with a wrong token, and the same request twice; the id that the capsule keeps opens the trace in MLflow
- MLflow issues made by hand, never by a detector: from an issue to its traces and on to the capsules.
  Two bugs, a wrong answer and a tool error that the agent ignored, are replayed with the old and the
  fixed code of the [trace-to-fix example](../../examples/mlflow-trace-to-fix/README.md); a trace known
  only from its import is refused; a trace without a captured run is named as such; the issues stay
  unchanged; with the server down the search is an error, not "no traces". The example's draft
  handoff for the first bug names the issue, trace and run of that server, and the digest the run
  is tagged with
- a run compared with the capsule of a program that runs no capture hook: no verdict on its counts
- a proof card logged on a run: read back, then its command run with the server stopped, on a copy of
  the capsule and without the signing key; an edited copy is refused
- a wrong password and a user without permission, on a second server with MLflow's basic login
- the server down, then back
- no prompt, completion, tool data, token, path or host name in any request to MLflow or in its
  store; no request to another host by NovaFabric's processes; no password in their output
- every sealed capsule unchanged, and verified with the server stopped

## Run it

Use a throwaway Linux machine with 3 GB of free disk, Python 3.12 or later and `python3-venv`. No
Docker. The least memory and CPU it needs were not measured. From a checkout of the repository:

```bash
python3 integrations/mlflow/live/check.py --work ~/nova-mlflow-live
```

`--nova-wheel FILE` tests that wheel instead of one built from the checkout. The network is needed
for the Python packages only.

## What it starts and what it leaves

NovaFabric, the pinned MLflow and its dependencies go into one virtual environment in the work
folder. The servers listen on free ports of loopback, keep their data in SQLite files in the work
folder, and use passwords made up for each run. After the installation, every process is given a proxy that
refuses all other hosts, so a program that honours the proxy variables reaches none; MLflow's
server does ask for one, a price list on GitHub, and works without it.

At the end, also after a failure, Ctrl-C or `kill`, it stops the servers. It leaves the work
folder; delete it when you are done.

## Run the offline demo from a wheel

`live/demo_from_wheel.py` needs no MLflow and starts no server. It installs only NovaFabric's wheel in
a new environment, copies the [offline demo](../../examples/mlflow-demo/README.md) out of the checkout
and runs it there, then runs every command of the demo's page as written. It prints how long each
step took and the machine, and exits 1 on any failure:

```bash
python3 integrations/mlflow/live/demo_from_wheel.py --work ~/nova-mlflow-demo-check
```

Last run on 2026-12-24 on an AWS c7i.8xlarge (32 CPUs, 62 GiB) with Python 3.12.3: the demo and the
six commands passed.

## Licences of what it downloads

NovaFabric does not contain or redistribute any of this. MLflow 3.19.0, `openai` and
`opentelemetry-exporter-otlp-proto-http` are Apache-2.0; MLflow's dependencies come under their
own licences.
