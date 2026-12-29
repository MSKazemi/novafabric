"""Tool-call schema validation — the ADR-0128 record-only enforcement pass.

The tool-call format has always *declared* where a tool's contract lives
(`arguments_schema_ref` / `result_schema_ref`, see
``the private design/spec/tool-call-v1.md``) without enforcing it. This module turns a
present schema_ref into a recorded ``schema_validation`` verdict block
(``the private design/spec/toolcall-schema-validation-v0.md``):

- **Record-only.** A validation failure is recorded in the verdict's
  ``errors[]`` and is NEVER raised into the captured application.
- **Local-only resolution.** Relative refs resolve inside the capsule
  directory, read without following a link (:mod:`novafabric._capsule_fs`).
  Absolute local paths are allowed **at capture only**, where the recorded
  application declares its own schema. Re-validating a stored capsule
  (``nova validate --tool-schemas``, replay drift) is reading input someone
  else wrote: there an absolute ref resolves only inside NovaFabric's packaged
  ``schemas/`` directory and is otherwise ``schema-unresolved``, so a capsule
  cannot make the reader parse an arbitrary local file. ``http(s)://`` refs are never
  fetched (offline rule) and are recorded as ``schema-unresolved``. The same
  rule holds for ``$ref`` / ``$dynamicRef`` *inside* a loaded schema: only
  refs within the schema document and the bundled JSON Schema meta-schemas
  resolve (:mod:`novafabric._jsonschema_offline`); a ref to any other URI —
  ``http(s)://``, ``file://``, or relative to a remote ``$id`` — is never
  retrieved, and the target's verdict is ``null`` with one
  ``schema-unresolved`` error (no partial violations are kept).
- **Time-bounded re-validation.** A schema read from a stored capsule is
  evaluated in a child process that is killed at a deadline
  (:mod:`novafabric.capture._schema_worker`). A check that does not finish is
  ``null`` with one ``schema-unresolved`` error and is reported as not checked.
  At capture the application's own schema is evaluated in process.
- **Bounded.** ``errors[]`` is capped (default 50) with a synthetic
  ``truncated`` entry; schema files are size-capped; messages are
  secret-sanitized before entering the capsule.
- **Three-valued.** ``arguments_valid`` / ``result_valid`` are ``true``,
  ``false``, or ``null`` ("no schema declared" / "could not be checked") —
  ``null`` is never a failure.
"""
from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    open_capsule_file_for_write,
    read_capsule_file,
    read_capsule_text_or_none,
)
from novafabric._lines import split_lines
from novafabric.capture._schema_worker import (
    BUDGET_USED_UP,
    SchemaCheckNotRun,
    SchemaSandbox,
)
from novafabric.capture._tool_codec import is_withheld_tool_record

VALIDATOR_ID = "jsonschema/2020-12"
MAX_ERRORS = 50
MAX_SCHEMA_BYTES = 1_048_576  # 1 MiB per referenced schema file
_MAX_MESSAGE_CHARS = 500
_UNRESOLVED_KEYWORD = "schema-unresolved"
_ABORTED_PREFIX = "validation aborted"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _sanitize(message: str) -> str:
    """Secret-sanitize an error message before it enters the capsule."""
    from novafabric.otel.content_bridge import redact_text

    return redact_text(message)[:_MAX_MESSAGE_CHARS]


def _mask_instance(error: Any) -> str:
    """The message of a validation *error* with the value it quotes redacted as the
    field it came from: a rule that needs a key name misses the value alone."""
    from novafabric.capture.secrets import redact_json_strings

    names = [part for part in error.absolute_path if isinstance(part, str)]
    if names:
        shown = next(iter(redact_json_strings({names[-1]: error.instance}).values()))
    else:
        shown = redact_json_strings(error.instance)
    return str(error.message).replace(repr(error.instance), repr(shown))


def _packaged_schema_dir() -> Path:
    return (Path(__file__).resolve().parents[1] / "schemas").resolve()


