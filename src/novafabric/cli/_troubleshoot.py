"""``nova doctor --troubleshoot``: what is known, what is not, and the next step.

Offline and read-only. The only connections are a loopback request to the default
``nova serve`` address and whatever the configured storage backend needs. Every
line is fixed text: no path, host, token, environment value or driver error is
repeated, so the report can be pasted into a ticket.
"""

from __future__ import annotations

import http.client
import json
import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from novafabric.cli._extras import declared_extras, missing_requirements

#: ``nova serve``'s default ``--host`` and ``--port``.
SERVE_HOST = "127.0.0.1"
SERVE_PORT = 4321

_PROBE_TIMEOUT_S = 2.0
_PROBE_MAX_BYTES = 4096


class State(Enum):
    """``ABSENT`` is something not set up or not running: not a fault by itself."""

    OK = "OK"
    FAILED = "FAILED"
    ABSENT = "ABSENT"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class Finding:
    topic: str
    state: State
    known: str
    next_step: str = ""


def check_storage() -> Finding:
    try:
        from novafabric.storage import get_backend

        info = get_backend().info()
    except Exception:  # noqa: BLE001 — the message can name a host or a path
        return Finding(
            "storage",
            State.FAILED,
            "The configured storage backend could not be opened.",
            "nova doctor --check-storage prints the error; read it before you share it.",
        )
    if info.db_exists is False:
        return Finding(
            "storage", State.ABSENT, "No database yet. It is created on first use."
        )
    if info.migration_pending is True:
        return Finding(
            "storage",
            State.FAILED,
            "The database has a pending migration.",
            "nova doctor --check-storage names the upgrade command.",
        )
    return Finding("storage", State.OK, "The storage backend opens.")


def check_serve_extra() -> Finding:
    if "serve" not in declared_extras():
        return Finding(
            "serve extra",
            State.UNKNOWN,
            "The installed metadata does not declare it (source checkout?).",
        )
    if missing_requirements("serve"):
        return Finding(
            "serve extra",
            State.ABSENT,
            "Not installed, so the dashboard server cannot start.",
            "nova doctor --check-extras prints the install command.",
        )
    return Finding("serve extra", State.OK, "Installed.")


def check_server(port: int = SERVE_PORT) -> Finding:
    """Ask ``/api/health`` on the loopback address. No proxy, no token."""
    topic = "dashboard server"
    where = f"{SERVE_HOST}:{port}"
    other_port = "If you started it on another port, this says nothing about it."
    connection = http.client.HTTPConnection(SERVE_HOST, port, timeout=_PROBE_TIMEOUT_S)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        body = response.read(_PROBE_MAX_BYTES)
        status = response.status
    except ConnectionRefusedError:
        return Finding(
            topic,
            State.ABSENT,
            f"Nothing is listening on {where}. {other_port}",
            "To use the dashboard: nova serve --experimental",
        )
    except (OSError, http.client.HTTPException):
        return Finding(
            topic,
            State.UNKNOWN,
            f"{where} did not give a readable answer.",
            "Check the terminal where nova serve runs.",
        )
    finally:
        connection.close()
    try:
        answer = json.loads(body)
    except (ValueError, RecursionError):
        answer = None
    if status == 200 and isinstance(answer, dict) and answer.get("ok") is True:
        return Finding(topic, State.OK, f"It answers on {where}.")
    return Finding(
        topic,
        State.UNKNOWN,
        f"Something answers on {where} with HTTP {status}, not a healthy nova serve.",
        "Check which program holds the port.",
    )


def check_seal_config() -> Finding:
    from novafabric._paths import nova_home
    from novafabric.trust.novaseal.config import (
        SealConfigError,
        describe_unknown_keys,
        read_seal_config,
    )

    topic = "sealing"
    named = os.environ.get("NOVAFABRIC_SEAL_CONFIG")
    path = Path(named) if named else nova_home() / "novaseal.yaml"
    try:
        raw = read_seal_config(path)
    except SealConfigError:
        # The error names the file, and this report prints no path.
        return Finding(
            topic,
            State.FAILED,
            "New capsules are not sealed: the NovaSeal config file cannot be read, is not valid "
            "YAML or is not a mapping.",
            "Fix the file. To see which one and why: nova doctor --check-server",
        )
    if raw is not None and (unknown := describe_unknown_keys(raw)):
        return Finding(
            topic,
            State.FAILED,
            f"New capsules are not sealed: unknown key in the NovaSeal config file: {unknown}.",
            "Correct the key.",
        )
    if raw is not None:
        return Finding(
            topic,
            State.OK,
            "A NovaSeal config file is there. The values in it were not checked.",
        )
    if named:
        return Finding(
            topic,
            State.FAILED,
            "NOVAFABRIC_SEAL_CONFIG names a file that does not exist.",
            "Correct the path, or unset the variable.",
        )
    return Finding(
        topic,
        State.ABSENT,
        "No NovaSeal config, so new capsules are not sealed.",
        "To seal them: nova seal init",
    )


def check_knowledge_graph() -> Finding:
    """Whether a worker of ``nova serve`` crashed closing the default graph store.

    Reads the record beside the store, never the store itself.
    """
    from novafabric._paths import default_capsule_dir
    from novafabric.kg.close_crashes import read_close_crashes

    topic = "knowledge graph"
    named = os.environ.get("NOVA_KG_PATH")
    store = (
        Path(named) if named else default_capsule_dir() / ".nova" / "kg" / "nova_kg.kuzu"
    )
    try:
        crashes = read_close_crashes(store)
        exists = store.is_file()
    except (OSError, ValueError):
        return Finding(
            topic,
            State.UNKNOWN,
            "The record of crashes beside the store could not be read.",
            "Check the permissions of the store's folder.",
        )
    if not exists:
        return Finding(topic, State.ABSENT, "No knowledge-graph store at the default place.")
    if crashes is None:
        return Finding(topic, State.OK, "No crash while closing the store is recorded.")
    return Finding(
        topic,
        State.UNKNOWN,
        f"A worker crashed {crashes.count} time(s) while closing the store. Its finished "
        "writes were committed first, but the store may be damaged.",
        "Rebuild the store if a release before 0.115.0 ever wrote to it, or if the count "
        'grows: docs/cli-reference.md, "The graph in nova serve: isolation and recovery".',
    )


def run_checks() -> list[Finding]:
    return [
        check_storage(),
        check_serve_extra(),
        check_server(),
        check_seal_config(),
        check_knowledge_graph(),
        Finding(
            "dashboard token",
            State.UNKNOWN,
            "Not checked: the token is never read here.",
            "On HTTP 401, use the token from the nova serve startup panel.",
        ),
    ]
