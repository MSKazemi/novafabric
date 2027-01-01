from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import jsonschema  # type: ignore[import-untyped]
import typer
from rich.console import Console

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleRequiredFileError,
    find_capsule_special_entries,
    is_capsule_regular_file,
    read_capsule_member_or_none,
    read_required_capsule_member,
)
from novafabric._capsule_incomplete import (
    STRICT_STREAM_FILES,
    capsule_streams_present,
    manifest_marks_incomplete,
    proxy_only_recorder,
    scan_lines,
    scan_whole_lines,
    streams_to_check,
    torn_final_line,
    torn_jsonl_streams,
    torn_stream_message,
)
from novafabric._oneline import visible
from novafabric.cli._capsule_ref import (
    AmbiguousCapsuleRefError,
    CapsuleRefError,
    UnfinishedCapsuleRefError,
    resolve_capsule_ref,
)
from novafabric.cli._markup import safe
from novafabric.cli._markup import safe as escape
from novafabric.registry.runs_cache import run_id_of
from novafabric.spec.validator import (
    SpecValidationError,
    print_spec_error,
    validate_spec,
)

console = Console(emoji=False)

SCHEMA_DIR = Path(__file__).parents[2] / "novafabric" / "schemas"

_CAPSULE_SCHEMAS = {
    "capsule.yaml": "run-capsule.schema.json",
    "env.lock": "environment.schema.json",
    "redaction-proof.json": "secret-redaction.schema.json",
}

_REPLAY_SCHEMAS = {
    "replay_result.yaml": "replay-result.schema.json",
}


def _load_schema(name: str) -> dict[str, object]:
    return json.loads((SCHEMA_DIR / name).read_text())  # type: ignore[no-any-return]


def _is_capsule_dir(path: Path) -> bool:
    return path.is_dir() and (path / "capsule.yaml").exists()


def _is_replay_dir(path: Path) -> bool:
    return path.is_dir() and (path / "replay_result.yaml").exists()


def _emit_capsule_validated(capsule_dir: Path, errors: list[str]) -> None:
    """ADR-0137: emit a `capsule.validated` lifecycle event.

    Opt-in via NOVA_EVENTS_* (no-op when unconfigured) and fail-safe —
    emission must never change the validation outcome.
    """
    try:
        from novafabric.events.emitter import emit_lifecycle_event

        ref = capsule_dir.name
        try:
            manifest = _bounded_yaml.safe_load(
                read_capsule_member_or_none(capsule_dir / "capsule.yaml", operation="nova validate")
                or ""
            )
            if isinstance(manifest, dict) and manifest.get("run_id"):
                ref = run_id_of(manifest, capsule_dir.name)
        except Exception:  # noqa: BLE001 — best-effort ref resolution
            pass
        emit_lifecycle_event(
            event_type="capsule.validated",
            subject_kind="capsule",
            subject_ref=ref,
            payload={
                "result": "fail" if errors else "pass",
                "error_count": len(errors),
            },
            source="nova validate",
        )
    except Exception:  # noqa: BLE001 — emission must never block validation
        pass


def _validate_artifacts(
    root: Path, schemas: dict[str, str], errors: list[str]
) -> None:
    """Schema-check each of *schemas* under *root*, appending to *errors*.

    Each file is read without following a link and never blocks on a FIFO. A
    file that is present but unusable (a link, FIFO, directory) is a
    validation error, never a pass and never a hang.
    """
    for filename, schema_name in schemas.items():
        try:
            text = read_required_capsule_member(root / filename, operation="nova validate")
        except CapsuleRequiredFileError as exc:
            errors.append(f"{filename}: present but unusable ({exc.reason})")
            continue
        if text is None:
            errors.append(f"missing: {filename}")
            continue
        try:
            schema = _load_schema(schema_name)
            data = json.loads(text) if filename.endswith(".json") else _bounded_yaml.safe_load(text)
            jsonschema.validate(data, schema, format_checker=jsonschema.FormatChecker())
        except jsonschema.ValidationError as exc:
            errors.append(f"{filename}: {exc.message}")
        except Exception as exc:
            errors.append(f"{filename}: {exc}")