def _read_relative(ref: str, base_dir: Path) -> tuple[bytes | None, str | None]:
    """Read *ref* inside *base_dir*: no ``..``, no link, no FIFO, size-capped."""
    try:
        raw = read_capsule_file(
            base_dir, ref, max_bytes=MAX_SCHEMA_BYTES, operation="schema validation"
        )
    except ValueError:
        return None, f"relative schema_ref escapes the capsule directory: {ref}"
    except CapsuleFileTooLargeError:
        return None, f"schema file exceeds {MAX_SCHEMA_BYTES} bytes: {ref}"
    except CapsuleEntryError:
        return None, f"schema_ref is a link or not a regular file (never followed): {ref}"
    except FileNotFoundError:
        return None, f"schema file not found: {ref}"
    except OSError as exc:
        return None, f"schema unreadable ({type(exc).__name__}): {ref}"
    return raw, None


def _read_absolute(path: Path, ref: str, *, trusted: bool) -> tuple[bytes | None, str | None]:
    """Read an absolute *ref*: anywhere when *trusted* (capture), else packaged schemas only."""
    if not trusted:
        resolved = path.resolve()
        if ".." in path.parts or not resolved.is_relative_to(_packaged_schema_dir()):
            return None, (
                "absolute schema_ref is not read when re-validating a stored capsule "
                f"(only the capsule and the packaged schemas are): {ref}"
            )
        path = resolved
    try:
        if not path.is_file():
            return None, f"schema file not found: {ref}"
        if path.stat().st_size > MAX_SCHEMA_BYTES:
            return None, f"schema file exceeds {MAX_SCHEMA_BYTES} bytes: {ref}"
        return path.read_bytes(), None
    except OSError as exc:
        return None, f"schema unreadable ({type(exc).__name__}): {ref}"


def _load_schema(ref: str, base_dir: Path, *, trusted: bool = True) -> tuple[Any, str | None]:
    """:func:`_load_sized_schema` without the size."""
    schema, problem, _ = _load_sized_schema(ref, base_dir, trusted=trusted)
    return schema, problem


def _load_sized_schema(
    ref: str, base_dir: Path, *, trusted: bool = True
) -> tuple[Any, str | None, int]:
    """Resolve *ref* to a parsed JSON Schema. Local-only; never the network.

    *trusted* is True at capture (the recorded application declared the ref)
    and False when re-validating a stored capsule; see the module docstring.
    Returns ``(schema, None, file size)`` on success or ``(None, reason, 0)``
    when the ref cannot be resolved. Never raises.
    """
    if ref.startswith(("http://", "https://")):
        return None, f"network schema refs are not fetched (offline-only): {ref}", 0
    if "\x00" in ref:
        # os.lstat (inside Path.resolve) raises ValueError, not OSError, on an
        # embedded NUL: an absolute one escaped compute_verdict and crashed
        # `nova validate --schemas` on a capsule that recorded such a ref.
        return None, "schema_ref contains a NUL byte (not a file path)", 0
    path = Path(ref)
    if path.is_absolute():
        raw, problem = _read_absolute(path, ref, trusted=trusted)
    else:
        raw, problem = _read_relative(ref, base_dir)
    if raw is None:
        return None, problem, 0
    try:
        schema = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        # RecursionError: a deeply nested schema file (well under the 1 MiB cap).
        # Uncaught, it crashed `nova validate --schemas`, and at capture the
        # record silently got no verdict at all — as if no schema was declared.
        return None, f"schema unreadable ({type(exc).__name__}): {ref}", 0
    if not isinstance(schema, (dict, bool)):
        return None, f"schema is not a JSON Schema object: {ref}", 0
    return schema, None, len(raw)


def _has_regex_keyword(schema: Any) -> bool:
    """Whether ``pattern`` or ``patternProperties`` is a key anywhere in *schema*.

    Every object and array is walked, since a ``$ref`` can point at any of them.
    A property that merely has one of these names counts too.
    """
    pending = [schema]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if "pattern" in node or "patternProperties" in node:
                return True
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)
    return False


