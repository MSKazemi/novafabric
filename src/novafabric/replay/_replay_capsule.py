"""The minimal, diffable Run Capsule a re-executing replay writes (ADR-0321).

``intervention`` (ADR-0086) and ``mocked`` replays write one into the replay
result directory, hard-marked with ``replay_mode`` and ``replay_of_run_id`` so it
is never mistaken for an original run, so that ``nova diff <original> <replay>``
compares the two runs.

A mocked replay's streams are what the replay *did*: the recorded records the
dispatchers served (and the records a served nested ``record.tool`` boundary
covered), in the order the replay reached them, plus one placeholder record for
each call that was not served from the capsule (``io.novafabric.replay_placeholder``:
``live``, ``refused`` or ``unmatched``). The replayed process's own requests are
not recorded -- a placeholder carries no request or response, timing or span:
only what the replay observed, valid under the ``tool-call`` / ``model-call``
schemas' placeholder branch. Its
``outputs/stdout.txt`` / ``outputs/stderr.txt`` are the replayed streams, written
only when not empty (as ``nova capture`` writes them) and passed through the same
built-in secret scanner capture uses, whose proof is ``redaction-proof.json``.
"""

from __future__ import annotations

import json
import logging
import shutil
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, TypeVar

import yaml

from novafabric.capsule.ulid_util import new_ulid
from novafabric.capture._tool_codec import MUTATION_CLASSES
from novafabric.capture.record_roles import RECORD_ROLE_EXT, ROLE_LOGICAL
from novafabric.replay._contract import (
    MODEL_SURFACES,
    TOOL_SURFACE_MCP,
    interceptable_tool_calls,
    model_queues,
)
from novafabric.replay._tool_call_outcomes import collapse_tool_divergences

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Extension key on a record the replay capsule holds for a call that was not
#: served from the capsule.
PLACEHOLDER_EXT = "io.novafabric.replay_placeholder"
#: On a placeholder: the intercepted surface the call was made on.
REPLAY_SURFACE_EXT = "io.novafabric.replay_surface"
#: ``schema_version`` of the call records (``tool-call`` / ``model-call`` 0.1.0).
RECORD_SCHEMA_VERSION = "0.1.0"

REPLAY_CAPSULE_FILE = "capsule.yaml"