def _capture_tamper_error(capsule_dir: Path) -> str | None:
    """An error when capture recorded that the workload tampered with the capsule.

    ``metadata.capture_tampered`` is written by ``nova capture`` when the
    recorded workload replaced a capsule-managed path (a stream, a manifest
    file, ``.seal/``) with a link or special file. Nothing was followed, but the
    evidence is incomplete, so the capsule is not valid.
    """
    try:
        text = read_required_capsule_member(capsule_dir / "capsule.yaml", operation="nova validate")
        manifest = _bounded_yaml.safe_load(text or "")
    except Exception:  # noqa: BLE001 — a bad manifest is reported by the schema check
        return None
    metadata = manifest.get("metadata") if isinstance(manifest, dict) else None
    value = metadata.get("capture_tampered") if isinstance(metadata, dict) else None
    if not value:
        return None
    return (
        f"capsule.yaml: capture recorded tampering by the workload "
        f"(metadata.capture_tampered: {visible(value)}); see capture-health.json"
    )


def _capture_incomplete_error(capsule_dir: Path) -> str | None:
    """An error when ``capsule.yaml`` is the in-progress manifest, not the final one.

    ``nova capture`` writes ``metadata.capture_incomplete`` into the first
    ``capsule.yaml`` and replaces it with the final manifest as its last write.
    A capsule that still carries the key was left by a capture that stopped part
    way (its process was killed, or a write failed, e.g. with the disk full).
    """
    if not manifest_marks_incomplete(capsule_dir):
        return None
    return (
        "capsule.yaml: the capture did not finish writing this capsule "
        "(metadata.capture_incomplete): it stopped before the final manifest was "
        "written, so the evidence is incomplete"
    )


def _not_a_capsule_dir(path: Path) -> None:
    """Fail a directory that holds no ``capsule.yaml`` with one clear line (exit 1).

    Without this it fell through to the asset-spec check, which crashed on a
    directory with a traceback.
    """
    proxy = proxy_only_recorder(path)
    if proxy is not None:
        console.print(
            f"[red]✗[/red] incomplete capsule: {escape(str(path))} has no capsule.yaml — its "
            f"records are from {escape(proxy)}, and a proxy writes no manifest, so there is no "
            "finished run to validate",
            soft_wrap=True,
        )
    elif capsule_streams_present(path):
        console.print(
            f"[red]✗[/red] incomplete capsule: {escape(str(path))} has no capsule.yaml — the "
            "capture stopped before it wrote the manifest (its process was killed, "
            "or a write failed), so the evidence is incomplete",
            soft_wrap=True,
        )
    else:
        console.print(
            f"[red]✗[/red] {escape(str(path))} is a directory with no capsule.yaml or "
            "replay_result.yaml: not a capsule or replay directory",
            soft_wrap=True,
        )
    raise typer.Exit(code=1)


#: Most planted entries named one by one; the count is always given.
_MAX_SPECIAL_REPORTED = 20


def _special_entry_errors(capsule_dir: Path) -> list[str]:
    """An error per symlink, FIFO, socket or device anywhere in the capsule.

    NovaFabric never writes one into a capsule, so each was planted -- during
    capture past the post-workload sweep, or afterwards. The walk never follows
    or opens an entry, so a FIFO cannot hang it.
    """
    entries = find_capsule_special_entries(capsule_dir)
    errors = [
        f"{rel}: a {kind} inside the capsule (NovaFabric never writes one; never followed)"
        for rel, kind in entries[:_MAX_SPECIAL_REPORTED]
    ]
    if len(entries) > _MAX_SPECIAL_REPORTED:
        errors.append(
            f"and {len(entries) - _MAX_SPECIAL_REPORTED} more link(s) or special "
            f"file(s) ({len(entries)} in total)"
        )
    return errors


