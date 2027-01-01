# src/novafabric/lineage/_openlineage.py
from __future__ import annotations

import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

from novafabric import _bounded_yaml
from novafabric._capsule_fs import read_required_capsule_member
from novafabric._skipped_lines import skipped_lines_notes

_log = logging.getLogger(__name__)

_NOVAFABRIC_NS = uuid.UUID("7b3f4e2a-1c0d-5b8e-9f6a-4d2e1a0c3b7f")
_PRODUCER = "https://github.com/MSKazemi/novafabric"
_FACET_PRODUCER = "https://novafabric.io"
_SCHEMA_URL = "https://openlineage.io/spec/2-0-2/OpenLineage.json#/$defs/RunEvent"
_NOMINAL_TIME_SCHEMA = "https://openlineage.io/spec/facets/1-0-0/NominalTimeRunFacet.json"
_JOB_TYPE_SCHEMA = "https://openlineage.io/spec/facets/2-0-2/JobTypeJobFacet.json"
_PARENT_FACET_SCHEMA = "https://openlineage.io/spec/facets/1-0-0/ParentRunFacet.json"
_DATASET_VERSION_SCHEMA = (
    "https://openlineage.io/spec/facets/1-0-1/DatasetVersionDatasetFacet.json"
)
_LINEAGE_FILE = "lineage.jsonl"
#: What a skipped line is missing from, in a warning.
OPENLINEAGE_EVENTS = "the OpenLineage events"

# DO NOT MUTATE — shared by reference in all emitted events
_JOB_TYPE_FACET: dict[str, Any] = {
    "_producer": _FACET_PRODUCER,
    "_schemaURL": _JOB_TYPE_SCHEMA,
    "processingType": "BATCH",
    "integration": "NOVAFABRIC",
    "jobType": "CAPTURE",
}


def _stable_job_name(command: list[str]) -> str:
    slug0 = re.sub(r"[^a-z0-9]+", ".", command[0].lower()).strip(".")
    # An argument with whitespace is free text (a prompt, a query), not a
    # subcommand or script: a job name leaves the host, so it is not put there.
    if len(command) > 1 and not command[1].startswith("-") and len(command[1].split()) == 1:
        slug1 = re.sub(r"[^a-z0-9]+", ".", command[1].lower()).strip(".")
        return f"{slug0}.{slug1}"
    return slug0


def _run_uuid(run_id: str) -> str:
    return str(uuid.uuid5(_NOVAFABRIC_NS, run_id))


def build_start_event(run_id: str, command: list[str], started_at: str) -> dict[str, Any]:
    return {
        "eventType": "START",
        "eventTime": started_at,
        "producer": _PRODUCER,
        "schemaURL": _SCHEMA_URL,
        "run": {
            "runId": _run_uuid(run_id),
            "facets": {
                "nominalTime": {
                    "_producer": _FACET_PRODUCER,
                    "_schemaURL": _NOMINAL_TIME_SCHEMA,
                    "nominalStartTime": started_at,
                },
            },
        },
        "job": {
            "namespace": "novafabric",
            "name": _stable_job_name(command),
            "facets": {"jobType": _JOB_TYPE_FACET},
        },
        "inputs": [],
        "outputs": [],
    }


class _UnreadableEdgeError(ValueError):
    """A ``lineage.jsonl`` line that does not hold the edge it claims to be."""


def _object(holder: dict[str, Any], key: str) -> dict[str, Any]:
    value = holder.get(key, {})
    if not isinstance(value, dict):
        raise _UnreadableEdgeError(key)
    return value


def _text(holder: dict[str, Any], key: str, default: str = "", *, required: bool = False) -> str:
    value = holder.get(key, default)
    if not isinstance(value, str) or (required and not value):
        raise _UnreadableEdgeError(key)
    return value


def _dataset_version_facet(asset_ref: str) -> dict[str, Any]:
    """The standard ``version`` facet of a ``name@version`` ref; empty when it has none."""
    name, _, version = asset_ref.rpartition("@")
    # A "/" after the "@" is an address (``s3://key@bucket/x``, ``@scope/x``).
    if not name or not version or "/" in version:
        return {}
    return {
        "version": {
            "_producer": _FACET_PRODUCER,
            "_schemaURL": _DATASET_VERSION_SCHEMA,
            "datasetVersion": version,
        }
    }