@dataclass(frozen=True)
class _Loaded:
    """A schema_ref resolved for a check: the schema, or why it is not evaluated."""

    schema: Any = None
    problem: str | None = None
    #: The schema has a regex keyword and this pass does not evaluate those.
    skipped: bool = False


def _load_for_check(
    ref: str, base_dir: Path, *, trusted: bool, skip_regex: bool,
    sandbox: SchemaSandbox | None,
) -> _Loaded | None:
    """Load *ref*, once per pass when there is a *sandbox* to hold it.

    Reading, parsing and walking a schema count against the pass's time budget.
    None: the budget is used up and *ref* has not been loaded.
    """
    if sandbox is not None:
        kept: _Loaded | None = sandbox.kept(ref)
        if kept is not None:
            return kept
        if sandbox.out_of_time:
            return None
    started = time.monotonic()
    schema, problem, size = _load_sized_schema(ref, base_dir, trusted=trusted)
    if schema is None:
        loaded, size = _Loaded(problem=problem or "schema unresolved"), 0
    elif skip_regex and _has_regex_keyword(schema):
        loaded, size = _Loaded(skipped=True), 0
    else:
        loaded = _Loaded(schema=schema)
    if sandbox is not None:
        sandbox.charge(time.monotonic() - started)
        sandbox.keep(ref, loaded, size)
    return loaded


def _unresolved(target: str, message: str) -> dict[str, Any]:
    return {
        "target": target,
        "path": "$",
        "message": _sanitize(message),
        "keyword": _UNRESOLVED_KEYWORD,
    }


def _evaluate(
    schema: Any, payload: Any, target: str, redact_instance: bool, limit: int
) -> dict[str, Any]:
    """Validate *payload* against *schema*: at most *limit* violations, as plain data.

    Returns ``{"found": [...], "truncated": bool}``, ``{"unresolved_ref": str}``
    or ``{"aborted": str}``. Never raises.
    """
    found: list[dict[str, Any]] = []
    truncated = False
    try:
        import jsonschema  # type: ignore[import-untyped]

        from novafabric._jsonschema_offline import SchemaRefUnresolved, offline_validator

        try:
            # Never retrieves a $ref: only refs inside the schema document and the
            # bundled meta-schemas resolve (offline rule — no http(s)://, no file://).
            validator = offline_validator(schema, format_checker=jsonschema.FormatChecker())
            for err in validator.iter_errors(payload):
                if len(found) >= limit:
                    truncated = True
                    break
                found.append({
                    "target": target,
                    "path": str(err.json_path),
                    "message": _sanitize(
                        _mask_instance(err) if redact_instance else err.message
                    ),
                    "keyword": str(err.validator) if err.validator else "unknown",
                })
        except SchemaRefUnresolved as exc:
            return {"unresolved_ref": _sanitize(str(exc))}
    except Exception as exc:  # noqa: BLE001 — record-only; never raise
        return {"aborted": _sanitize(f"({type(exc).__name__}): {exc}")}
    return {"found": found, "truncated": truncated}


