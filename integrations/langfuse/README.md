# Check the trace export on a real Langfuse

**Status: experimental.** Tested once, on 2026-12-24: the first 15 checks passed
against a self-hosted Langfuse 4.104.0 on one Linux machine. The 16th, `prompt-link`, was added
after that and has not been run against a Langfuse server yet.

This folder holds a test, not an integration: installing NovaFabric does not install any of it.
To send your own runs, read the [Langfuse export guide](../../docs/integrations/langfuse.md).

`live/check.py` starts a self-hosted Langfuse, captures three synthetic runs (no key, no
paid model), exports them with NovaFabric's exporter and reads them back through Langfuse's
public API. It prints `PASS` or `FAIL` per check and exits 0 only if every check passes:

- the run and its model and tool calls, with their nesting, times, status, model names,
  token counts and metadata
- the cost, which Langfuse computes from the tokens; the exporter sends none
- no prompt, completion, tool argument, tool result or token, also for a run whose capsule
  holds them
- an export while Langfuse is down, then a second one: the run is there once
- an answer that is lost, so that the same request is sent twice: one trace
- the delivery receipts, and a wrong key
- the other direction (`prompt-link`): Langfuse's own SDK makes two generations linked to a prompt
  version, and the same export, imported by NovaFabric, states that prompt and version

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

## What it starts and what it leaves

It downloads Langfuse's own `docker-compose.yml`, pinned by commit and checked by SHA-256, and
pins every image by digest. The credentials are made up for each run. Only Langfuse's web port
is published, on a free port of loopback, and Langfuse's telemetry is off.

At the end, also after a failure, Ctrl-C or `kill`, it removes the containers, their network
and their volumes. After `kill -9` or a power cut, remove them yourself:

```bash
docker compose --project-name nova-langfuse-live down --volumes
```

It leaves the images and the work folder, which holds the capsules, the receipts, the logs and
the credentials of the Langfuse that no longer exists. Delete both when you are done.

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
