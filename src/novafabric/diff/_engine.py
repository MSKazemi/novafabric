from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Literal

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CAPSULE_MANIFEST_NAMES,
    MAX_CAPSULE_MANIFEST_BYTES,
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    open_capsule_file,
    read_at_most,
    read_capsule_file,
    walk_capsule_modes,
)
from novafabric._capsule_incomplete import (
    capsule_streams_present,
    capture_incomplete_note,
    health_report_unwritten,
)
from novafabric._decode_error import without_document
from novafabric._record_limit import TooManyRecordsError, check_record_count
from novafabric.capture._request_digests import read_digests, without_credentials
from novafabric.capture.hooks._bedrock import (
    BEDROCK_CONVERSE_STREAM_SURFACE,
    BEDROCK_CONVERSE_SURFACE,
    BEDROCK_REQUEST_EXT,
)
from novafabric.capture.hooks._ollama import RESPONSE_NOT_RECORDED_EXT
from novafabric.capture.hooks._otel_genai import REQUEST_SETTINGS_EXT
from novafabric.capture.hooks._sdk_streams import API_SURFACE_EXT, REFUSAL_EXT
from novafabric.capture.hooks._tool_call_refs import (
    OTHER_TOOL_CALLS_EXT,
    TOOL_CALLS_DROPPED_EXT,
)
from novafabric.capture.media import compared_request_messages
from novafabric.capture.record_roles import logical_model_calls
from novafabric.diff._align import align_model_calls, align_tool_calls
from novafabric.diff._assets import compare_assets, compare_skill_files
from novafabric.diff._definitions import compare_definitions
from novafabric.diff._first_divergence import StreamComparison, first_divergence
from novafabric.diff._report import DiffReport
from novafabric.diff._shape import (
    YAML_VALUE_WEIGHT,
    TooDeepError,
    TooManyValuesError,
    scan_json_line,
    scan_yaml,
)
from novafabric.diff._wire import is_generic_wire, wire_request_view, wire_response_view
from novafabric.diff._withheld import (
    ADAPTER_STREAMS,
    ERROR_MESSAGE,
    NOT_COMPARABLE_ONE_SIDE,
    NOT_COMPARABLE_OTHER_KEY,
    NOT_COMPARABLE_UNAVAILABLE,
    NOT_RECORDED,
    NOT_REPORTED,
    REPLY_NOT_RECORDED,
    TOOL_CALLS_NOT_RECORDED,
    error_not_compared,
    error_note,
    stream_not_compared,
    stream_note,
)
from novafabric.registry.runs_cache import run_id_of
from novafabric.replay._replayability_summary import health_counts


class CapsuleFileError(ValueError):
    """A capsule entry exists but cannot be read.

    A record stream or an ``outputs/`` entry that cannot be listed or read, or a
    ``capsule.yaml`` / ``env.lock`` that is not readable, not UTF-8, not YAML, or
    YAML whose top level is not a mapping (or, for ``env.lock``, whose compared
    ``python``/``host`` section is not a mapping). The two capsules then cannot
    be compared: ``nova diff`` exits 2 in every output format, gate flag or not,
    and ``GET /api/diff`` answers 422
    (ADR-0303 Amendment 2). Before, the parse error escaped as a traceback,
    which Python exits with 1 — the code reserved for "found a difference".
    A *missing* or empty file is not this error: older capsules lack fields,
    and the diff reads what is there.
    """

    def __init__(self, path: Path, reason: str, *, public_reason: str | None = None) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason
        #: *reason* without any text of an underlying error, for an HTTP answer.
        self.public_reason = public_reason or reason


#: ``_replay_capsule.PLACEHOLDER_EXT``: a replay capsule record for a call the
#: mocked replay did not serve (``live``, ``refused``, ``unmatched``). The replay
#: never recorded that call, so a pair holding one says so.
_REPLAY_PLACEHOLDER = "io.novafabric.replay_placeholder"


def _placeholders(a: dict[str, Any] | None, b: dict[str, Any] | None) -> dict[str, str]:
    """``replay_placeholder_a`` / ``_b`` for whichever side is a placeholder."""
    out: dict[str, str] = {}
    for side, record in (("a", a), ("b", b)):
        kind = _extension(record, _REPLAY_PLACEHOLDER) if record is not None else None
        if isinstance(kind, str):
            out[f"replay_placeholder_{side}"] = kind
    return out


#: The record files a comparison parses, and so what its read limits count.
_CALL_FILES = ("model-calls.jsonl", "tool-calls.jsonl")
_READ_CHUNK = 1 << 20

_HEALTH_FILE = "capture-health.json"
#: Capture writes a report of a few counters; a far larger one is not read.
_MAX_HEALTH_BYTES = 1 << 20


@dataclass(frozen=True)
class ReadLimits:
    """The most one comparison may read and parse of two runs."""

    #: Lines of ``model-calls.jsonl`` and ``tool-calls.jsonl`` that hold something.
    max_records: int = sys.maxsize
    #: Bytes of those files.
    max_bytes: int = sys.maxsize
    #: Values parsed from those files and the two manifests (:mod:`._shape`).
    max_values: int = sys.maxsize
    #: Levels of nesting in any of them.
    max_depth: int = sys.maxsize
    #: Bytes of each ``capsule.yaml`` and ``env.lock``.
    max_manifest_bytes: int = sys.maxsize


Measure = Literal["records", "bytes", "values", "depth", "manifest_bytes", "run_bytes"]


class ComparisonTooLargeError(Exception):
    """What two runs hold exceeds a :class:`ReadLimits`."""

    def __init__(
        self, measure: Measure, limit: int, found: int | None = None, file: str | None = None
    ) -> None:
        super().__init__(f"the comparison exceeds the {measure} limit of {limit}")
        self.measure = measure
        self.limit = limit
        #: The size of the two runs, when it was established before reading stopped.
        self.found = found
        #: The manifest file, for ``manifest_bytes``.
        self.file = file


@contextmanager
def _call_file(capsule: Path, name: str) -> Iterator[BinaryIO | None]:
    """A record file opened without following a link; ``None`` when it is absent.

    Raises:
        CapsuleFileError: the file exists but cannot be read.
    """
    path = capsule / name
    try:
        handle = open_capsule_file(capsule, name, operation="nova diff")
    except FileNotFoundError:
        yield None
        return
    except CapsuleEntryError as exc:
        raise CapsuleFileError(
            path,
            f"cannot be read ({exc}); a link is never followed",
            public_reason="cannot be read; a link is never followed",
        ) from exc
    except OSError as exc:
        raise _unreadable(path, exc) from exc
    with handle:
        try:
            yield handle
        except OSError as exc:
            raise _unreadable(path, exc) from exc