def _check_target(
    payload: Any,
    ref: str,
    target: str,
    base_dir: Path,
    errors: list[dict[str, Any]],
    *,
    trusted: bool = True,
    redact_instance: bool = False,
    skip_regex: bool = False,
    sandbox: SchemaSandbox | None = None,
    not_checked: list[str] | None = None,
) -> bool | None:
    """Validate *payload* against the schema at *ref*, appending SchemaErrors.

    Returns True (conforms), False (violations recorded), or None
    (schema unresolved — recorded with keyword ``schema-unresolved``).
    With a *sandbox* the schema is evaluated in its child process. With
    *skip_regex* a schema with a regex keyword is not evaluated at all. A check
    that was skipped or did not finish adds *ref* to *not_checked*.
    Never raises.
    """
    loaded = _load_for_check(
        ref, base_dir, trusted=trusted, skip_regex=skip_regex, sandbox=sandbox
    )
    if loaded is None:
        reply: dict[str, Any] = {"aborted": f": {BUDGET_USED_UP}"}
    elif loaded.problem is not None:
        errors.append(_unresolved(target, loaded.problem))
        return None
    elif loaded.skipped:
        if not_checked is not None:
            not_checked.append(ref)
        return None
    else:
        request = {
            "schema": loaded.schema,
            "payload": payload,
            "target": target,
            "redact_instance": redact_instance,
            "limit": max(MAX_ERRORS - len(errors), 0),
        }
        try:
            reply = _evaluate(**request) if sandbox is None else sandbox.evaluate(request)
        except SchemaCheckNotRun as exc:
            reply = {"aborted": f": {exc}"}
    if "aborted" in reply:
        errors.append(_unresolved(target, f"{_ABORTED_PREFIX} {reply['aborted']}"))
        if not_checked is not None:
            not_checked.append(ref)
        return None
    # A pass cut short by an unresolved $ref is a ``null`` verdict and carries
    # none of the violations found before the ref was reached.
    if "unresolved_ref" in reply:
        errors.append(_unresolved(
            target,
            "$ref not retrieved (offline-only; refs outside the schema "
            f"document are never fetched): {reply['unresolved_ref']}",
        ))
        return None
    found, truncated = reply["found"], reply["truncated"]
    errors.extend(found)
    if truncated:
        errors.append({
            "target": target,
            "path": "$",
            "message": f"error list truncated at {MAX_ERRORS}",
            "keyword": "truncated",
        })
    return not found and not truncated


def compute_verdict(
    record: dict[str, Any], schema_base_dir: Path, *, trusted: bool = True,
    redact_instance: bool = False, skip_regex: bool = False,
    sandbox: SchemaSandbox | None = None, not_checked: list[str] | None = None,
) -> dict[str, Any] | None:
    """Compute the ``schema_validation`` verdict block for a tool-call record.

    Returns ``None`` when the record declares no schema at all — today's
    behavior is then byte-identical (no block is attached). When the tool
    errored (``status != success``), validation of ``result`` is skipped and
    ``result_valid`` is ``None`` per the spec. A record whose content a content
    policy withheld has nothing to check, so it gets no verdict. Never raises.

    When not *trusted*, schemas are evaluated in a child process: pass one
    *sandbox* for a whole pass, or one is made for this record. *skip_regex*
    and *not_checked* are as in :func:`_check_target`.
    """
    if is_withheld_tool_record(record):
        return None
    raw_args_ref = record.get("arguments_schema_ref")
    raw_result_ref = record.get("result_schema_ref")
    args_ref: str | None = (
        raw_args_ref if isinstance(raw_args_ref, str) and raw_args_ref else None
    )
    result_ref: str | None = (
        raw_result_ref if isinstance(raw_result_ref, str) and raw_result_ref else None
    )
    if args_ref is None and result_ref is None:
        return None
    if sandbox is None and not trusted:
        with SchemaSandbox() as own:
            return compute_verdict(
                record, schema_base_dir, trusted=False, redact_instance=redact_instance,
                skip_regex=skip_regex, sandbox=own, not_checked=not_checked,
            )

    errors: list[dict[str, Any]] = []
    arguments_valid: bool | None = None
    result_valid: bool | None = None
    # A record that does not hold the value (an import) has nothing to judge: null.
    if args_ref is not None and "arguments" in record:
        arguments_valid = _check_target(
            record.get("arguments"), args_ref, "arguments", schema_base_dir, errors,
            trusted=trusted, redact_instance=redact_instance, skip_regex=skip_regex,
            sandbox=sandbox, not_checked=not_checked,
        )
    if (result_ref is not None and "result" in record
            and record.get("status", "success") == "success"):
        result_valid = _check_target(
            record.get("result"), result_ref, "result", schema_base_dir, errors,
            trusted=trusted, redact_instance=redact_instance, skip_regex=skip_regex,
            sandbox=sandbox, not_checked=not_checked,
        )
    return {
        "arguments_valid": arguments_valid,
        "result_valid": result_valid,
        "validator": VALIDATOR_ID,
        "errors": errors,
        "checked_at": _now(),
        "arguments_schema_ref": args_ref,
        "result_schema_ref": result_ref,
    }


