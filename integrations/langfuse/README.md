# Check the trace export on a real Langfuse

**Status: experimental.** Tested on 2026-12-30: all 24 checks passed against a self-hosted
Langfuse 4.104.0 on one Linux machine, with NovaFabric built from source. Langfuse Cloud was not
tried.

This folder holds a test, not an integration: installing NovaFabric does not install any of it.
To send your own runs, read the [Langfuse export guide](../../docs/integrations/langfuse.md).

`live/check.py` starts a self-hosted Langfuse, captures synthetic runs (no key, no
paid model), exports three of them with NovaFabric's exporter and reads them back through
Langfuse's public API. It prints `PASS` or `FAIL` per check and exits 0 only if every check passes:

- the run and its model and tool calls, with their nesting, times, status, model names,
  token counts and metadata
- the cost, which Langfuse computes from the tokens; the exporter sends none
- no prompt, completion, tool argument, tool result or token, also for a run whose capsule
  holds them
- an export while Langfuse is down, then a second one: the run is there once
- an answer that is lost, so that the same request is sent twice: one trace
- the delivery receipts, and a wrong key
- the answers (`answers`): bad requests, a wrong key and a wrong method get the status and text that our
  offline tests use. Those were written from Langfuse's source; a rate limit, a request that is too
  large and server errors are not tried here
- the other direction (`prompt-link`): Langfuse's own SDK makes two generations linked to a prompt
  version, and the same export, imported by NovaFabric, states that prompt and version
- the observations reader (`import`): the [experimental import](../../docs/integrations/langfuse-import.md)
  reads traces through the observations API, also one observation a page, and the capsules are
  compared with what the API lists. A read cut after one page is a partial run. A wrong key, an
  unknown trace and another project are refused, and nothing of the prompts and completions in the
  SDK's trace is kept
- scores (`scores`): numeric, categorical and boolean scores are made through Langfuse's public
  API, on a trace and on an observation, with and without a comment. One is changed and one
  deleted. The export is imported twice: every value and target is compared, no comment is kept,
  the second import adds nothing, and the sealed capsule does not change