def _strict_stream_errors(capsule_dir: Path) -> list[str]:
    """Errors for the strict streams other than ``lineage.jsonl`` (checked on its own).

    Each one present is checked by name, never through the 64-stream cap of
    :func:`capsule_jsonl_streams`. A whole line that is not a JSON object is an
    error: the score and comment readers, ``nova diff`` and the query indexer
    refuse a ``scores.jsonl`` or ``comments.jsonl`` holding one, and
    ``attestations.jsonl`` holds evidence records only its strict append path
    writes. A strict stream present but unreadable is an error too, since it
    cannot be checked. A link or special file at the name is left to the
    special-entry check, which names it.
    """
    errors: list[str] = []
    for name in STRICT_STREAM_FILES:
        if name == "lineage.jsonl":
            continue
        path = capsule_dir / name
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            continue
        except OSError as exc:
            errors.append(
                f"{name}: present but unreadable ({exc}); a strict stream must be checked"
            )
            continue
        if stat.S_ISDIR(mode):
            errors.append(f"{name}: present but not a regular file (a directory)")
            continue
        if not stat.S_ISREG(mode):
            continue
        count, first, unreadable = scan_whole_lines(capsule_dir, name)
        if unreadable is not None:
            errors.append(
                f"{name}: present but unreadable ({unreadable}); a strict stream must be checked"
            )
        elif count:
            errors.append(
                f"{name}: {count} line(s) are not valid JSON objects (first at line {first}); "
                "a strict stream holds only whole JSON records"
            )
    return errors