def annotate_tool_call(record: dict[str, Any], schema_base_dir: Path) -> None:
    """Attach a ``schema_validation`` verdict to *record* in place.

    No-op when no schema_ref is declared or a verdict is already present.
    Never raises — capture must never block or lose the workload's record.
    """
    try:
        if "schema_validation" in record:
            return
        verdict = compute_verdict(record, schema_base_dir)
        if verdict is not None:
            record["schema_validation"] = verdict
    except Exception:  # noqa: BLE001 — record-only; never raise into capture
        return


def _is_violation(verdict: dict[str, Any] | None) -> bool:
    return verdict is not None and (
        verdict.get("arguments_valid") is False or verdict.get("result_valid") is False
    )


@dataclass
class CapsuleToolSchemaReport:
    """Conformance summary over a capsule's tool-calls.jsonl (ADR-0128 P3)."""

    total: int = 0
    #: Non-blank tool-calls.jsonl lines that are not a JSON object (truncated,
    #: corrupt, nested too deeply, or a non-object value). They are not in
    #: ``total`` and were never checked; a report must say so, not omit them.
    unparseable: int = 0
    no_schema: int = 0
    arguments_checked: int = 0
    arguments_valid: int = 0
    result_checked: int = 0
    result_valid: int = 0
    unresolved: int = 0
    #: Records with a check that did not finish (also counted in ``unresolved``).
    not_checked: int = 0
    violations: list[dict[str, Any]] = field(default_factory=list)
    #: Records that hold a ``False`` verdict from capture which this pass could not
    #: redo. Not in ``violations``; a gate must not pass over them.
    recorded_violations: int = 0
    verdicts: list[dict[str, Any] | None] = field(default_factory=list)

    @property
    def checked(self) -> int:
        return self.total - self.no_schema

    @property
    def payloads_checked(self) -> int:
        return self.arguments_checked + self.result_checked

    @property
    def payloads_valid(self) -> int:
        return self.arguments_valid + self.result_valid


def _read_tool_calls_counted(capsule_dir: Path) -> tuple[list[dict[str, Any]], int]:
    """``(records, unparseable)``: the JSON-object lines, and how many non-blank lines were not."""
    records: list[dict[str, Any]] = []
    unparseable = 0
    text = read_capsule_text_or_none(
        capsule_dir, "tool-calls.jsonl", operation="schema validation"
    )
    if text is None:
        return records, unparseable
    for line in split_lines(text):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except (json.JSONDecodeError, RecursionError):
            unparseable += 1
            continue
        if isinstance(parsed, dict):
            records.append(parsed)
        else:
            unparseable += 1
    return records, unparseable


def _read_tool_calls(capsule_dir: Path) -> list[dict[str, Any]]:
    return _read_tool_calls_counted(capsule_dir)[0]


def validate_capsule_tool_calls(capsule_dir: Path) -> CapsuleToolSchemaReport:
    """Re-validate every tool call in a capsule against its declared schemas.

    Lines that are not a JSON object are counted in ``unparseable``, never
    silently dropped from the report.
    """
    report = CapsuleToolSchemaReport()
    records, report.unparseable = _read_tool_calls_counted(capsule_dir)
    sandbox = SchemaSandbox()
    for record in records:
        report.total += 1
        unfinished: list[str] = []
        verdict = compute_verdict(
            record, capsule_dir, trusted=False, sandbox=sandbox, not_checked=unfinished
        )
        report.not_checked += bool(unfinished)
        report.verdicts.append(verdict)
        report.recorded_violations += _violation_not_redone(
            verdict, record.get("schema_validation")
        )
        if verdict is None:
            report.no_schema += 1
            continue
        for target_field, checked_attr, valid_attr in (
            ("arguments_valid", "arguments_checked", "arguments_valid"),
            ("result_valid", "result_checked", "result_valid"),
        ):
            value = verdict[target_field]
            if value is not None:
                setattr(report, checked_attr, getattr(report, checked_attr) + 1)
                if value:
                    setattr(report, valid_attr, getattr(report, valid_attr) + 1)
        if any(e.get("keyword") == _UNRESOLVED_KEYWORD for e in verdict["errors"]):
            report.unresolved += 1
        if _is_violation(verdict):
            report.violations.append({
                "tool_call_id": record.get("tool_call_id"),
                "tool_name": record.get("tool_name"),
                "arguments_valid": verdict["arguments_valid"],
                "result_valid": verdict["result_valid"],
                "errors": verdict["errors"],
            })
    sandbox.close()
    return report


