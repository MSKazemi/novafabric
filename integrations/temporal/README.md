# Record a history on a real Temporal server

**Status: experimental.** Run once, on 2026-12-24, with Temporal CLI 1.11.0 (server 1.33.0) and
Python SDK 1.38.0. What it recorded is in the repository, in `tests/fixtures/temporal/recorded/`: the
history, and a manifest with these versions and the history's digest. The tests in
`tests/cli/test_temporal_recorded_history.py` read it.

This folder holds a test tool, not an integration: installing NovaFabric does not install any of it.
To import your own history, read
[`nova capsule import-temporal`](../../docs/cli-reference.md#nova-capsule-import-temporal-source-experimental).

`live/record.py` starts Temporal's development server, runs a small workflow of made-up data on it
and exports its event history. One activity fails once and succeeds on its second attempt; another
fails for good. The script exits 0 only if the exported history says so.

## Run it

Use a throwaway Linux machine (x86_64 or aarch64) with Python 3.12 or later and `python3-venv`.
Docker is not needed. From a checkout of the repository:

```bash
python3 integrations/temporal/live/record.py
```

Everything is written to a new folder in `/tmp`, which the last line of the output names. To replace
the recording, copy `history.json` and `MANIFEST.json` from its `recorded` folder to
`tests/fixtures/temporal/recorded/`, unchanged: the manifest holds the digest of the history.

`--work FOLDER` names another new or empty folder. It must be yours and not writable by others,
because the script runs the programs it unpacks there. The same holds for its parent folders, which may
also belong to root; a sticky one, such as `/tmp`, may be writable by all. Keep it outside your home
folder: a failure's stack trace holds file paths, and the script refuses a history that names the machine
or the home folder.

## What it starts and what it leaves

The server listens on a free port of loopback, without its web interface and with its version check
off. It keeps its data in memory and is stopped at the end, also after a failure, Ctrl-C or `kill`.
The work folder stays, with the downloads and the server's log; delete it when you are done.

## Licences of what it downloads

NovaFabric does not contain or redistribute any of this. The script downloads it from its
publishers, to the machine you run it on.

| Software | Licence |
|---|---|
| Temporal CLI 1.11.0, which contains the server; checked by SHA-256 | MIT |
| Python package `temporalio` 1.38.0 | MIT |
| its requirements `nexus-rpc`, `protobuf`, `types-protobuf` and `typing-extensions` | MIT, BSD-3-Clause, Apache-2.0 and PSF-2.0 |