def _validate_capsule(capsule_dir: Path) -> None:
    errors: list[str] = []

    _validate_artifacts(capsule_dir, _CAPSULE_SCHEMAS, errors)
    tamper_error = _capture_tamper_error(capsule_dir)
    if tamper_error is not None:
        errors.append(tamper_error)
    incomplete_error = _capture_incomplete_error(capsule_dir)
    if incomplete_error is not None:
        errors.append(incomplete_error)
    errors.extend(_special_entry_errors(capsule_dir))
    # A stream whose last append was cut short (disk full) ends in a partial
    # record: say so, instead of leaving it to each reader to skip or crash on.
    # lineage.jsonl is left to its own per-line check below (reported once).
    # The strict streams are checked by name, so a capsule holding many other
    # streams (torn_jsonl_streams inspects at most 64) cannot hide one.
    torn = set(torn_jsonl_streams(capsule_dir))
    torn.update(n for n in STRICT_STREAM_FILES if torn_final_line(capsule_dir, n))
    errors.extend(torn_stream_message(name) for name in sorted(torn) if name != "lineage.jsonl")

    for fname in ("trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        if not os.path.lexists(capsule_dir / fname):
            errors.append(f"missing: {fname}")
        elif not is_capsule_regular_file(capsule_dir, fname):
            errors.append(f"{fname}: present but not a regular file (a link, FIFO or directory)")

    # Optional: validate lineage.jsonl schema if present (v0.4)
    try:
        lineage_text = read_required_capsule_member(
            capsule_dir / "lineage.jsonl", operation="nova validate"
        )
    except CapsuleRequiredFileError as exc:
        errors.append(f"lineage.jsonl: present but unusable ({exc.reason})")
        lineage_text = None
    if lineage_text is not None:
        lineage_schema = _load_schema("lineage-edge.schema.json")
        # "\n" only: str.splitlines would cut a record at a U+2028 in a string.
        for i, line in enumerate(lineage_text.split("\n"), 1):
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
                jsonschema.validate(record, lineage_schema,
                                    format_checker=jsonschema.FormatChecker())
            except json.JSONDecodeError as exc:
                errors.append(f"lineage.jsonl line {i}: invalid JSON: {exc}")
            except RecursionError:
                errors.append(f"lineage.jsonl line {i}: invalid JSON: nested too deeply")
            except jsonschema.ValidationError as exc:
                errors.append(f"lineage.jsonl line {i}: {exc.message}")

    # An absent inputs/ or outputs/ is an empty one: git, zip tools, object stores and
    # backup sets carry files only, so an empty directory never survives the trip, and a
    # file it held would be missing from the seal's evidence digests instead. Anything
    # else at that name -- a file, or a link (capsule readers never follow one) -- is
    # still an error.
    for dname in ("inputs", "outputs"):
        path = capsule_dir / dname
        if path.is_symlink() or (os.path.lexists(path) and not path.is_dir()):
            errors.append(f"not a directory: {dname}")

    # ADR-0125: integrity-check content-addressed media on model calls —
    # each MediaPart block must validate against media-part.schema.json, its
    # blob (when captured) must exist, and the stored bytes must re-hash to
    # the recorded content_hash. No media blocks ⇒ no-op.
    try:
        from novafabric.capture.media import verify_media_blobs

        errors.extend(verify_media_blobs(capsule_dir))
    except Exception as exc:  # noqa: BLE001 — surface, don't crash validation
        errors.append(f"model-calls.jsonl: media integrity check failed: {exc}")

    # Whole lines of a capsule-root stream that are not JSON objects -- a record
    # glued onto a partial one, or an interrupted record a later append moved
    # off the final line. In a strict stream it is an error (see
    # _strict_stream_errors); elsewhere it stays advisory, because those
    # readers skip such a line. An unterminated final line is not counted
    # here: the torn-stream check above reports it. lineage.jsonl has its own
    # per-line check above. Bounded by streams_to_check (at most 64), and what it
    # leaves out, or what cannot be read, is said: silence would read as whole.
    errors.extend(_strict_stream_errors(capsule_dir))
    stream_warnings: list[str] = []
    lost_lines = 0
    all_read = True
    names, left_out = streams_to_check(capsule_dir)
    if left_out is not None:
        all_read = False
        stream_warnings.append(
            f"{left_out}. Whether the record of this run is complete is not known"
        )
    for name in names:
        if name in STRICT_STREAM_FILES:
            continue
        count, numbers, unreadable = scan_lines(capsule_dir, name, torn_too=False)
        if unreadable is not None:
            all_read = False
            stream_warnings.append(
                f"{name}: present but could not be read ({unreadable}). "
                "The record of this run is not complete"
            )
            continue
        if count:
            lost_lines += count
            more = f" and {count - len(numbers)} more" if count > len(numbers) else ""
            stream_warnings.append(
                f"{name}: {count} line(s) are not valid JSON objects "
                f"(first at line {numbers[0]}). "
                f"Not read: line(s) {', '.join(map(str, numbers))}{more}. "
                "The record of this run is not complete"
            )

    _emit_capsule_validated(capsule_dir, errors)

    for stream_warning in stream_warnings:
        console.print(f"[yellow]⚠[/yellow] {safe(stream_warning)}", soft_wrap=True)

    if errors:
        for err in errors:
            console.print(f"[red]✗[/red] {safe(err)}")
        raise typer.Exit(code=1)

    manifest = _bounded_yaml.safe_load(
        read_required_capsule_member(capsule_dir / "capsule.yaml", operation="nova validate")
        or ""
    )

    # ADR-0126: advisory warning (never an error) for a deployment_environment
    # value outside the conventional set — custom environments are legitimate.
    deployment_environment = manifest.get("deployment_environment")
    if isinstance(deployment_environment, str):
        from novafabric.capture.deployment_env import unconventional_warning

        warning = unconventional_warning(deployment_environment)
        if warning is not None:
            console.print(f"[yellow]⚠[/yellow] {safe(warning)}")

    short = ""
    if lost_lines:
        short = f"  not complete: {lost_lines} line(s) not read"
    elif not all_read:
        short = "  not known to be complete: not every stream was read"
    console.print(
        f"[green]✓[/green] Valid capsule: {safe(manifest.get('run_id'))}  "
        f"status={safe(manifest.get('status'))}"
        + short,
        soft_wrap=True,
    )


def _validate_replay(replay_dir: Path) -> None:
    errors: list[str] = []

    _validate_artifacts(replay_dir, _REPLAY_SCHEMAS, errors)

    if errors:
        for err in errors:
            console.print(f"[red]✗[/red] {safe(err)}")
        raise typer.Exit(code=1)

    result = _bounded_yaml.safe_load(
        read_required_capsule_member(
            replay_dir / "replay_result.yaml", operation="nova validate"
        )
        or ""
    )
    console.print(
        f"[green]✓[/green] Valid replay result: {safe(result.get('replay_id'))}  "
        f"mode={safe(result.get('mode'))}  status={safe(result.get('status'))}"
    )


def _validate_tool_schemas(
    capsule_dir: Path, *, fail_on_violation: bool, write: bool
) -> None:
    """ADR-0128: report tool-call conformance against declared *_schema_ref."""
    from novafabric.capture.schema_validation import (
        VerdictsNotWrittenError,
        validate_capsule_tool_calls,
        write_back_verdicts,
    )

    if write:
        from novafabric.audit._rewrite import RewriteUnrecordedError
        from novafabric.capsule._manifest_write import SealedCapsuleError

        try:
            annotated = write_back_verdicts(capsule_dir)
        except (SealedCapsuleError, VerdictsNotWrittenError) as exc:
            console.print(
                f"[red]✗[/red] --write refused: {safe(exc)}", markup=True, highlight=False
            )
            raise typer.Exit(code=1) from None
        except RewriteUnrecordedError as exc:  # changed; the record is in the message
            console.print(f"[red]✗[/red] {safe(exc)}", highlight=False, soft_wrap=True)
            raise typer.Exit(code=1) from None
        console.print(
            f"[green]✓[/green] backfilled schema_validation verdicts "
            f"on {escape(annotated)} record(s)"
        )

    report = validate_capsule_tool_calls(capsule_dir)
    console.print(f"tool-calls.jsonl: {escape(report.total)} records")
    if report.unparseable:
        # Never silently omitted: these lines were not checked at all.
        console.print(
            f"  [yellow]![/yellow] {safe(report.unparseable)} unparseable line(s), not checked"
        )
    console.print(
        f"  schema-checked   : {escape(report.checked)}   "
        f"({escape(report.no_schema)} had no schema_ref → null)"
    )
    console.print(
        f"  arguments_valid  : {escape(report.arguments_valid)}/{escape(report.arguments_checked)}"
    )
    result_line = f"  result_valid     : {report.result_valid}/{report.result_checked}"
    if report.violations:
        result_line += f"   [red]✗[/red] {len(report.violations)} violation(s)"
    console.print(result_line)
    if report.unresolved:
        console.print(
            f"  [yellow]![/yellow] {escape(report.unresolved)} record(s) had an "
            "unresolvable schema_ref (verdict null)"
        )
    if report.not_checked:
        console.print(
            f"  [yellow]![/yellow] {safe(report.not_checked)} record(s) not checked: "
            "schema validation did not finish"
        )
    if report.recorded_violations:
        console.print(
            f"  [red]✗[/red] {safe(report.recorded_violations)} record(s) hold a "
            "violation recorded at capture that could not be checked again"
        )
    for violation in report.violations:
        console.print(
            f"  [red]✗[/red] {safe(violation['tool_name'])} "
            f"({safe(violation['tool_call_id'])}):"
        )
        for err in violation["errors"]:
            console.print(
                f"      {safe(err['target'])} {safe(err['path'])}: {safe(err['message'])}"
            )
    gate = (
        "exit 1 on violation, unfinished check or unparseable line" if fail_on_violation
        else "report-only; exit 0"
    )
    console.print(
        f"conformance: {escape(report.payloads_valid)}/{escape(report.payloads_checked)} "
        f"checked payloads valid ({escape(gate)})"
    )
    # A74: under the gate an unparseable line is a violation. A record the
    # gate could not read must not pass it (A23: never True for the unchecked).
    if fail_on_violation and (
        report.violations
        or report.recorded_violations
        or report.not_checked
        or report.unparseable
    ):
        raise typer.Exit(code=1)


def validate_cmd(
    spec_file: str = typer.Argument(
        ..., help="Path to asset YAML spec, capsule directory, or replay directory"
    ),
    schemas: bool = typer.Option(
        False,
        "--schemas",
        help="Also validate each tool call's arguments/result against its declared "
        "*_schema_ref JSON Schemas and report conformance (ADR-0128; "
        "capsule directories only; report-only by default).",
    ),
    fail_on_schema_violation: bool = typer.Option(
        False,
        "--fail-on-schema-violation",
        help="With --schemas: exit non-zero if any checked payload violates its "
        "schema, or any tool-calls.jsonl line cannot be parsed (CI gate).",
    ),
    write: bool = typer.Option(
        False,
        "--write",
        help="With --schemas: persist the computed schema_validation verdicts back "
        "into tool-calls.jsonl (backfill capsules captured before ADR-0128).",
    ),
) -> None:
    """Validate a run capsule, a replay directory or an asset YAML spec file.

    An asset spec gets the same schema and field checks as `nova register`, and
    nothing is written to the registry. Use in CI to gate spec files before
    merging.

    For a capsule directory, a required file that is present but unusable (a link, FIFO or
    directory) is a validation error (exit 1); it is never read through or
    waited on. So is a capsule whose capture stopped part way: a directory with
    capsule streams but no capsule.yaml, or a capsule.yaml that still carries
    metadata.capture_incomplete (nova capture was killed, or a write failed),
    and so is a JSONL stream whose last line is a partial record (a write cut
    short, e.g. with the disk full). A whole line that is not valid JSON is an
    error in the strict streams scores.jsonl, comments.jsonl, attestations.jsonl
    and lineage.jsonl, as is a strict stream present but unreadable, and a
    warning (exit 0) in any other capsule-root JSONL stream. The check is for
    JSON only: a valid JSON line that is not a valid record still passes.

    Scores written after a capsule was sealed are in the score store
    ($NOVAFABRIC_HOME/scores), not in the capsule, and are not checked here.

    Scope: one capsule, replay directory or spec file.

    \b
    Examples:
      # Validate a captured run
      nova validate <run-id>

      # Validate a spec
      nova validate assets/my-agent.yaml

      # Use in CI (exits non-zero on failure)
      nova validate assets/my-agent.yaml && echo "Spec is valid"

      # Tool-call schema conformance report (ADR-0128)
      nova validate --schemas .novafabric/runs/<run-id>/
    """
    # A bare run id means the capsule of that id. Only consulted when the reference
    # is not already a usable path, so every existing invocation is untouched — an
    # asset spec, a capsule directory and a replay directory all still win outright.
    # The resolver gets the argument as typed: `Path` drops the "./" that makes it a path.
    target = Path(spec_file)
    if not target.exists():
        try:
            target = resolve_capsule_ref(spec_file)
        except AmbiguousCapsuleRefError as exc:
            # An id that names two capsules is an answer, not a miss: falling
            # through to "File not found" would hide which copies collided.
            console.print(str(exc), style="red", markup=False)
            raise typer.Exit(code=1) from exc
        except UnfinishedCapsuleRefError as exc:
            target = exc.path  # reported below, as the same run named by its path is
        except CapsuleRefError:
            pass  # not a run id either — report it as a spec path below

    # A gate flag that cannot act must not pass silently: a CI step written as
    # `nova validate CAP --fail-on-schema-violation` never gated (review cli-b-21).
    if not schemas and (fail_on_schema_violation or write):
        flag = "--fail-on-schema-violation" if fail_on_schema_violation else "--write"
        console.print(f"[red]✗[/red] {escape(flag)} applies only with --schemas")
        raise typer.Exit(code=2)

    if _is_replay_dir(target):
        _validate_replay(target)
        return

    if _is_capsule_dir(target):
        _validate_capsule(target)
        if schemas:
            _validate_tool_schemas(
                target,
                fail_on_violation=fail_on_schema_violation,
                write=write,
            )
        return

    if schemas:
        console.print(
            "[red]✗[/red] --schemas requires a capsule directory "
            "(a directory containing capsule.yaml)"
        )
        raise typer.Exit(code=2)

    if target.is_dir():
        _not_a_capsule_dir(target)

    try:
        spec = validate_spec(target)
        console.print(
            f"[green]✓[/green] Valid {escape(spec.asset_type.value)} spec: "
            f"{safe(spec.name)}@{safe(spec.version)}"
        )
    except SpecValidationError as exc:
        print_spec_error(console, target, exc)
        raise typer.Exit(code=1)