def _violation_not_redone(verdict: dict[str, Any] | None, stored: Any) -> bool:
    """Whether *stored* records a violation that *verdict* neither confirms nor refutes.

    Capture honours an absolute schema_ref and a re-check does not (module docstring),
    so the recorded verdict can be the only one there is.
    """
    return isinstance(stored, dict) and any(
        stored.get(f"{target}_valid") is False
        and (verdict is None or verdict[f"{target}_valid"] is None)
        for target in ("arguments", "result")
    )


def _keep_undecided(verdict: dict[str, Any], stored: Any) -> bool | None:
    """Carry over the *stored* verdict of each target the recheck could not decide.

    Returns None when none had to be kept, else whether *verdict* still holds
    something the recheck established.
    """
    if not isinstance(stored, dict):
        return None
    kept = [
        target for target in ("arguments", "result")
        if isinstance(stored.get(f"{target}_valid"), bool)
        and verdict[f"{target}_valid"] is None
    ]
    if not kept:
        return None
    rechecked = any(
        verdict[f"{target}_valid"] is not None for target in ("arguments", "result")
    )
    for target in kept:
        verdict[f"{target}_valid"] = stored[f"{target}_valid"]
    old_errors = stored.get("errors")
    verdict["errors"] = [e for e in verdict["errors"] if e.get("target") not in kept] + [
        e for e in (old_errors if isinstance(old_errors, list) else [])
        if isinstance(e, dict) and e.get("target") in kept
    ]
    # The block claims to be no newer than its oldest verdict.
    verdict["checked_at"] = stored.get("checked_at", verdict["checked_at"])
    return rechecked


class VerdictsNotWrittenError(Exception):
    """The verdicts could not be stored; nothing was changed."""


@contextmanager
def _recorded_tool_call_change(capsule_dir: Path, annotated: int) -> Iterator[None]:
    """Refuse a held capsule; else leave one audit entry for the change made in the block."""
    from novafabric.audit._rewrite import (  # noqa: PLC0415 - capture never needs these
        RewriteNotRecordableError,
        recorded_rewrite,
    )
    from novafabric.capsule._held import replace_blocked  # noqa: PLC0415

    blocked = replace_blocked(capsule_dir / "tool-calls.jsonl", capsule=capsule_dir)
    if blocked is not None:
        raise VerdictsNotWrittenError(f"{blocked} Nothing was changed.")
    # The entry is filed under the directory's name, which ``.`` does not say.
    capsule = capsule_dir if capsule_dir.name not in ("", "..") else capsule_dir.resolve()
    old = read_capsule_file(capsule_dir, "tool-calls.jsonl", operation="nova validate --write")
    try:
        with recorded_rewrite(
            capsule, command="nova validate --schemas --write", actor="cli-user"
        ) as details:
            details["replaced_tool_calls_sha256"] = hashlib.sha256(old).hexdigest()
            details["records_annotated"] = annotated
            yield
    except RewriteNotRecordableError as exc:
        raise VerdictsNotWrittenError(f"nothing was changed: {exc}") from exc