def _jsonl(records: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _model_placeholder(ev: dict[str, Any]) -> dict[str, Any]:
    """A model call the replay let through. Only what it observed: which provider
    and surface -- never a request, a response or a timing. A live call has no status
    (the replay did not see how it ended); one the sandbox blocked is ``refused`` and
    ``denied``. Valid under the schemas' placeholder branch."""
    kind = "refused" if ev.get("blocked") else "live"
    extensions: dict[str, Any] = {RECORD_ROLE_EXT: ROLE_LOGICAL, PLACEHOLDER_EXT: kind}
    surface = _text(ev.get("surface"))
    if surface is not None:
        extensions[REPLAY_SURFACE_EXT] = surface
    record: dict[str, Any] = {
        "schema_version": RECORD_SCHEMA_VERSION,
        "model_call_id": new_ulid(),
    }
    # The registry system when the seam knows it (generic wire), else the provider.
    provider = _text(ev.get("system")) or _text(ev.get("provider"))
    if provider is not None:
        record["gen_ai.system"] = provider
    if kind != "live":
        record["status"] = "denied"
    record["extensions"] = extensions
    return record


def _tool_placeholder(ev: dict[str, Any], kind: str) -> dict[str, Any]:
    """A tool call the replay did not serve (``kind``: ``live``, ``refused`` or
    ``unmatched``). ``status`` is ``denied`` when the replay stopped it before it
    ran, and absent when it ran live (its outcome was not observed)."""
    record: dict[str, Any] = {
        "schema_version": RECORD_SCHEMA_VERSION,
        "tool_call_id": new_ulid(),
        "tool_name": _text(ev.get("tool_name")) or "unknown",
    }
    mutation_class = ev.get("mutation_class")
    if mutation_class in MUTATION_CLASSES:
        record["mutation_class"] = mutation_class
    if kind != "live":
        record["status"] = "denied"
    record["extensions"] = {
        PLACEHOLDER_EXT: kind,
        REPLAY_SURFACE_EXT: _text(ev.get("surface")) or TOOL_SURFACE_MCP,
    }
    return record


class _ToolRecords:
    """Recorded intercepted tool records, each handed out at most once."""

    def __init__(self, tool_calls: list[dict[str, Any]]) -> None:
        self._records = interceptable_tool_calls(tool_calls)
        self._used: set[int] = set()

    def take(self, record_id: Any, name: Any) -> dict[str, Any] | None:
        for key, want in (("tool_call_id", record_id), ("tool_name", name)):
            if want is None:
                continue
            for idx, rec in enumerate(self._records):
                if idx not in self._used and rec.get(key) == want:
                    self._used.add(idx)
                    return rec
        return None


def replayed_streams(
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The model and tool records of what a mocked replay did, in event order."""
    queues = model_queues(model_calls)
    tools = _ToolRecords(tool_calls)
    models_out: list[dict[str, Any]] = []
    tools_out: list[dict[str, Any]] = []
    # A divergence then a live run (or refusal) of the same call is one record.
    for ev in collapse_tool_divergences(events):
        kind = ev.get("event")
        if kind in ("model_served", "model_covered"):
            queue = str(ev.get("queue") or ev.get("provider"))
            index = int(ev.get("call_index") or 0)
            records = queues.get(queue) or []
            if queue in MODEL_SURFACES and 0 <= index < len(records):
                models_out.append(records[index])
        elif kind == "model_live":
            models_out.append(_model_placeholder(ev))
        elif kind in ("tool_mocked", "tool_covered"):
            record = tools.take(ev.get("record_id"), ev.get("tool_name"))
            if record is not None:
                tools_out.append(record)
        elif kind in ("tool_live", "tool_refused"):
            tools_out.append(_tool_placeholder(ev, kind.removeprefix("tool_")))
        elif kind == "divergence" and ev.get("kind") in (
            "tool_call_unmatched", "tool_result_not_servable",
        ):
            tools_out.append(_tool_placeholder(ev, "unmatched"))
    return models_out, tools_out


def _environment(
    created_at: str, replay_id: str, command_environ: Mapping[str, str] | None
) -> dict[str, Any] | None:
    from novafabric.capture.env import capture_environment

    try:
        if command_environ is None:
            return capture_environment(created_at=created_at, run_id=replay_id)
        # A service replay: its command got these variables and an empty directory,
        # not this process's environment and project.
        return capture_environment(
            created_at=created_at, run_id=replay_id,
            environ=command_environ, lock_files=False,
        )
    except Exception:  # noqa: BLE001 -- fail-open: the replay result stands without it
        logger.warning("novafabric: replay capsule env.lock could not be captured", exc_info=True)
        return None


def remove_unscanned_files(result_dir: Path) -> None:
    """Remove all a replay wrote into its own *result_dir* but ``replay_result.yaml``."""
    for path in result_dir.iterdir():
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        elif path.name != "replay_result.yaml":
            path.unlink(missing_ok=True)


@contextmanager
def unmasked_removed(result_dir: Path, masking_pipeline: Any) -> Iterator[None]:
    """A Ctrl-C or an exit while the capsule is written and masked leaves no file the
    maskers have not been through: without the proof, all of them go."""
    try:
        yield
    except BaseException:
        if masking_pipeline is not None and not (result_dir / "redaction-proof.json").is_file():
            remove_unscanned_files(result_dir)
        raise


def write_mocked_replay_capsule(
    *,
    result_dir: Path,
    replay_id: str,
    source_run_id: str,
    source_manifest: dict[str, Any],
    model_calls: list[dict[str, Any]],
    tool_calls: list[dict[str, Any]],
    events: list[dict[str, Any]],
    exit_code: int | None,
    status: str,
    stdout: bytes | None,
    stderr: bytes | None,
    created_at: str,
    finished_at: str,
    finish: Callable[[Path | None], _T],
    command_environ: Mapping[str, str] | None = None,
    masking_pipeline: Any = None,
) -> _T:
    """Write the mocked replay's capsule into *result_dir* and return what *finish* does.

    *finish* writes the capsule's last file, ``replay_result.yaml``. It runs
    before the capsule is sealed, so the seal covers that file, and is given the
    capsule directory, or ``None`` when the output streams were not stored after a
    successful secret scan (the fidelity check then uses the raw digests). What it
    raises is raised here. ``env.lock`` describes this process's environment, or
    *command_environ* where the command was given its own (a server replay).
    """
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.finalize import finalize_in_process_capsule

    # The same finalization as every in-process capsule (main secret scan, manifest
    # redaction, lineage, residual pass, evidence digests, manifest gate, opt-in seal):
    # a replay capsule holds replayed output, so it gets no weaker treatment.
    writer = CapsuleWriter(
        run_id=result_dir.name, base_dir=result_dir.parent,
        masked=masking_pipeline is not None,
    )
    writer.open()
    with unmasked_removed(result_dir, masking_pipeline):
        for name, data in (("stdout.txt", stdout), ("stderr.txt", stderr)):
            if data:
                writer.write_bytes(f"outputs/{name}", data)
        served_models, served_tools = replayed_streams(model_calls, tool_calls, events)
        writer.write_text("model-calls.jsonl", _jsonl(served_models))
        writer.write_text("tool-calls.jsonl", _jsonl(served_tools))
        env_lock = _environment(created_at, replay_id, command_environ)
        if env_lock is not None:
            writer.write_text("env.lock", yaml.dump(env_lock, allow_unicode=True))
        manifest: dict[str, Any] = {
            "run_id": replay_id,
            "replay_mode": "mocked",
            "replay_of_run_id": source_run_id,
            "created_at": created_at,
            "finished_at": finished_at,
            "status": status,
            "command": source_manifest.get("command", []),
            "environment_ref": "env.lock" if env_lock is not None else None,
            "model_calls_ref": "model-calls.jsonl",
            "tool_calls_ref": "tool-calls.jsonl",
            "redaction_proof_ref": "redaction-proof.json",
            "replay_result_ref": "replay_result.yaml",
            "model_call_count": len(served_models),
            "tool_call_count": len(served_tools),
            "exit_code": exit_code,
        }
        finished: list[_T] = []
        failed: list[Exception] = []

        def _last_file() -> None:
            try:
                finished.append(finish(result_dir))
            except Exception as exc:  # finalization swallows it; the replay must not
                failed.append(exc)
                raise

        finalize_in_process_capsule(
            result_dir, manifest, run_id=replay_id, writer=writer, before_digests=_last_file,
            masking_pipeline=masking_pipeline,
        )
    if failed:
        raise failed[0]
    scanned = (result_dir / "redaction-proof.json").is_file()
    if not scanned:  # never leave replayed output on disk unscanned
        if masking_pipeline is None:
            logger.warning("novafabric: replay capsule secret scan failed; output streams removed")
            for name in ("stdout.txt", "stderr.txt"):
                (result_dir / "outputs" / name).unlink(missing_ok=True)
        else:  # nor unmasked: the streams and env.lock go too
            logger.warning(
                "novafabric: replay capsule secret scan or masking failed; capsule removed"
            )
            remove_unscanned_files(result_dir)
    # Finalization stopped before the last file (the capsule is unsealed).
    return finished[0] if finished else finish(result_dir if scanned else None)