def _add_edge(
    line: str,
    *,
    job_name: str,
    run_facets: dict[str, Any],
    inputs: list[dict[str, Any]],
    outputs: list[dict[str, Any]],
) -> None:
    """Put one ``lineage.jsonl`` line into the event.

    An edge type with no place in a run event is left out. A line that cannot be
    read raises ``ValueError`` or ``RecursionError`` and changes nothing.
    """
    edge = json.loads(line)
    if not isinstance(edge, dict):
        raise _UnreadableEdgeError("not an object")
    edge_type = _text(edge, "edge_type")
    if edge_type == "replayed_from":
        target = _object(edge, "target")
        parent_run_id = _text(target, "run_id", required=target.get("kind") == "run")
        if parent_run_id:
            run_facets["parent"] = {
                "_producer": _FACET_PRODUCER,
                "_schemaURL": _PARENT_FACET_SCHEMA,
                "run": {"runId": _run_uuid(parent_run_id)},
                "job": {"namespace": "novafabric", "name": job_name},
            }
    elif edge_type == "consumed":
        target = _object(edge, "target")
        asset_ref = _text(target, "asset_ref", required=target.get("kind") == "asset")
        registry = _text(target, "registry", "local")
        if asset_ref and not any(
            i["name"] == asset_ref and i["namespace"] == registry for i in inputs
        ):
            inputs.append(
                {
                    "namespace": registry,
                    "name": asset_ref,
                    "facets": _dataset_version_facet(asset_ref),
                }
            )
    elif edge_type == "produced_by":
        source = _object(edge, "source")
        artifact_ref = _object(source, "artifact_ref")
        path = _text(artifact_ref, "path", required=source.get("kind") == "artifact")
        capsule_run_id = _text(artifact_ref, "capsule_run_id")
        if path:
            # No version facet: the capsule records a content hash, not a version.
            outputs.append(
                {
                    "namespace": "novafabric",
                    "name": f"artifact:{capsule_run_id}:{path}",
                    "facets": {},
                }
            )


def skipped_lines_note(skipped: dict[str, int]) -> str | None:
    """What an export left out, in words; ``None`` when it left out nothing."""
    notes = skipped_lines_notes(skipped, OPENLINEAGE_EVENTS)
    return notes[0] if notes else None


def build_complete_event(
    run_id: str,
    command: list[str],
    capsule_dir: Path,
    exit_code: int,
    finished_at: str,
    started_at: str,
    *,
    with_facets: bool = False,
    with_otel_correlation: bool = False,
    manifest: dict[str, Any] | None = None,
    event_type: str | None = None,
    skipped: dict[str, int] | None = None,
) -> dict[str, Any]:
    """The terminal run event. *event_type*, when given, overrides the
    ``exit_code`` rule (``COMPLETE`` for 0, else ``FAIL``).

    *skipped*, when given, gets the number of ``lineage.jsonl`` lines that could not be
    read and so are not in the event (a file read completely is not listed)."""
    if event_type is None:
        event_type = "COMPLETE" if exit_code == 0 else "FAIL"
    job_name = _stable_job_name(command)
    run_facets: dict[str, Any] = {
        "nominalTime": {
            "_producer": _FACET_PRODUCER,
            "_schemaURL": _NOMINAL_TIME_SCHEMA,
            "nominalStartTime": started_at,
            "nominalEndTime": finished_at,
        },
    }

    # NF-036: additive NovaFabric custom facets (opt-in). A consumer that ignores
    # custom facets sees an unchanged core OL event (R7).
    if with_facets:
        from novafabric.lineage._run_facets import build_run_facets

        run_facets.update(
            build_run_facets(
                capsule_dir,
                manifest or {"run_id": run_id},
                with_otel_correlation=with_otel_correlation,
            )
        )
    inputs: list[dict[str, Any]] = []
    outputs: list[dict[str, Any]] = []

    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError.
    capsule_text = read_required_capsule_member(
        capsule_dir / _LINEAGE_FILE, operation="OpenLineage export"
    )
    if capsule_text is not None:
        # "\n" only: str.splitlines would cut a record at a U+2028 in a string.
        for line in capsule_text.split("\n"):
            if not line.strip():
                continue
            try:
                _add_edge(
                    line,
                    job_name=job_name,
                    run_facets=run_facets,
                    inputs=inputs,
                    outputs=outputs,
                )
            except (ValueError, RecursionError):
                if skipped is not None:
                    skipped[_LINEAGE_FILE] = skipped.get(_LINEAGE_FILE, 0) + 1

    return {
        "eventType": event_type,
        "eventTime": finished_at,
        "producer": _PRODUCER,
        "schemaURL": _SCHEMA_URL,
        "run": {
            "runId": _run_uuid(run_id),
            "facets": run_facets,
        },
        "job": {
            "namespace": "novafabric",
            "name": job_name,
            "facets": {"jobType": _JOB_TYPE_FACET},
        },
        "inputs": inputs,
        "outputs": outputs,
    }