def call_record_bytes(capsule: Path) -> int:
    """The size of the capsule's record files as they stand."""
    total = 0
    for name in _CALL_FILES:
        with _call_file(capsule, name) as handle:
            if handle is not None:
                total += os.fstat(handle.fileno()).st_size
    return total


def count_call_records(capsule: Path, *, max_bytes: int | None = None) -> int:
    """Lines of the capsule's record files that hold something, without parsing them.

    Read a piece at a time, so that neither a large file nor one endless line is
    held in memory.

    Raises:
        ComparisonTooLargeError: more than *max_bytes* were there to read.
        CapsuleFileError: a record file exists but cannot be read.
    """
    count = read = 0
    for name in _CALL_FILES:
        with _call_file(capsule, name) as handle:
            if handle is None:
                continue
            holds_something = False
            while chunk := handle.read(_READ_CHUNK):
                read += len(chunk)
                if max_bytes is not None and read > max_bytes:
                    raise ComparisonTooLargeError("bytes", max_bytes)
                # As _read_jsonl splits: \n, \r\n and a bare carriage return end a line.
                for part in chunk.splitlines(keepends=True):
                    holds_something = holds_something or bool(part.strip())
                    if part.endswith((b"\n", b"\r")):
                        count += holds_something
                        holds_something = False
            count += holds_something
    return count


def check_read_limits(capsule_a: Path, capsule_b: Path, limits: ReadLimits) -> None:
    """Refuse an oversize pair before anything of it is loaded.

    The sizes are looked at first, which reads nothing. This is a check of the
    files as they stand; :meth:`DiffEngine.compare` holds the same limits on
    what it then reads, so a file that grows in between does not get past them.

    Raises:
        ComparisonTooLargeError: the two runs exceed one of *limits*.
        CapsuleFileError: a record file exists but cannot be read.
    """
    size = call_record_bytes(capsule_a) + call_record_bytes(capsule_b)
    if size > limits.max_bytes:
        raise ComparisonTooLargeError("bytes", limits.max_bytes, size)
    records = sum(
        count_call_records(capsule, max_bytes=limits.max_bytes)
        for capsule in (capsule_a, capsule_b)
    )
    if records > limits.max_records:
        raise ComparisonTooLargeError("records", limits.max_records, records)


class _ReadBudget:
    """What one comparison may still read and parse."""

    def __init__(self, limits: ReadLimits) -> None:
        self._limits = limits
        self._bytes_left = limits.max_bytes
        self._records_left = limits.max_records
        self._values_left = limits.max_values
        #: Scanning costs time, so it is skipped when there is nothing to hold it to.
        self._scans = min(limits.max_values, limits.max_depth) < sys.maxsize

    def read(self, path: Path) -> bytes:
        """The file's bytes (empty when it is absent), never more than is left."""
        pieces: list[bytes] = []
        with _call_file(path.parent, path.name) as handle:
            if handle is None:
                return b""
            # One byte past what is left shows that there is more.
            while piece := handle.read(min(_READ_CHUNK, self._bytes_left + 1)):
                self._bytes_left -= len(piece)
                if self._bytes_left < 0:
                    raise ComparisonTooLargeError("bytes", self._limits.max_bytes)
                pieces.append(piece)
        return b"".join(pieces)

    def take_bytes(self, count: int) -> None:
        self._bytes_left -= count
        if self._bytes_left < 0:
            raise ComparisonTooLargeError("bytes", self._limits.max_bytes)

    def take_records(self, count: int) -> None:
        self._records_left -= count
        if self._records_left < 0:
            raise ComparisonTooLargeError("records", self._limits.max_records)

    def check_line(self, line: bytes) -> None:
        """Count a record line's values, before it is parsed."""
        if not self._scans:
            return
        self._values_left -= self._scan(line, self._values_left)

    def check_dropped_line(self, line: bytes) -> None:
        """Hold a line that is parsed and not kept to the limits, on its own."""
        if self._scans:
            self._scan(line, self._limits.max_values)

    def _scan(self, line: bytes, max_values: int) -> int:
        try:
            return scan_json_line(line, max_values, self._limits.max_depth)
        except TooManyValuesError:
            raise ComparisonTooLargeError("values", self._limits.max_values) from None
        except TooDeepError:
            raise ComparisonTooLargeError("depth", self._limits.max_depth) from None

    def read_manifest(self, capsule: Path, name: str) -> bytes:
        """``capsule.yaml`` or ``env.lock``, within its size and value limits.

        Raises:
            FileNotFoundError: there is no such file.
            CapsuleEntryError: it is a link or not a regular file.
            ComparisonTooLargeError: it is over a limit; nothing was built from it.
        """
        most = self._limits.max_manifest_bytes
        if name in CAPSULE_MANIFEST_NAMES:
            most = min(most, MAX_CAPSULE_MANIFEST_BYTES)
        with open_capsule_file(capsule, name, operation="nova diff") as handle:
            if most == sys.maxsize:
                data = handle.read()
            else:
                data = read_at_most(handle, os.fstat(handle.fileno()).st_size, most)
        if len(data) > most:
            raise ComparisonTooLargeError("manifest_bytes", most, file=name)
        if self._scans:
            self._check_manifest(data)
        return data

    def _check_manifest(self, data: bytes) -> None:
        try:
            text = data.decode("utf-8")
            values = scan_yaml(
                text, self._values_left // YAML_VALUE_WEIGHT, self._limits.max_depth
            )
        except (UnicodeDecodeError, yaml.YAMLError):
            return  # not parsable: the caller reads it and says what is wrong
        except TooManyValuesError:
            raise ComparisonTooLargeError("values", self._limits.max_values) from None
        except TooDeepError:
            raise ComparisonTooLargeError("depth", self._limits.max_depth) from None
        self._values_left -= values * YAML_VALUE_WEIGHT


def manifest_reader(limits: ReadLimits) -> Callable[[Path, str], bytes]:
    """A reader of one run's manifest that holds it to *limits*."""
    return _ReadBudget(limits).read_manifest