def write_back_verdicts(capsule_dir: Path) -> int:
    """Persist computed verdicts into tool-calls.jsonl (``--write`` backfill).

    Only a line that gains a verdict is rewritten; every other line — a record
    without a schema_ref, a truncated line, a non-object line — is kept
    byte-for-byte, and the file is not written at all when no record was
    annotated (review capture-runners-17: the backfill used to rewrite the file
    from the parsed records alone, deleting every line it could not parse).
    Returns the number of records annotated (existing verdicts are recomputed
    and replaced). A recheck that cannot decide a target (unresolved or
    unfinished) keeps its stored verdict and errors; a record with nothing newly
    established is not rewritten.

    The change follows legal holds and WORM locks and leaves one ``capsule.rewrite`` audit
    entry, as every change of a stored capsule in place does.

    Raises:
        VerdictsNotWrittenError: a hold or lock covers the capsule or cannot be read, or
            the audit log cannot take the entry.
        RewriteUnrecordedError: the verdicts were written and the entry could not be; the
            message holds the record.
        SealedCapsuleError: the capsule is NovaSeal-sealed; its tool calls are
            covered by ``evidence_digests`` and are never rewritten in place.
        CapsuleLinkError: ``tool-calls.jsonl`` is a symlink at write time; it
            is never written through.
    """
    from novafabric.capsule._manifest_write import SealedCapsuleError, is_sealed
    from novafabric.capsule._relist import relisted

    if is_sealed(capsule_dir):
        raise SealedCapsuleError(
            "the capsule is sealed: backfilling verdicts would change tool-calls.jsonl, "
            "which its seal covers, and `nova verify` would then fail. "
            "Run `nova validate --schemas` without --write for the report."
        )
    text = read_capsule_text_or_none(
        capsule_dir, "tool-calls.jsonl", operation="nova validate --write"
    )
    if text is None:
        return 0
    annotated = 0
    lines: list[str] = []
    sandbox = SchemaSandbox()
    for line in split_lines(text):
        try:
            record = json.loads(line) if line.strip() else None
        except (json.JSONDecodeError, RecursionError):
            record = None  # kept byte-for-byte below
        verdict = (
            compute_verdict(record, capsule_dir, trusted=False, sandbox=sandbox)
            if isinstance(record, dict) else None
        )
        if verdict is None:
            lines.append(line)
            continue
        assert isinstance(record, dict)  # a verdict is computed only for an object
        if _keep_undecided(verdict, record.get("schema_validation")) is False:
            lines.append(line)
            continue
        record["schema_validation"] = verdict
        annotated += 1
        lines.append(json.dumps(record, separators=(",", ":")))
    sandbox.close()
    if annotated:
        # Never through a link, even one planted after the read above.
        with (
            _recorded_tool_call_change(capsule_dir, annotated),
            relisted(capsule_dir / "tool-calls.jsonl"),
            open_capsule_file_for_write(
                capsule_dir, "tool-calls.jsonl", mode="w", operation="nova validate --write"
            ) as fh,
        ):
            fh.write(("\n".join(lines) + "\n").encode("utf-8"))
    return annotated


def revalidate_tool_calls(
    tool_calls: list[dict[str, Any]], capsule_dir: Path,
    *, skip_regex: bool = False, not_checked: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Replay-time re-validation: return drift findings (ADR-0128 D2/P4).

    A drift finding is a stored tool call whose ``arguments``/``result`` no
    longer conform to its *current* referenced schema. Unresolved schemas are
    ``null`` verdicts, not drift. *skip_regex* and *not_checked* are as in
    :func:`_check_target`; a caller must not report a non-empty *not_checked* as
    no drift.
    Never raises.
    """
    drift: list[dict[str, Any]] = []
    sandbox = SchemaSandbox()
    for record in tool_calls:
        try:
            verdict = compute_verdict(
                record, capsule_dir, trusted=False, redact_instance=True,
                skip_regex=skip_regex, sandbox=sandbox, not_checked=not_checked,
            )
        except Exception:  # noqa: BLE001 — replay surfacing must not crash replay
            continue
        if _is_violation(verdict):
            assert verdict is not None
            drift.append({
                "tool_call_id": record.get("tool_call_id"),
                "tool_name": record.get("tool_name"),
                "arguments_valid": verdict["arguments_valid"],
                "result_valid": verdict["result_valid"],
                "errors": verdict["errors"],
            })
    sandbox.close()
    return drift