#: Run-capsule ``status`` → OpenLineage terminal ``eventType``. ``aborted`` maps to
#: ``FAIL``, as a signal-killed ``cli-wrapper`` run's non-zero exit code already does.
_STATUS_EVENT_TYPE = {
    "success": "COMPLETE",
    "failure": "FAIL",
    "partial": "FAIL",
    "aborted": "FAIL",
}


def _terminal_event_type(manifest: dict[str, Any]) -> str:
    """The terminal ``eventType`` a capsule's manifest actually supports.

    A non-zero ``exit_code`` is ``FAIL``. An exit code of 0 is ``COMPLETE`` unless
    ``status`` records another outcome: an adapter run that is ``partial`` keeps
    exit code 0. Without an exit code (it is required only for ``cli-wrapper``
    capsules) the run's ``status`` decides. With neither the
    outcome is unknown: ``OTHER``, never ``COMPLETE`` — a missing or unreadable
    exit code used to be read as 0 and exported as a successful run.
    """
    exit_code = manifest.get("exit_code")
    if isinstance(exit_code, str) and exit_code.strip().lstrip("-").isdigit():
        exit_code = int(exit_code)
    status = manifest.get("status")
    from_status = _STATUS_EVENT_TYPE.get(status) if isinstance(status, str) else None
    if isinstance(exit_code, int) and not isinstance(exit_code, bool):
        if exit_code != 0:
            return "FAIL"
        return from_status or "COMPLETE"
    return from_status or "OTHER"


def _load_manifest(capsule_dir: Path) -> tuple[dict[str, Any], str | None]:
    """``(manifest, why it cannot be exported)``; the reason is ``None`` when it can.

    A reason never quotes the manifest: it is shown to a caller.
    """
    # Present but unusable (a link, FIFO, directory): CapsuleRequiredFileError,
    # never an empty OpenLineage export.
    capsule_text = read_required_capsule_member(
        capsule_dir / "capsule.yaml", operation="OpenLineage export"
    )
    if capsule_text is None:
        return {}, "no capsule.yaml"
    try:
        manifest = _bounded_yaml.safe_load(capsule_text) or {}
    except _bounded_yaml.YamlLimitError:
        raise
    except Exception as exc:
        _log.warning("Failed to parse capsule.yaml in %s: %s", capsule_dir, exc)
        return {}, "capsule.yaml cannot be parsed"
    if not isinstance(manifest, dict):
        # A list or scalar document: .get() raised AttributeError, a traceback.
        _log.warning("capsule.yaml in %s is not a mapping", capsule_dir)
        return {}, "capsule.yaml is not a mapping"
    if not manifest.get("run_id"):
        return {}, "capsule.yaml has no run_id"
    return manifest, None


def unexportable_reason(capsule_dir: Path) -> str | None:
    """Why :func:`build_events_from_capsule` returns no events; ``None`` when it does."""
    return _load_manifest(capsule_dir)[1]


def build_events_from_capsule(
    capsule_dir: Path,
    *,
    with_facets: bool = False,
    with_otel_correlation: bool = False,
    skipped: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """The run's START and terminal events; *skipped* as in :func:`build_complete_event`."""
    manifest, reason = _load_manifest(capsule_dir)
    if reason is not None:
        return []
    from novafabric.registry.runs_cache import run_id_of  # noqa: PLC0415

    run_id = run_id_of(manifest, capsule_dir.name)
    command = manifest.get("command")
    if not isinstance(command, list) or not all(isinstance(part, str) for part in command):
        command = []  # not the argument list the schema asks for: nothing to name a job from
    started_at: str = manifest.get("created_at", "")
    finished_at: str = manifest.get("finished_at", "")
    event_type = _terminal_event_type(manifest)
    exit_code = 0 if event_type == "COMPLETE" else 1
    if not command:
        # Imported capsules record ``command: []``; the job is named after how the
        # run was captured, rather than the run being left out of the export.
        command = [str(manifest.get("capture_mode") or "run")]
    return [
        build_start_event(run_id=run_id, command=command, started_at=started_at),
        build_complete_event(
            run_id=run_id,
            command=command,
            capsule_dir=capsule_dir,
            exit_code=exit_code,
            finished_at=finished_at,
            started_at=started_at,
            with_facets=with_facets,
            with_otel_correlation=with_otel_correlation,
            manifest=manifest,
            event_type=event_type,
            skipped=skipped,
        ),
    ]