def _read_jsonl(
    path: Path, budget: _ReadBudget | None = None
) -> tuple[list[dict[str, Any]], int]:
    """Records of a capsule JSONL file, and how many non-blank lines were skipped.

    A line is skipped when it is not UTF-8, not JSON, or JSON that is not an
    object. It used to be dropped silently, so a corrupted record vanished from
    both sides of the comparison and ``--assert-no-regressions`` passed on runs
    it had not fully read; a valid-JSON non-object line (``[1, 2]``) crashed the
    aligner instead, exiting 1 as if a difference had been found. The count is
    reported per side (``DiffReport.skipped_malformed_lines``) and makes the
    gate exit 2, "cannot compare" (ADR-0303 Amendment 1).

    Lines are split on bytes, so only ``\\n``/``\\r`` end a record: JSON may
    carry U+2028 unescaped inside a string, and ``str.splitlines`` cut there.
    """
    records: list[dict[str, Any]] = []
    skipped = 0
    if budget is None:
        try:
            data = read_capsule_file(path.parent, path.name, operation="nova diff")
        except FileNotFoundError:
            return records, skipped
        except CapsuleEntryError as exc:
            # A link or special file is never followed: the side cannot be compared.
            raise CapsuleFileError(
                path,
                f"cannot be read ({exc}); a link is never followed",
                public_reason="cannot be read; a link is never followed",
            ) from exc
        except OSError as exc:
            raise _unreadable(path, exc) from exc
    else:
        data = budget.read(path)
    lines = data.splitlines()
    del data  # the lines are copies: the file is not also kept whole
    if budget is not None:
        budget.take_records(sum(1 for raw in lines if raw.strip()))
    else:
        try:
            check_record_count(lines, path)
        except TooManyRecordsError as exc:
            raise CapsuleFileError(
                path, exc.reason, public_reason="holds more records than can be compared"
            ) from exc
    for index, raw in enumerate(lines):
        lines[index] = b""  # released once parsed, so both are not held at once
        if not raw.strip():
            continue
        if budget is not None:
            budget.check_line(raw)
        try:
            record = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            # Not UTF-8, not JSON, a number too long to convert, or nested too
            # deeply to parse: unreadable, like any other.
            skipped += 1
            continue
        if isinstance(record, dict):
            records.append(record)
        else:
            skipped += 1
    return records, skipped


def _calls_not_captured(capsule: Path) -> dict[str, int]:
    """What ``capture-health.json`` says was not recorded; empty when nothing was lost.

    A report that cannot be read (a link, too large, not the shape capture writes)
    does not say that nothing was lost.
    """
    unreadable = {"report_unreadable": 1}
    try:
        text = read_capsule_file(
            capsule, _HEALTH_FILE, max_bytes=_MAX_HEALTH_BYTES, operation="nova diff"
        ).decode("utf-8")
    except FileNotFoundError:
        return {}
    except (CapsuleEntryError, CapsuleFileTooLargeError, OSError, UnicodeDecodeError):
        return unreadable
    dropped, uncertain, readable = health_counts(text)
    found = {} if readable else dict(unreadable)
    for stream, count in dropped.items():
        if count:
            name = stream.removesuffix(".jsonl").replace("-", "_")
            found[name] = count
            if uncertain[stream]:
                found[f"{name}_uncertain"] = uncertain[stream]
    return found


def _unreadable(path: Path, exc: OSError) -> CapsuleFileError:
    return CapsuleFileError(path, f"cannot be read ({exc.strerror or type(exc).__name__})")


def _file_hash(capsule: Path, rel: str) -> str:
    """Digest of capsule file *rel*; ``""`` when it is gone."""
    # O_NOFOLLOW + O_NONBLOCK + a regular-file check on every component below the
    # capsule (novafabric._capsule_fs): a file or directory swapped for a symlink
    # or a FIFO after the walk is refused, not followed out of the capsule or
    # blocked on. Streamed: an output can be large.
    try:
        with open_capsule_file(capsule, rel, operation="nova diff") as fh:
            digest = hashlib.sha256()
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
            return "sha256:" + digest.hexdigest()
    except FileNotFoundError:
        return ""
    except CapsuleEntryError as exc:
        raise CapsuleFileError(
            capsule / rel, f"cannot be read ({exc})", public_reason="cannot be read"
        ) from exc
    except OSError as exc:
        raise _unreadable(capsule / rel, exc) from exc


def _output_files(capsule: Path) -> dict[str, Path]:
    """Every regular file under ``outputs/``, keyed by capsule-relative POSIX path.

    Walks with the same rules as the ADR-0251 evidence digests
    (``capture/orchestrator.py:_evidence_digests``, re-checked by ``nova verify``):
    recursive, regular files only, and a symlink is never followed. A symlinked
    file is skipped and a symlinked directory is not descended (``Path.rglob``
    does not recurse into one), so nothing outside the capsule is read — a
    workload that leaves ``outputs/x -> /etc`` cannot make the diff hash ``/etc``.
    An ``outputs`` that is itself a symlink contributes nothing, as it contributes
    nothing to the evidence digests. ``tests/test_diff_alignment_corpus.py`` pins
    the walked set against ``_evidence_digests`` so the two cannot drift.
    """
    found: dict[str, Path] = {}

    def refuse(directory: str, exc: OSError) -> None:
        raise _unreadable(capsule / directory, exc) from exc

    # Not ``Path.rglob``: it skips a directory it cannot list, so the files in it
    # would read as absent, and two runs could compare as unchanged. Walked through
    # the capsule, so a held run is the only directory whose names are listed.
    for rel, mode in walk_capsule_modes(
        capsule, "outputs", operation="nova diff", unlisted=refuse
    ):
        if stat.S_ISREG(mode):
            found[rel] = capsule / rel
    return found