- both tools on one run (`coexist`): see [below](#one-run-both-tools)
- two projects (`two-projects`): a key of another project is refused and not retried when the project
  id is the user name; the same run in both projects stays apart; a score file with the scores of
  both is refused until one project is named
- at once (`concurrent-export`): six runs sent at the same time, the first of them four times, arrive
  whole, once and apart
- fan-out (`fan-out`): a run of 1,000 model calls arrives whole, each call under the one root
- deletion (`deletion`): a trace deleted through Langfuse's API leaves the capsule as it was; sent
  again it is back, and removing the capsule does not remove it. Langfuse deletes in the background,
  so this check can take a quarter of an hour

What these and the offline tests cover, and what nothing covers, is listed in
[the test matrix](../../docs/integrations/langfuse-test-matrix.md).

The `scores` check leaves the export, unchanged, as `langfuse-scores.json` in the work folder. It
holds made-up content only; the check fails if a key, an address or a path is in it.

## Run it

Use a throwaway Linux machine with 4 CPUs, 16 GiB of memory (what Langfuse recommends for
its compose file; the script refuses less), 20 GB of free disk, Docker with Compose 2.24.4 or
later, Python 3.12 or later and `python3-venv`. From a checkout of the repository:

```bash
python3 integrations/langfuse/live/check.py --work ~/nova-langfuse-live
```

`--nova-wheel FILE` tests that wheel instead of one built from the checkout. The network is
needed for the Python packages, the compose file and about 1 GB of images.

If Langfuse does not start, the script stops and runs no check. The container logs are in
`langfuse.log` in the work folder.

## One run, both tools

[`live/coexist.py`](live/coexist.py) is a tiny agent traced by Langfuse's own Python SDK
(`@observe` and `langfuse.openai`). The check `coexist` runs it under `nova capture`, once as a
run that works and once as one with a failed model call and a failed tool call. NovaFabric and the
SDK are installed in one environment, and no connector is involved. For each run it asks that:

- Langfuse lists the model and tool calls that the capsule records, with the same model names,
  token counts and failures
- `nova verify`, `nova validate` and `nova replay --mode forensic` pass for the capsule
- neither Langfuse key is in the capsule
- **the two records do not point at each other**: Langfuse's trace id is nowhere in the capsule,
  and the capsule's run id is nowhere in Langfuse. To find one from the other, note both yourself

Then it runs the failing case once more with an address where no Langfuse answers: the run ends
with the same exit code, and the capsule holds the calls and verifies.
Langfuse's SDK retries before it gives up, so such a run ends a few seconds later.

What to know before you do this with real data:

- Langfuse's SDK sends the prompts, answers and arguments of what it observes to your Langfuse.
  NovaFabric does not change or stop that; its own rule that the *export* sends no content does not
  apply to another SDK.
- The one NovaFabric line in the agent is `record.tool`. Without it the capsule has the model
  calls and no record of a tool that is a plain Python function.
- Do not also export such a run to the same project: each call would appear twice.

Each passing run prints a `NOTE` line with the trace id, the run id and the address of the trace in
Langfuse's web page. The web page is there while the script runs; it is not opened or checked.
On 2026-12-30 the check printed this (the ids differ on every run):

```text
NOTE  coexist: ok: trace 9d1c5df9be2f20c7e3787e364176e4f4 has 3 observations; capsule 01MB2CKS4YFM47BRF9SMFFRDCQ verifies; view http://127.0.0.1:47471/project/nova-live-project/traces/9d1c5df9be2f20c7e3787e364176e4f4
NOTE  coexist: fail: trace dcbc65ee76ebfa2e78e897528370474d has 5 observations; capsule 01MB2CKXTNA7QF0H3RE3E885QQ verifies; view http://127.0.0.1:47471/project/nova-live-project/traces/dcbc65ee76ebfa2e78e897528370474d
```

## Measure the overhead

On the same kind of machine, with nothing else running on it:

```bash
python3 integrations/langfuse/live/overhead.py --work ~/nova-langfuse-overhead
```

It starts the same Langfuse and prints two tables, also written to `overhead.md` in the work folder:

- the export of one captured run with 10, 100 and 1,000 model calls, to a local receiver that answers
  at once and to Langfuse: size, time, processor time and peak memory
- a workload of 50 model calls run plain, with Langfuse's SDK, under `nova capture` and with both:
  time, processor time and the time of one call

Each number is the median of 9 runs with the lowest and highest, and the machine is named above the
tables. `--runs`, `--sizes` and `--calls` change the amounts.

Measured on 2026-12-24, on one machine: NovaFabric from source, before the release of v0.124.0 (the build
names itself 0.123.0, a version that was never published); Langfuse 4.104.0 on the same machine, its
Python SDK 5.3.0, openai 3.76.1; Intel Xeon Platinum 8488C, 32 CPUs, 62 GiB, Linux 7.0.0, Python 3.12.3.

| Workload of 50 calls | Wall time, s | CPU time, s | One call, ms |
| --- | --- | --- | --- |
| plain | 0.57 (0.56–0.58) | 0.55 (0.54–0.56) | 1.21 (1.09–1.29) |
| Langfuse SDK | 0.92 (0.91–0.93) | 0.88 (0.87–0.90) | 1.49 (1.33–1.53) |
| `nova capture` | 1.59 (1.59–1.61) | 1.47 (1.46–1.49) | 1.55 (1.52–1.60) |
| both | 1.85 (1.83–1.90) | 1.72 (1.69–1.74) | 1.84 (1.79–1.88) |

`nova capture` made this short run almost three times as long: 1.0 s more, against 0.35 s more with
Langfuse's SDK. Most of it is not in the calls. The median call takes 0.3 ms longer with either, so
most of that second is spent once per run, on starting up and on writing the capsule; the script does
not time those two apart. The model is a stand-in that answers in about a millisecond: a run with a real
model is longer, and the same second is a smaller share of it.

| Calls in the run | Receiver | Request, KiB | Build only, ms | Whole delivery, ms | CPU of the delivery, ms | Peak memory, MiB |
| --- | --- | --- | --- | --- | --- | --- |
| 10 | local | 9 | 6 (6–23) | 34 (33–34) | 21 (20–21) | 63 |
| 10 | Langfuse | 9 | 6 (6–23) | 46 (45–48) | 21 (21–21) | 63 |
| 100 | local | 87 | 20 (19–20) | 48 (47–48) | 34 (34–35) | 63 |
| 100 | Langfuse | 87 | 21 (20–31) | 63 (62–79) | 35 (35–52) | 63 |
| 1,000 | local | 863 | 149 (147–169) | 184 (182–205) | 171 (169–191) | 77 |
| 1,000 | Langfuse | 863 | 153 (152–192) | 220 (217–269) | 175 (173–222) | 77 |

The export is a call of yours after the run, so it adds nothing to the run itself. "Whole delivery" is
`deliver_capsule`: it reads the capsule, sends the request and writes the receipt. Over a network it
takes longer.

## What it starts and what it leaves

It downloads Langfuse's own `docker-compose.yml`, pinned by commit and checked by SHA-256, and
pins every image by digest. The credentials are made up for each run. Only Langfuse's web port
is published, on a free port of loopback, and Langfuse's telemetry is off.

At the end, also after a failure, Ctrl-C or `kill`, either script removes the containers, their network
and their volumes. After `kill -9` or a power cut, remove them yourself:

```bash
docker compose --project-name nova-langfuse-live down --volumes
```

It leaves the images and the work folder, which holds the capsules, the receipts, the logs and
the credentials of the Langfuse that no longer exists. Delete both when you are done.

## Run the offline demo from a wheel

`live/demo_from_wheel.py` needs no Docker, no Langfuse and no key. It installs only NovaFabric's wheel
in a new environment, copies the [offline demo](../../examples/langfuse-demo/README.md) out of the
checkout and runs it there, then runs every command of the demo's page as written. It prints `PASS` or
`FAIL` per check and exits 1 on any failure:

```bash
python3 integrations/langfuse/live/demo_from_wheel.py --work ~/nova-langfuse-demo-check
```

The network is needed for the Python packages only. The first run of the demo has none: it gets a
network namespace with only the loopback interface. On a machine that does not allow that, the script
prints `NOT CHECKED`, or fails with `--require-isolation`.

The demo's receiver is a stand-in, so this does not replace the live check above. On 2026-12-24 it
passed from a built wheel on one Linux machine, with the first run cut off from the network.

## Run it yourself, with the released wheel

A run by someone who did not write this is worth more than ours. It needs no model key and costs
nothing; the machine is the one described in [Run it](#run-it). The scripts and the demo come from
the release's tag, NovaFabric itself from the wheel on PyPI:

```bash
git clone --depth 1 --branch v0.129.0 https://github.com/MSKazemi/novafabric ~/novafabric-v0.129.0
python3 -m venv ~/nova-download
~/nova-download/bin/pip download --no-deps novafabric==0.129.0 --dest ~/nova-release
cd ~/novafabric-v0.129.0
python3 integrations/langfuse/live/check.py --work ~/nova-langfuse-live \
  --nova-wheel ~/nova-release/novafabric-0.129.0-py3-none-any.whl
python3 integrations/langfuse/live/demo_from_wheel.py --work ~/nova-langfuse-demo-check \
  --nova-wheel ~/nova-release/novafabric-0.129.0-py3-none-any.whl
```

The first script is the one that gives a real trace and a capsule: its `coexist` check prints a
`NOTE` line per run with the Langfuse trace id and the capsule's run id. The second one runs the
offline demo with no network, where the machine allows it (it prints `NOT CHECKED` where not).

To report it, open a [GitHub issue](https://github.com/MSKazemi/novafabric/issues) with the `PASS`,
`FAIL` and `NOTE` lines of both scripts, the operating system, processors and memory, the Docker and
Compose versions, and anything on this page that was wrong or unclear. A `FAIL` is as useful as a
`PASS`. Do not attach the work folder: it holds the made-up credentials.

To clean up, see [what it starts and what it leaves](#what-it-starts-and-what-it-leaves), then
delete `~/nova-langfuse-live`, `~/nova-langfuse-demo-check`, `~/nova-release`, `~/nova-download` and
`~/novafabric-v0.129.0`.

The recorded run of 2026-12-30 built NovaFabric from source. No run with the released wheel, and no
run by anyone outside the project, is recorded yet.

## Licences of what it downloads

NovaFabric does not contain or redistribute any of this. The script downloads it from its
publishers, to the machine you run it on.

| Image | Licence |
|---|---|
| `langfuse/langfuse`, `langfuse/langfuse-worker` 4.104.0 | MIT, except the `ee` folders, which have [their own licence](https://github.com/langfuse/langfuse/blob/v4.104.0/ee/LICENSE). No licence key is set. |
| `clickhouse/clickhouse-server` 26.3 | Apache-2.0 |
| `chainguard/minio` | AGPL-3.0 (MinIO) |
| `redis` 7 | RSALv2 or SSPLv1 from version 7.4; not an open-source licence |
| `postgres` 17 | PostgreSQL License |

The images also hold operating system packages under their own licences. The Python package
`openai` (Apache-2.0) goes into the script's own virtual environments, and `langfuse` (MIT) into
one of them.