def _load_yaml(path: Path, budget: _ReadBudget | None = None) -> dict[str, Any]:
    """A capsule YAML file as a mapping; ``{}`` when it is absent or empty.

    Raises:
        CapsuleFileError: the file exists but cannot be read, is not UTF-8, is
            not YAML, or its top level is not a mapping.
    """
    try:
        if budget is None:
            raw = read_capsule_file(path.parent, path.name, operation="nova diff")
        else:
            raw = budget.read_manifest(path.parent, path.name)
        text = raw.decode("utf-8")
    except FileNotFoundError:
        return {}
    except CapsuleEntryError as exc:
        raise CapsuleFileError(
            path,
            f"cannot be read ({exc}); a link is never followed",
            public_reason="cannot be read; a link is never followed",
        ) from exc
    except OSError as exc:
        raise _unreadable(path, exc) from exc
    except UnicodeDecodeError as exc:
        raise CapsuleFileError(path, f"not UTF-8 (byte {exc.start})") from without_document(exc)
    try:
        data = _bounded_yaml.safe_load(text)
    except _bounded_yaml.YamlLimitError as exc:
        raise CapsuleFileError(path, str(exc)) from exc
    except RecursionError as exc:
        raise CapsuleFileError(path, "nests too deeply to parse") from exc
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise CapsuleFileError(path, f"not valid YAML{where}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise CapsuleFileError(path, f"top level is a {type(data).__name__}, not a mapping")
    return data


#: ``env.lock`` fields the environment section compares, as (section, key).
_ENV_FIELDS = (
    ("python", "version"),
    ("python", "interpreter"),
    ("host", "os"),
    ("host", "arch"),
)


def _env_fields(env: dict[str, Any], path: Path) -> dict[str, Any]:
    """The compared ``env.lock`` fields; a present non-mapping section is malformed."""
    fields: dict[str, Any] = {}
    for section, key in _ENV_FIELDS:
        block = env.get(section)
        if block is None:
            block = {}
        if not isinstance(block, dict):
            raise CapsuleFileError(
                path, f"'{section}' is a {type(block).__name__}, not a mapping"
            )
        fields[f"{section}.{key}"] = block.get(key)
    return fields


#: Prefix of the OTel GenAI request attributes capture records on a model call.
_REQUEST_PREFIX = "gen_ai.request."
#: Request attributes compared on their own (``request_changed``), not as parameters.
_REQUEST_CORE = frozenset({"gen_ai.request.model", "gen_ai.request.messages"})


def values_differ(a: object, b: object) -> bool:
    """``a != b`` for parsed JSON/YAML values, except that a boolean is never a number.

    Python holds ``False == 0`` and ``True == 1``, so a tool argument that went
    from ``false`` to ``0`` was reported as unchanged. ``1`` and ``1.0`` stay
    equal (both are JSON numbers), and ``NaN`` equals ``NaN``: the same recorded
    value on both sides is not a change. Iterative, so nesting cannot overflow.
    """
    pending = [(a, b)]
    while pending:
        x, y = pending.pop()
        if isinstance(x, dict) and isinstance(y, dict):
            if x.keys() != y.keys():
                return True
            pending.extend((x[k], y[k]) for k in x)
        elif isinstance(x, list) and isinstance(y, list):
            if len(x) != len(y):
                return True
            pending.extend(zip(x, y, strict=True))
        elif isinstance(x, bool) != isinstance(y, bool):
            return True
        elif x != y and not (x != x and y != y):  # noqa: PLR0124 - NaN
            return True
    return False


def _changed_params(a: dict[str, Any], b: dict[str, Any]) -> list[str]:
    """Recorded request parameters that differ between two paired calls, sorted.

    Every ``gen_ai.request.*`` attribute other than the model and messages —
    temperature, top_p, top_k, max_tokens, seed, stop_sequences, the penalties,
    choice.count, and any added later. A key recorded on one side only is a
    change: capture records a parameter only when the request set it, so its
    absence is not a default value (ADR-0303 Amendment 2).
    """
    keys = {
        k
        for k in a.keys() | b.keys()
        if k.startswith(_REQUEST_PREFIX) and k not in _REQUEST_CORE
    }
    return sorted(k for k in keys if (k in a) != (k in b) or values_differ(a.get(k), b.get(k)))


#: The spelling of the output limit; its value is compared as ``max_tokens``.
_LIMIT_SPELLING = "max_completion_tokens"
_MAX_TOKENS = "gen_ai.request.max_tokens"


Digests = tuple[str | None, dict[str, Any]]


def _compare_digests(a: Digests, b: Digests) -> tuple[list[str], list[str], list[str]]:
    """``(changed_params, not_recorded, other_key)`` of two digest records.

    A setting on one side only was changed, whatever the keys are: the names say so.
    One on both sides is compared only when both digests exist under one key.
    """
    (key_a, digests_a), (key_b, digests_b) = a, b
    changed: list[str] = []
    not_recorded: list[str] = []
    other_key: list[str] = []
    for name in sorted((digests_a.keys() | digests_b.keys()) - {_LIMIT_SPELLING}):
        if (name in digests_a) != (name in digests_b):
            changed.append(f"gen_ai.request.{name}")
        elif not digests_a[name] or not digests_b[name]:
            not_recorded.append(name)
        elif key_a != key_b:
            other_key.append(name)
        elif digests_a[name] != digests_b[name]:
            changed.append(f"gen_ai.request.{name}")
    return changed, not_recorded, other_key


def _compare_settings(
    a: dict[str, Any], b: dict[str, Any], changed_params: list[str]
) -> tuple[list[str], list[str], list[str]]:
    """``(changed_params, not_recorded, other_key)`` with the settings of two calls.

    A record from before the settings were kept says nothing about them, so they are
    named as not compared rather than as changed, and so is a limit it did not record
    because the request spelt it ``max_completion_tokens``.
    """
    settings_a = read_digests(_extension(a, REQUEST_SETTINGS_EXT))
    settings_b = read_digests(_extension(b, REQUEST_SETTINGS_EXT))
    if settings_a is not None and settings_b is not None:
        differing, not_recorded, other_key = _compare_digests(settings_a, settings_b)
        return sorted([*changed_params, *differing]), not_recorded, other_key
    for old, new in ((a, settings_b), (b, settings_a)):
        if new is not None:
            not_compared = set(new[1])
            if _LIMIT_SPELLING in not_compared and _MAX_TOKENS not in old:
                changed_params = [p for p in changed_params if p != _MAX_TOKENS]
            else:
                not_compared.discard(_LIMIT_SPELLING)
            # No digest names no setting, yet the other record may have had any of them.
            return changed_params, sorted(not_compared) or ["settings"], []
    return changed_params, [], []


_CONVERSE_SURFACES = (BEDROCK_CONVERSE_SURFACE, BEDROCK_CONVERSE_STREAM_SURFACE)


def _compare_bedrock_request(
    a: dict[str, Any], b: dict[str, Any]
) -> tuple[list[str], list[str], list[str]]:
    """``(changed_params, not_recorded, other_key)`` for a Converse request beside its
    messages.

    ``system``, ``toolConfig`` and ``additionalModelRequestFields`` are kept in an
    extension of their own: as keyed digests, and in older captures as sent.
    """
    if any(_extension(r, API_SURFACE_EXT) not in _CONVERSE_SURFACES for r in (a, b)):
        return [], [], []
    found = [_extension(r, BEDROCK_REQUEST_EXT) for r in (a, b)]
    digests_a, digests_b = (read_digests(value) for value in found)
    if digests_a is not None and digests_b is not None:
        return _compare_digests(digests_a, digests_b)
    if digests_a is None and digests_b is None:
        if _native_withheld_block(a) is not None or _native_withheld_block(b) is not None:
            return [], [], []  # compared by keyed digest only
        # A rotated credential is no change between two older captures either.
        kept_a: dict[str, Any]
        kept_b: dict[str, Any]
        kept_a, kept_b = (
            without_credentials(value) if isinstance(value, dict) else {} for value in found
        )
        omitted_a, omitted_b = "omitted" in kept_a, "omitted" in kept_b
        if omitted_a and omitted_b:
            return [], ["settings"], []
        if omitted_a or omitted_b:  # one request is over the limit and the other is not
            keys = sorted(kept_b if omitted_a else kept_a) or ["settings"]
        else:
            keys = sorted(
                key
                for key in kept_a.keys() | kept_b.keys()
                if (key in kept_a) != (key in kept_b)
                or values_differ(kept_a.get(key), kept_b.get(key))
            )
        return [f"gen_ai.request.{key}" for key in keys], [], []
    # One side holds digests, the other an older capture or no setting at all.
    new, old = (digests_a, found[1]) if digests_a is not None else (digests_b, found[0])
    assert new is not None
    clear = old if isinstance(old, dict) else {}
    if "omitted" in clear:
        return [], sorted(new[1]) or ["settings"], []
    one_side = sorted(new[1].keys() ^ clear.keys())
    both = sorted(new[1].keys() & clear.keys())
    return [f"gen_ai.request.{key}" for key in one_side], both, []


_RESULT_DIGEST = "io.novafabric.result_digest"
_ARGUMENTS_DIGEST = "io.novafabric.arguments_digest"


def _extension(record: dict[str, Any], key: str) -> object:
    extensions = record.get("extensions")
    return extensions.get(key) if isinstance(extensions, dict) else None


def _error_type(record: dict[str, Any]) -> object:
    error = record.get("error")
    return error.get("type") if isinstance(error, dict) else None


def _error_message_changed(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Two failures of one type can still be different failures.

    Not asked when either record withheld its content: the message is then a
    fixed placeholder or absent, and only the keyed digests can compare it.
    """
    if _withholds_content(a) or _withholds_content(b):
        return False
    messages = [
        error.get("message") if isinstance(error := r.get("error"), dict) else None
        for r in (a, b)
    ]
    return values_differ(messages[0], messages[1])


#: Record keys under which OTLP ingest keeps keyed content digests
#: (``otel.content_gate``): withheld shapes (default) and stored-content digests.
_CONTENT_WITHHELD = "otlp.content_withheld"
_CONTENT_DIGESTS = "otlp.content_digests"

#: Extension of a natively captured record projected by its run's content policy
#: (``capture/_content_projection.py``; internal, experimental).
_NATIVE_CONTENT_EXT = "io.novafabric.content"


def _native_withheld_block(record: dict[str, Any]) -> dict[str, Any] | None:
    """The projection block of a native record whose content was not stored, else ``None``.

    The block is trusted only when the record really holds no content (no messages
    and no choices; for a tool record no arguments and no result); a record that
    says "not stored" over stored content is compared by that content, like any
    other record.
    """
    block = _extension(record, _NATIVE_CONTENT_EXT)
    if not isinstance(block, dict) or block.get("content_stored") is not False:
        return None
    if "gen_ai.system" in record:
        empty = (
            record.get("gen_ai.request.messages") == []
            and record.get("gen_ai.response.choices") == []
        )
    else:
        empty = record.get("arguments") in (None, {}) and record.get("result") is None
    return block if empty else None


def _withholds_content(record: dict[str, Any]) -> bool:
    """True when *record*'s content was withheld (only its digests, if any, were kept)."""
    withheld = record.get(_CONTENT_WITHHELD)
    if isinstance(withheld, dict) and bool(withheld):
        return True
    return _native_withheld_block(record) is not None


#: Request and reply fields that say which source attribute held them, by its name.
_SOURCE_NAMES = {
    "gen_ai.request.messages": re.compile("input|prompt"),
    "gen_ai.response.choices": re.compile("output|completion|response"),
}
_COMPARED_FIELDS = ("gen_ai.system", "gen_ai.request.model", *_SOURCE_NAMES)


def _not_reported(record: dict[str, Any], key: str) -> bool:
    """True when an imported record leaves *key* out because its source did not report it.

    That is not an empty value (ADR-0428). Content that was withheld is named under
    the source's own attribute and compared by digest.
    """
    if key in record or not record.get("novafabric.mapping_version"):
        return False
    withheld = record.get(_CONTENT_WITHHELD)
    named = _SOURCE_NAMES.get(key)
    if named is None or not isinstance(withheld, dict):
        return True
    return not any(named.search(name) for name in withheld)


def _unreported_fields(a: dict[str, Any], b: dict[str, Any]) -> set[str]:
    """The compared fields that one side of a pair did not report."""
    unreported = {key for key in _COMPARED_FIELDS if _not_reported(a, key) or _not_reported(b, key)}
    # A failed call is compared by its status and error, and an embeddings call has
    # no choices to report.
    if a.get("status") == b.get("status") == "error" or (
        a.get("gen_ai.operation.name") == b.get("gen_ai.operation.name") == "embeddings"
    ):
        unreported.discard("gen_ai.response.choices")
    return unreported


def _native_digests(block: dict[str, Any]) -> dict[str, object]:
    """Field -> digest block of a native projection block.

    The block's version is part of the key id, so commitments of two versions are
    never compared. A block without commitments yields one unusable entry, and
    so does a block without the commitment to its other withheld fields (stop
    sequences, error detail, extensions, ...), which the record no longer holds.
    """
    key_id = block.get("key_id")
    if "omitted" in block or not isinstance(key_id, str) or not key_id:
        return {"native.content": None}
    scoped = f"{key_id}/v{block.get('version')}"

    def entry(digest: object) -> dict[str, object]:
        return {"key_id": scoped, "digest": digest}

    found: dict[str, object] = {"native.withheld": entry(block.get("withheld_digest"))}
    for name in ("arguments_digest", "result_digest"):  # a tool record's block
        if name in block:
            found[f"native.{name}"] = entry(block.get(name))
    for kind in ("messages", "choices"):
        items = block.get(kind)
        for i, item in enumerate(items if isinstance(items, list) else []):
            item = item if isinstance(item, dict) else {}
            found[f"native.{kind}.{i}"] = entry(item.get("digest"))
            calls = item.get("tool_calls")
            for j, call in enumerate(calls if isinstance(calls, list) else []):
                digest = call.get("arguments_digest") if isinstance(call, dict) else None
                found[f"native.{kind}.{i}.tool_calls.{j}"] = entry(digest)
        total = block.get(f"{kind}_total")
        if isinstance(total, int):
            # Items past the described ones cannot be compared.
            found[f"native.{kind}.total"] = None
    return found


def _content_digests(record: dict[str, Any]) -> dict[str, object] | None:
    """Field -> digest block of a record whose content was withheld; ``None`` when it has none."""
    withheld = record.get(_CONTENT_WITHHELD)
    stored = record.get(_CONTENT_DIGESTS)
    native = _native_withheld_block(record)
    if not isinstance(withheld, dict) and not isinstance(stored, dict) and native is None:
        return None
    found: dict[str, object] = {}
    if isinstance(withheld, dict):
        for name, shape in withheld.items():
            found[name] = shape.get("digest") if isinstance(shape, dict) else None
    if isinstance(stored, dict):
        found.update(stored)
    if native is not None:
        found.update(_native_digests(native))
    return found


def _usable(block: object) -> tuple[str, str] | None:
    """``(key_id, digest)`` of a digest block that holds a digest, else ``None``."""
    if not isinstance(block, dict):
        return None
    key_id, digest = block.get("key_id"), block.get("digest")
    if isinstance(key_id, str) and key_id and isinstance(digest, str) and digest:
        return key_id, digest
    return None


def compare_content_digests(
    a: dict[str, Any], b: dict[str, Any]
) -> tuple[bool | None, str | None] | None:
    """Compare the keyed content digests of two paired records.

    Returns ``None`` when neither record carries content digests (nothing to
    say). Otherwise ``(changed, reason)``: ``changed`` is ``True``/``False``
    only when every digest on both sides was computed under the same key;
    else it is ``None`` and *reason* says why the two are not comparable. A
    keyed digest is never compared with a digest under another key or with a
    plain hash, so equal content on two installations is never reported as
    different, and different content is never reported as the same.
    """
    digests_a, digests_b = _content_digests(a), _content_digests(b)
    if digests_a is None and digests_b is None:
        return None
    if digests_a is None or digests_b is None:
        return None, NOT_COMPARABLE_ONE_SIDE
    usable_a = {name: _usable(block) for name, block in digests_a.items()}
    usable_b = {name: _usable(block) for name, block in digests_b.items()}
    if any(v is None for v in (*usable_a.values(), *usable_b.values())):
        return None, NOT_COMPARABLE_UNAVAILABLE
    key_ids = {v[0] for v in (*usable_a.values(), *usable_b.values()) if v is not None}
    if len(key_ids) > 1:
        return None, NOT_COMPARABLE_OTHER_KEY
    return usable_a != usable_b, None


def _asked_for_unrecorded_calls(record: dict[str, Any]) -> bool:
    """A choice that stopped to call a tool and holds no ``Message.tool_calls``."""
    choices = record.get("gen_ai.response.choices")
    return any(
        isinstance(choice, dict)
        and choice.get("finish_reason") == "tool_calls"
        and isinstance(message := choice.get("message"), dict)
        and not message.get("tool_calls")
        for choice in (choices if isinstance(choices, list) else [])
    )


def _compare_beside_choices(a: dict[str, Any], b: dict[str, Any]) -> tuple[bool, bool]:
    """``(changed, not_recorded)`` for what a reply holds outside its choices.

    Refusal texts, and the custom and legacy function calls. ``not_recorded``: a call
    was dropped, or only one side recorded a call that the other asked for or marked
    as dropped (a capsule written before such calls were kept), so equality cannot be
    established.
    """
    dropped = bool(_extension(a, TOOL_CALLS_DROPPED_EXT) or _extension(b, TOOL_CALLS_DROPPED_EXT))
    if _withholds_content(a) or _withholds_content(b):
        return False, dropped  # compared by keyed digest only
    changed = values_differ(_extension(a, REFUSAL_EXT), _extension(b, REFUSAL_EXT))
    calls_a, calls_b = _extension(a, OTHER_TOOL_CALLS_EXT), _extension(b, OTHER_TOOL_CALLS_EXT)
    if values_differ(calls_a, calls_b):
        if any(
            not calls
            and (
                _asked_for_unrecorded_calls(record)
                or _extension(record, TOOL_CALLS_DROPPED_EXT)
            )
            for record, calls in ((a, calls_a), (b, calls_b))
        ):
            dropped = True
        else:
            changed = True
    return changed, dropped


def _reply_not_recorded(record: dict[str, Any]) -> bool:
    """A call that did not fail, whose reply capture says it left out. A failed call is
    compared by its status and error."""
    return (
        record.get("status") != "error"
        and _extension(record, RESPONSE_NOT_RECORDED_EXT) is not None
    )


def _content_fields(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    """Report fields for the content-digest comparison of one pair (empty when none)."""
    verdict = compare_content_digests(a, b)
    if verdict is None:
        return {}
    changed, reason = verdict
    if changed is None:
        return {"content_changed": False, "content_not_comparable": reason}
    return {"content_changed": changed}


class DiffEngine:
    """Structural diff of two capsules: the engine behind ``nova diff``.

    Aligns model calls, tool calls, the environment and outputs and reports
    what changed, was added or was removed (:class:`DiffReport`).
    """

    def compare(
        self, capsule_a: Path, capsule_b: Path, *, limits: ReadLimits | None = None
    ) -> DiffReport:
        """Structural diff of two capsules.

        *limits* bounds what is read and parsed of the two runs; without it, as
        for ``nova diff``, there is no bound.

        Raises:
            ComparisonTooLargeError: the two runs exceed *limits*.
            CapsuleFileError: a record stream, an ``outputs/`` entry,
                ``capsule.yaml`` or ``env.lock`` exists but cannot be read, or
                one of the last two is malformed, so the capsules cannot be
                compared.
        """
        budget = None if limits is None else _ReadBudget(limits)
        manifest_a = _load_yaml(capsule_a / "capsule.yaml", budget)
        manifest_b = _load_yaml(capsule_b / "capsule.yaml", budget)
        # A manifest with no run_id key is still named by its path, as it was.
        run_a_id, run_b_id = (
            run_id_of(manifest, capsule.resolve().name) if "run_id" in manifest else str(capsule)
            for manifest, capsule in ((manifest_a, capsule_a), (manifest_b, capsule_b))
        )

        report = DiffReport(run_a_id=run_a_id, run_b_id=run_b_id)

        for side, capsule, manifest in (
            ("a", capsule_a, manifest_a),
            ("b", capsule_b, manifest_b),
        ):
            if capture_incomplete_note(manifest) is not None or (
                not manifest and capsule_streams_present(capsule)
            ):
                report.incomplete_captures.append(side)
            lost = _calls_not_captured(capsule)
            if health_report_unwritten(manifest) is not None:
                lost["report_unreadable"] = 1
            if lost:
                report.records_not_captured[side] = lost

        self._diff_run_outcome(manifest_a, manifest_b, report)
        self._diff_env(capsule_a, capsule_b, report, budget)
        model_calls = self._diff_model_calls(capsule_a, capsule_b, report, budget)
        tool_calls = self._diff_tool_calls(capsule_a, capsule_b, report, budget)
        report.tool_definitions = compare_definitions(
            tool_calls.records_a, tool_calls.records_b,
            # A replay capsule holds copies of the original run's records.
            observed_a=not manifest_a.get("replay_mode"),
            observed_b=not manifest_b.get("replay_mode"),
        )
        self._diff_outputs(capsule_a, capsule_b, report)
        self._diff_assets(capsule_a, capsule_b, report, budget)
        self._note_withheld(capsule_a, capsule_b, report, budget)
        if error_not_compared(manifest_a, manifest_b):
            report.withheld_not_compared[ERROR_MESSAGE] = NOT_COMPARABLE_UNAVAILABLE
        elif error_note(manifest_a, manifest_b):
            report.not_recorded[ERROR_MESSAGE] = NOT_RECORDED
        # Issue #74: the earliest call where the two runs stop agreeing.
        report.first_divergence = first_divergence((model_calls, tool_calls))
        if report.approximate_alignment and report.first_divergence is not None:
            report.first_divergence["approximate_alignment"] = True

        return report

    def _diff_run_outcome(
        self, manifest_a: dict[str, Any], manifest_b: dict[str, Any], report: DiffReport
    ) -> None:
        """How each run ended. Without it a run that crashed after its last recorded
        call, or before any, compared as identical to one that succeeded.

        Listed with the environment changes, which every surface already renders.
        A field one manifest does not record is not compared.
        """
        for key in ("status", "exit_code"):
            before, after = manifest_a.get(key), manifest_b.get(key)
            if before is not None and after is not None and values_differ(before, after):
                report.env_changes.append({
                    "field": f"run.{key}",
                    "before": before,
                    "after": after,
                    "severity": "major",
                })

    def _diff_env(
        self, capsule_a: Path, capsule_b: Path, report: DiffReport, budget: _ReadBudget | None
    ) -> None:
        env_a = _load_yaml(capsule_a / "env.lock", budget)
        env_b = _load_yaml(capsule_b / "env.lock", budget)
        # Equal documents establish "no environment change" whatever their shape.
        if env_a == env_b:
            return
        # Compare key fields only (avoid package list noise)
        fields_a = _env_fields(env_a, capsule_a / "env.lock")
        fields_b = _env_fields(env_b, capsule_b / "env.lock")
        for field, val_a in fields_a.items():
            val_b = fields_b.get(field)
            if values_differ(val_a, val_b):
                report.env_changes.append({
                    "field": field,
                    "before": val_a,
                    "after": val_b,
                    "severity": "major" if "os" in field or "interpreter" in field else "minor",
                })

    def _diff_model_calls(
        self, capsule_a: Path, capsule_b: Path, report: DiffReport, budget: _ReadBudget | None
    ) -> StreamComparison:
        calls_a, report.skipped_malformed_lines["a"]["model_calls"] = _read_jsonl(
            capsule_a / "model-calls.jsonl", budget
        )
        calls_b, report.skipped_malformed_lines["b"]["model_calls"] = _read_jsonl(
            capsule_b / "model-calls.jsonl", budget
        )
        # ADR-0305: align logical calls only. The wire hook's transport records
        # (one per HTTP attempt under an SDK call) are not calls: pairing them
        # too reported one changed prompt as two changed pairs.
        logical_a, logical_b = logical_model_calls(calls_a), logical_model_calls(calls_b)
        pairs = align_model_calls(
            logical_a,
            logical_b,
            on_approximate=lambda: report.approximate_alignment.append("model_calls"),
        )

        for a, b in pairs:
            if a is None and b is not None:
                report.model_call_pairs.append({
                    "added": True,
                    "span_id": b.get("parent_span_id"),
                    "model_call_id_b": b.get("model_call_id"),
                    **_placeholders(None, b),
                })
            elif b is None and a is not None:
                report.model_call_pairs.append({
                    "removed": True,
                    "span_id": a.get("parent_span_id"),
                    "model_call_id_a": a.get("model_call_id"),
                    **_placeholders(a, None),
                })
            elif a is not None and b is not None:
                # Compare request (provider, model, messages) and response (choices).
                # The provider is part of the request: the alignment's request key
                # (_align._request_key) includes it, and a call that moved to another
                # provider under the same model name and prompt was reported as
                # unchanged, so --assert-no-regressions passed on it.
                unreported = _unreported_fields(a, b)
                provider_changed = "gen_ai.system" not in unreported and (
                    a.get("gen_ai.system") != b.get("gen_ai.system")
                )
                # Sampling parameters are part of the request too: a temperature
                # or seed change can alter every response (ADR-0303 Am. 2).
                changed_params, not_compared, other_key = _compare_settings(
                    a, b, _changed_params(a, b)
                )
                bedrock = _compare_bedrock_request(a, b)
                changed_params = sorted([*changed_params, *bedrock[0]])
                report.request_settings_not_compared = sorted(
                    {*report.request_settings_not_compared, *not_compared, *bedrock[1]}
                )
                report.request_settings_other_key = sorted(
                    {*report.request_settings_other_key, *other_key, *bedrock[2]}
                )
                req_a = {
                    "model": a.get("gen_ai.request.model"),
                    "messages": compared_request_messages(a),
                }
                req_b = {
                    "model": b.get("gen_ai.request.model"),
                    "messages": compared_request_messages(b),
                }
                resp_a = a.get("gen_ai.response.choices", [])
                resp_b = b.get("gen_ai.response.choices", [])
                if _withholds_content(a) or _withholds_content(b):
                    # Content withheld by OTLP ingest is absent from the record, so
                    # comparing the raw fields would call it unchanged (both absent)
                    # or changed (one side stored). It is compared by keyed digest
                    # only (content_changed / content_not_comparable below).
                    req_a["messages"] = req_b["messages"] = None
                    resp_a, resp_b = [], []
                # What one side did not report is neither equal nor changed.
                for key, part in (
                    ("gen_ai.request.model", "model"),
                    ("gen_ai.request.messages", "messages"),
                ):
                    if key in unreported:
                        del req_a[part], req_b[part]
                if "gen_ai.response.choices" in unreported:
                    resp_a, resp_b = [], []
                # Issue #490: a generic-wire record (ADR-0324) parses no messages or
                # choices; its request is a body digest and its reply the recorded HTTP
                # body. Compare those, or a changed reply diffs as identical.
                if is_generic_wire(a) or is_generic_wire(b):
                    req_a["wire"], req_b["wire"] = wire_request_view(a), wire_request_view(b)
                    resp_a = [resp_a, wire_response_view(a)]
                    resp_b = [resp_b, wire_response_view(b)]
                req_changed = (
                    values_differ(req_a, req_b) or provider_changed or bool(changed_params)
                )
                # The model that answered: an alias in the request can be served
                # by another snapshot. Compared when both sides recorded it.
                served_a = a.get("gen_ai.response.model")
                served_b = b.get("gen_ai.response.model")
                resp_changed = values_differ(resp_a, resp_b) or bool(
                    served_a and served_b and served_a != served_b
                )
                # Recorded beside the choices too (OTLP, streams): a reply cut at
                # the token limit can keep the same text.
                finish_a = a.get("gen_ai.response.finish_reasons")
                finish_b = b.get("gen_ai.response.finish_reasons")
                if finish_a and finish_b and values_differ(finish_a, finish_b):
                    resp_changed = True
                # A call that started failing can keep the same request and choices
                # (an embeddings call has none; a broken stream keeps its partial
                # reply), so the recorded failure is compared too, as for tools.
                status_changed = (a.get("status") == "error") != (
                    b.get("status") == "error"
                ) or _error_type(a) != _error_type(b) or _error_message_changed(a, b)
                # OTLP ingest keeps keyed digests in place of withheld content:
                # compared only under one key, else reported as not comparable.
                content = _content_fields(a, b)
                beside_changed, calls_not_recorded = _compare_beside_choices(a, b)
                resp_changed = resp_changed or beside_changed
                if calls_not_recorded:
                    content.setdefault("content_not_comparable", TOOL_CALLS_NOT_RECORDED)
                if _reply_not_recorded(a) or _reply_not_recorded(b):
                    content.setdefault("content_not_comparable", REPLY_NOT_RECORDED)
                if unreported:
                    content.setdefault("content_not_comparable", NOT_REPORTED)
                changed = (
                    req_changed
                    or resp_changed
                    or status_changed
                    or bool(content.get("content_changed"))
                )
                report.model_call_pairs.append({
                    **content,
                    "changed": changed,
                    "span_id": a.get("parent_span_id"),
                    "model_call_id_a": a.get("model_call_id"),
                    "model_call_id_b": b.get("model_call_id"),
                    "request_changed": req_changed,
                    "response_changed": resp_changed,
                    "provider_changed": provider_changed,
                    "params_changed": bool(changed_params),
                    "changed_params": changed_params,
                    "status_changed": status_changed,
                    "status_a": a.get("status"),
                    "status_b": b.get("status"),
                    **_placeholders(a, b),
                })
        return StreamComparison(
            "model_calls", logical_a, logical_b, pairs, report.model_call_pairs
        )

    def _diff_tool_calls(
        self, capsule_a: Path, capsule_b: Path, report: DiffReport, budget: _ReadBudget | None
    ) -> StreamComparison:
        calls_a, report.skipped_malformed_lines["a"]["tool_calls"] = _read_jsonl(
            capsule_a / "tool-calls.jsonl", budget
        )
        calls_b, report.skipped_malformed_lines["b"]["tool_calls"] = _read_jsonl(
            capsule_b / "tool-calls.jsonl", budget
        )
        pairs = align_tool_calls(
            calls_a,
            calls_b,
            on_approximate=lambda: report.approximate_alignment.append("tool_calls"),
        )

        for a, b in pairs:
            if a is None and b is not None:
                report.tool_call_pairs.append({
                    "added": True,
                    "tool_name": b.get("tool_name"),
                    "tool_call_id_b": b.get("tool_call_id"),
                    **_placeholders(None, b),
                })
            elif b is None and a is not None:
                report.tool_call_pairs.append({
                    "removed": True,
                    "tool_name": a.get("tool_name"),
                    "tool_call_id_a": a.get("tool_call_id"),
                    **_placeholders(a, None),
                })
            elif a is not None and b is not None:
                # Review replay-lineage-registry-06: at the default capture level a
                # record holds only digests of its arguments and result, and a call
                # that started failing differs in status/error — compare all three,
                # or the --assert-no-regressions gate passes a tool that broke.
                result_changed = values_differ(a.get("result"), b.get("result")) or (
                    _extension(a, _RESULT_DIGEST) != _extension(b, _RESULT_DIGEST)
                )
                # Positional pairing (diff-report-v1) can pair a call whose
                # arguments changed; that is a change too, not only the result.
                arguments_changed = values_differ(a.get("arguments"), b.get("arguments")) or (
                    _extension(a, _ARGUMENTS_DIGEST) != _extension(b, _ARGUMENTS_DIGEST)
                )
                status_changed = (
                    a.get("status") != b.get("status")
                    or _error_type(a) != _error_type(b)
                    or _error_message_changed(a, b)
                )
                content = _content_fields(a, b)
                block_a, block_b = _native_withheld_block(a), _native_withheld_block(b)
                if block_a is not None or block_b is not None:
                    # A withheld record holds no values: comparing the raw fields
                    # would call it unchanged (both empty) or changed (one side
                    # stored). Only comparable keyed digests say which.
                    comparable = (
                        block_a is not None and block_b is not None
                        and "content_not_comparable" not in content
                    )
                    result_changed = comparable and (
                        (block_a or {}).get("result_digest")
                        != (block_b or {}).get("result_digest")
                    )
                    arguments_changed = comparable and (
                        (block_a or {}).get("arguments_digest")
                        != (block_b or {}).get("arguments_digest")
                    )
                report.tool_call_pairs.append({
                    **content,
                    "changed": result_changed
                    or arguments_changed
                    or status_changed
                    or bool(content.get("content_changed")),
                    "tool_name": a.get("tool_name"),
                    "tool_call_id_a": a.get("tool_call_id"),
                    "tool_call_id_b": b.get("tool_call_id"),
                    "result_changed": result_changed,
                    "arguments_changed": arguments_changed,
                    "status_changed": status_changed,
                    "status_a": a.get("status"),
                    "status_b": b.get("status"),
                    **_placeholders(a, b),
                })
        return StreamComparison("tool_calls", calls_a, calls_b, pairs, report.tool_call_pairs)

    def _diff_assets(
        self, capsule_a: Path, capsule_b: Path, report: DiffReport, budget: _ReadBudget | None
    ) -> None:
        records_a, skipped_a = _read_jsonl(capsule_a / "assets.jsonl", budget)
        records_b, skipped_b = _read_jsonl(capsule_b / "assets.jsonl", budget)
        report.asset_changes, report.assets_not_comparable, unreadable = compare_assets(
            records_a, records_b
        )
        report.skill_files = compare_skill_files(records_a, records_b)
        # The key appears only when a line was skipped, so other reports are unchanged.
        for side, count in (("a", skipped_a + unreadable[0]), ("b", skipped_b + unreadable[1])):
            if count:
                report.skipped_malformed_lines[side]["assets"] = count

    def _note_withheld(
        self, capsule_a: Path, capsule_b: Path, report: DiffReport, budget: _ReadBudget | None
    ) -> None:
        """Name each adapter stream whose content was left out and may differ."""
        for name in ADAPTER_STREAMS:
            records_a, skipped_a = _read_jsonl(capsule_a / name, budget)
            records_b, skipped_b = _read_jsonl(capsule_b / name, budget)
            reason = stream_not_compared(records_a, records_b, skipped_a + skipped_b)
            if reason is not None:
                report.withheld_not_compared[name] = reason
            elif note := stream_note(records_a, records_b, skipped_a + skipped_b):
                report.not_recorded[name] = note

    def _diff_outputs(
        self, capsule_a: Path, capsule_b: Path, report: DiffReport
    ) -> None:
        files_a = _output_files(capsule_a)
        files_b = _output_files(capsule_b)
        for rel in sorted(files_a.keys() | files_b.keys()):
            h_a = _file_hash(capsule_a, rel) if rel in files_a else ""
            h_b = _file_hash(capsule_b, rel) if rel in files_b else ""
            if h_a != h_b:
                report.output_changes.append({
                    "path": rel,
                    "before_hash": h_a or None,
                    "after_hash": h_b or None,
                })
