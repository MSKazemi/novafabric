"""Read-only evidence lookups over an explicit capsule-directory scope (issue #244).

**Experimental.** These are the seven tools the stdio MCP evidence server
(:mod:`novafabric.mcp.evidence_server`) exposes. They are plain functions over an
:class:`EvidenceScope`, with no protocol code in them, so the safety rules can
be tested without a client.

The rules every tool follows:

* **Explicit scope.** The operator names one or more scope directories when the
  server starts. Each is resolved once to its real path. There is no default
  scope and no way for a client to widen it.
* **One capsule = one direct child of a scope directory.** A client names a
  capsule by its directory name, which must be a single path segment
  (:func:`novafabric._safe_path.require_path_segment`: no ``/``, ``..``, NUL,
  control character or absolute path). The child must not be a symbolic link and
  must resolve directly inside the scope directory
  (:func:`novafabric._safe_path.safe_child`). Files inside the capsule are read
  only through :mod:`novafabric._capsule_fs`, which never follows a link.
* **A bundle = one ``.zip`` file directly in a scope directory**, named by its
  file name under the same one-segment rule and opened without following a link.
* **Read only.** Nothing here opens a file for writing or runs a subprocess.
  Verification is :func:`novafabric.trust.novaseal.capsule_verify.verify_capsule`
  with no NovaSeal profile: the capsule alone, the same check ``nova verify`` runs
  on a machine without ``novaseal.yaml``. The one read outside the scope is the
  host's configured NovaSeal log, opened read-only and only for a capsule with no
  ``.seal``: without it a deleted seal would read as never made. ``verify_bundle``
  also reads the operator's evidence trust list, if one is configured. ``replay_support``
  applies ``nova replay``'s own seal check, which reads this host's NovaSeal
  configuration and log. No other database
  is opened, and the network is used only if that log is configured as Postgres.
* **No content.** No tool returns prompt, response, tool-argument or tool-result
  content. The summary returns an allowlist of manifest fields
  (:data:`SUMMARY_FIELDS`), each only when its value has the field's form
  (:func:`_in_form`), and names the fields it withheld.
* **No author's prose.** Whoever made a capsule or a bundle chose its file names,
  run ids and quoted values. A file name is returned only in the form of a name
  (:func:`~novafabric.trust.novaseal._quoted.is_name_path`: any script's letters and
  digits, no space or invisible character) and a signed run id only when id-shaped;
  otherwise :data:`NOT_IN_FORM` stands in its place. An
  error line or seal note repeats such a value only on the same terms. Capsule and
  bundle names are returned as recorded: a client passes them back. Every returned
  string passes the ADR-0009 secret-redaction rule pack and has the scope
  directories' absolute paths replaced by ``<scope N>`` *before* it is
  length-capped, so a cap never cuts a secret or a path in two.
* **Never better than it is.** Every tool that describes a capsule says when its
  capture stopped part way or recorded tampering, when a record stream ends in a
  partial record, and when its seal was removed
  (:func:`_removed_seal`) or holds no signed manifest (:func:`_unsigned_seal`). A
  sealed manifest whose DSSE signature does not verify is refused, and lineage bytes
  that are not the ones the seal signed are not returned (:data:`SEAL_CHECKS`).
* **Bounded.** Pages, lists, strings and nesting depth have fixed caps, and so
  has the total size of each returned manifest value (:data:`MAX_NODES`,
  :data:`MAX_TEXT_CHARS`): YAML anchors let a few kilobytes on disk alias one
  mapping under every key, which would otherwise expand to
  ``MAX_ITEMS ** MAX_DEPTH`` values.

Errors a client can act on raise :class:`EvidenceToolError` with one of the
``code`` values in :data:`ERROR_CODES`.
"""

from __future__ import annotations

import datetime as _dt
import errno
import hashlib
import itertools
import json
import math
import os
import re
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Final

import yaml

from novafabric import _bounded_yaml
from novafabric._bounded_yaml import YamlLimitError
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleFileTooLargeError,
    CapsuleLinkError,
    is_capsule_regular_file,
    open_capsule_file,
    read_capsule_file,
)
from novafabric._capsule_incomplete import (
    IncompleteKind,
    capture_incomplete_note,
    incomplete_capsule_kind,
    incomplete_capsule_message,
    manifest_marks_incomplete,
    torn_jsonl_streams,
)
from novafabric._capsule_manifest import (
    SEALED_ENVELOPE,
    CapsuleManifest,
    CapsuleManifestError,
    manifest_view,
    read_capsule_manifest,
    signed_payload,
)
from novafabric._decode_error import decode_utf8
from novafabric._lines import split_lines
from novafabric._safe_path import (
    PathEscapeError,
    UnsafePathSegmentError,
    is_safe_path_segment,
    safe_child,
)

__all__ = [
    "BUNDLE_VERIFICATION_LEVEL",
    "REPLAY_SUPPORT_BASIS",
    "ERROR_CODES",
    "MAX_SCOPE_ROOTS",
    "SUMMARY_FIELDS",
    "VERIFICATION_LEVEL",
    "EvidenceScope",
    "EvidenceToolError",
    "ScopeError",
]

#: Most scope directories one server accepts.
MAX_SCOPE_ROOTS: Final[int] = 16
#: ``list_capsules`` page size when the client gives none, and the largest it may ask for.
DEFAULT_PAGE_SIZE: Final[int] = 50
MAX_PAGE_SIZE: Final[int] = 200
#: Longest string returned (characters); longer ones are cut and marked.
MAX_STRING_CHARS: Final[int] = 512
#: Most entries returned from any one list or mapping.
MAX_ITEMS: Final[int] = 200
#: Deepest nesting returned from a manifest value.
MAX_DEPTH: Final[int] = 3
#: Most verification errors returned.
MAX_ERRORS: Final[int] = 50
#: Most values (at any depth, keys included) one returned manifest value may hold.
MAX_NODES: Final[int] = 2000
#: Most characters of text (strings and keys) one returned manifest value may hold.
MAX_TEXT_CHARS: Final[int] = 64 * 1024
#: Most ``evidence_digests`` entries ``diff_capsules`` reads from one manifest.
MAX_DIGEST_ENTRIES: Final[int] = 10_000
#: Deepest nesting ``diff_capsules`` walks when comparing two field values.
MAX_COMPARE_DEPTH: Final[int] = 32
#: Largest ``lineage.jsonl`` ``get_capsule_lineage`` reads; a larger one is ``unusable``.
MAX_LINEAGE_BYTES: Final[int] = 16 * 1024 * 1024
#: Largest sealed envelope read to check its signature (the manifest reader's bound).
MAX_ENVELOPE_BYTES: Final[int] = 16 * 1024 * 1024
#: ``get_capsule_lineage`` page size when the client gives none, and the largest allowed.
DEFAULT_LINEAGE_PAGE: Final[int] = 50
MAX_LINEAGE_PAGE: Final[int] = 200
#: Most non-blank lines one ``get_capsule_lineage`` page reads; a page that reaches it
#: ends early with a ``next_cursor``, so a file of unusable lines cannot stall a call.
MAX_LINEAGE_SCAN_LINES: Final[int] = 10_000

#: A directory is a capsule when it holds one of these as a regular file.
CAPSULE_MARKERS: Final[tuple[str, ...]] = ("capsule.yaml", "capsule.json", ".seal/manifest.dsse")

#: Manifest fields ``get_capsule_summary`` returns, when the value has the field's
#: form (:func:`_in_form`). Every other field is withheld
#: and named in ``withheld_fields``: ``command``, ``working_directory``, ``host``,
#: ``metadata``, ``error``, ``git``, ``inputs``/``outputs`` and extension blocks
#: can carry command-line secrets, local paths, host names or free text.
SUMMARY_FIELDS: Final[tuple[str, ...]] = (
    "schema_version",
    "run_id",
    "created_at",
    "finished_at",
    "duration_ms",
    "status",
    "exit_code",
    "capture_mode",
    "novafabric_version",
    "model_call_count",
    "tool_call_count",
    "mutating_tool_count",
    "usage_totals",
    "alias",
    "parent_run_id",
    "replay_of_run_id",
    "replay_mode",
    "session_id",
    "sequence",
    "deployment_environment",
)

#: What ``verify_capsule`` checks, stated in every verification result.
VERIFICATION_LEVEL: Final[str] = (
    "offline, from the capsule alone: DSSE signature, seal-to-directory binding and "
    "evidence digests, a carried Merkle inclusion proof and RFC 3161 token if present; "
    "no CA bundle, TSA anchor or sealer Merkle log is consulted, so signer identity "
    "and timestamp are at most self-asserted (see unanchored_claims); only for a "
    "capsule with no .seal is this host's NovaSeal log read, to tell a removed seal "
    "from one never made"
)

#: What ``verify_bundle`` checks, stated in every bundle result.
BUNDLE_VERIFICATION_LEVEL: Final[str] = (
    "offline, from the bundle alone, as nova verify checks a bundle: artifact digests, "
    "manifest hash, DSSE signatures and signed subjects, and the RFC 3161 token's hash "
    "if present; no TSA chain is checked; signers are checked against the operator's "
    "evidence trust list only when one is configured (see signer_trust)"
)
#: Largest bundle file ``verify_bundle`` opens (the verifier's inflation bound too).
MAX_BUNDLE_BYTES: Final[int] = 1024 * 1024 * 1024
#: ``(records, bytes, values, depth, manifest bytes)`` a capsule copy inside a bundle
#: may hold in a file the verifier parses whole.
_BUNDLE_PARSE_LIMITS: Final[tuple[int, int, int, int, int]] = (
    1_000_000, 64 * 1024 * 1024, 2_000_000, 100, 16 * 1024 * 1024
)

#: What ``replay_support`` reads, stated in every result.
REPLAY_SUPPORT_BASIS: Final[str] = (
    "nova replay's up-front refusals with default flags, read from the capsule and this "
    "host's NovaSeal configuration; nothing is executed. no_known_blocker is not a "
    "prediction that a replay would succeed or match. Not checked: the replay policy "
    "gate and --allow-* flags, --environment, --hermetic, --refuse-undeclared, whether "
    "the program and its dependencies exist on the replay host, any entry file "
    "a capsule names, and tool-call schema drift"
)
#: Largest capsule file ``replay_support`` reads, and most records per call stream.
#: Past either the answer is ``unknown``, never a guess from part of the file.
MAX_REPLAY_FILE_BYTES: Final[int] = 16 * 1024 * 1024
MAX_REPLAY_RECORDS: Final[int] = 50_000
#: Largest ``replay.yaml`` or ``env.lock`` it reads. Parsing YAML is far slower than
#: parsing JSON (a dense document takes about ten seconds per MiB), and these files are
#: capsule data.
MAX_REPLAY_YAML_BYTES: Final[int] = 1024 * 1024
#: Largest ``capsule.yaml`` it reads (the other tools keep their own limit). Smaller
#: than the above because one call can parse the manifest several times: once for its
#: flags and, where the host has a NovaSeal log, again for each look at the seal. It
#: holds one ``evidence_digests`` entry, about 150 bytes, per captured file.
MAX_REPLAY_MANIFEST_BYTES: Final[int] = 512 * 1024
#: Most record pairs replay's two matching steps may compare (proxy twins of tool
#: calls, wire copies of model calls); past it the answer is ``unknown``. A crafted
#: capsule inside the two caps above could otherwise hold the server for minutes.
MAX_REPLAY_RECORD_PAIRS: Final[int] = 1_000_000
#: ``nova replay``'s modes, in the order ``replay_support`` reports them.
_REPLAY_MODES: Final[tuple[str, ...]] = (
    "forensic", "semantic", "exact", "mocked", "intervention",
)

#: What ``diff_capsules`` compares, stated in every diff result.
DIFF_BASIS: Final[str] = (
    "what the two manifests claim: the summary fields and the evidence file digests; "
    "no evidence file is opened and no seal is checked, so run verify_capsule on each "
    "side before relying on a difference or a match"
)

#: What ``get_capsule_lineage`` reads, stated in every lineage result.
LINEAGE_BASIS: Final[str] = (
    "this capsule's own lineage.jsonl and the run links in its manifest; the registry "
    "lineage store outside the scope is not read, so cross-run lineage recorded only "
    "there is not shown; seal_check compares only this file with the signed manifest, "
    "so run verify_capsule before relying on it"
)
#: ``seal_check`` values of ``get_capsule_lineage``: the lineage bytes read, against
#: what the seal signed. Edges are returned only for :data:`SHOWN_SEAL_CHECKS`.
SEAL_CHECKS: Final[dict[str, str]] = {
    "unsealed": "the capsule has no seal",
    "match": "the bytes are the ones the signed manifest records",
    "no_digests": "the seal predates per-file digests and covers no lineage file",
    "modified": "the file differs from what was sealed",
    "missing": "the seal records the file, and it is gone or unusable",
    "not_covered": "the file was added after sealing",
    "seal_invalid": "there is a .seal without a signed manifest",
    "seal_removed": "no seal, and no record explains its absence (tampering or damage)",
}
SHOWN_SEAL_CHECKS: Final[frozenset[str]] = frozenset({"unsealed", "match", "no_digests"})
#: Manifest fields that link this run to others, returned by ``get_capsule_lineage``.
RUN_LINK_FIELDS: Final[tuple[str, ...]] = (
    "parent_run_id",
    "replay_of_run_id",
    "replay_mode",
    "session_id",
)
#: Edge fields returned as strings; every other top-level field is withheld by name.
EDGE_STRING_FIELDS: Final[tuple[str, ...]] = (
    "schema_version",
    "edge_id",
    "edge_type",
    "direction",
    "created_at",
    "confidence",
    "capsule_run_id",
)
#: Endpoint (``source``/``target``) fields returned; ``registry`` and ``artifact_ref``
#: are withheld (a registry URL names a host; an artifact reference is free-form).
ENDPOINT_FIELDS: Final[tuple[str, ...]] = ("kind", "run_id", "asset_ref")
#: The values ``schemas/lineage-edge.schema.json`` allows (``edge_type`` includes the
#: legacy values the writer still emits); a value outside them is withheld by name.
EDGE_TYPES: Final[frozenset[str]] = frozenset(
    {
        "contains",
        "spawned",
        "delegated_to",
        "replayed_from",
        "member_of_session",
        "wrote_memory",
        "read_memory",
        "migration_source",
        "consumed",
        "produced_by",
        "derived_from",
        "evaluated_by",
        "attested_by",
        "depends_on",
    }
)
EDGE_DIRECTIONS: Final[frozenset[str]] = frozenset({"source_to_target", "target_to_source"})
ENDPOINT_KINDS: Final[frozenset[str]] = frozenset(
    {"run", "asset", "artifact", "external", "attestation"}
)
EDGE_CONFIDENCES: Final[frozenset[str]] = frozenset({"observed", "inferred", "declared"})

INVALID_ARGUMENT: Final[str] = "invalid_argument"
OUTSIDE_SCOPE: Final[str] = "outside_scope"
CAPSULE_NOT_FOUND: Final[str] = "capsule_not_found"
AMBIGUOUS_CAPSULE: Final[str] = "ambiguous_capsule"
CAPSULE_UNREADABLE: Final[str] = "capsule_unreadable"
BUNDLE_NOT_FOUND: Final[str] = "bundle_not_found"
AMBIGUOUS_BUNDLE: Final[str] = "ambiguous_bundle"
BUNDLE_UNREADABLE: Final[str] = "bundle_unreadable"
SCOPE_UNREADABLE: Final[str] = "scope_unreadable"

#: Every ``EvidenceToolError.code`` (the server adds ``response_too_large`` and
#: ``internal_error``).
ERROR_CODES: Final[tuple[str, ...]] = (
    INVALID_ARGUMENT,
    OUTSIDE_SCOPE,
    CAPSULE_NOT_FOUND,
    AMBIGUOUS_CAPSULE,
    CAPSULE_UNREADABLE,
    BUNDLE_NOT_FOUND,
    AMBIGUOUS_BUNDLE,
    BUNDLE_UNREADABLE,
    SCOPE_UNREADABLE,
)

_OPERATION: Final[str] = "the MCP evidence server"
_TRUNCATED: Final[str] = "…[truncated]"
#: Returned in place of a whole manifest value over :data:`MAX_NODES` or
#: :data:`MAX_TEXT_CHARS`; never a part-way cut of it.
TOO_LARGE: Final[str] = "[value omitted: too large to summarize]"
#: Returned in place of an integer too long to print. A YAML hex literal gets past
#: Python's digit limit when parsed and then cannot be turned into JSON.
HUGE_NUMBER: Final[str] = "[number too large]"
_MAX_INT_BITS: Final[int] = 4096


class ScopeError(ValueError):
    """The scope directories given at start-up cannot be used."""


class EvidenceToolError(Exception):
    """A tool call the server refuses, with a stable machine-readable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _clip(text: str) -> str:
    if len(text) <= MAX_STRING_CHARS:
        return text
    return text[: MAX_STRING_CHARS - len(_TRUNCATED)] + _TRUNCATED


class _OverBudget(Exception):
    """A value grew past :data:`MAX_NODES` or :data:`MAX_TEXT_CHARS` while being walked."""


@dataclass
class _Budget:
    nodes: int = MAX_NODES
    chars: int = MAX_TEXT_CHARS

    def spend(self, chars: int = 0) -> None:
        self.nodes -= 1
        self.chars -= chars
        if self.nodes < 0 or self.chars < 0:
            raise _OverBudget


def _bounded(value: Any) -> Any:
    """*value* as plain JSON, with lists, mappings, depth and total size capped.

    Strings are kept whole here. They are cut to :data:`MAX_STRING_CHARS` only
    in :meth:`EvidenceScope._scrub`, after secret redaction and scope-path
    replacement, so a cut can never leave the first part of a secret or a path
    that no longer matches. A value past the node or text budget is replaced as
    a whole by :data:`TOO_LARGE`; the walk stops there, so a YAML alias bomb
    costs at most the budget.
    """
    try:
        return _walk(value, 0, _Budget())
    except _OverBudget:
        return TOO_LARGE


def _text(value: object) -> str:
    """``str(value)``, except for an integer too long to print."""
    if isinstance(value, int) and value.bit_length() > _MAX_INT_BITS:
        return HUGE_NUMBER
    return str(value)


def _walk(value: Any, depth: int, budget: _Budget) -> Any:
    if isinstance(value, int) and value.bit_length() > _MAX_INT_BITS:
        budget.spend()
        return HUGE_NUMBER
    if value is None or isinstance(value, bool | int):
        budget.spend()
        return value
    if isinstance(value, float):
        budget.spend()
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        budget.spend(len(value))
        return value
    if isinstance(value, _dt.datetime | _dt.date):
        budget.spend()
        return value.isoformat()
    if depth >= MAX_DEPTH:
        budget.spend()
        return "[nested value omitted]"
    if isinstance(value, dict):
        budget.spend()
        out: dict[str, Any] = {}
        for key, item in itertools.islice(value.items(), MAX_ITEMS):
            text = _text(key)
            budget.spend(len(text))
            out[text] = _walk(item, depth + 1, budget)
        return out
    if isinstance(value, list | tuple):
        budget.spend()
        return [_walk(item, depth + 1, budget) for item in itertools.islice(value, MAX_ITEMS)]
    text = str(value)
    budget.spend(len(text))
    return text


def _fingerprint(value: Any) -> str | None:
    """A digest of *value* for equality only (never returned), or None past the budget.

    Every node is tagged with its type, so ``.inf`` and ``"inf"``, or a YAML
    timestamp and the same text as a string, compare as different. Mapping
    entries are order-independent. The walk spends a :class:`_Budget` and stops
    at :data:`MAX_COMPARE_DEPTH`, so a YAML alias bomb or a self-referencing
    alias costs at most the budget instead of expanding.
    """
    budget = _Budget()

    def walk(node: Any, depth: int) -> bytes:
        if depth > MAX_COMPARE_DEPTH:
            raise _OverBudget
        if node is None or isinstance(node, bool | int | float):
            budget.spend()
            # hex, unlike repr, has no digit limit.
            shown = hex(node) if type(node) is int else repr(node)
            token = f"{type(node).__name__}:{shown}"
        elif isinstance(node, str):
            budget.spend(len(node))
            token = "str:" + node
        elif isinstance(node, _dt.datetime | _dt.date):
            budget.spend()
            token = f"{type(node).__name__}:{node.isoformat()}"
        elif isinstance(node, dict):
            budget.spend()
            entries = sorted(walk(k, depth + 1) + walk(v, depth + 1) for k, v in node.items())
            token = "dict:" + b"".join(entries).hex()
        elif isinstance(node, list | tuple):
            budget.spend()
            token = "list:" + b"".join(walk(item, depth + 1) for item in node).hex()
        elif isinstance(node, set | frozenset):
            budget.spend()
            token = "set:" + b"".join(sorted(walk(item, depth + 1) for item in node)).hex()
        elif isinstance(node, bytes | bytearray):
            budget.spend(len(node))
            token = "bytes:" + hashlib.sha256(node).hexdigest()
        else:
            budget.spend()
            token = f"other:{type(node).__name__}"
        return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()

    try:
        return walk(value, 0).hex()
    except _OverBudget:
        return None


#: ``evidence_files.recorded`` values: whether a side's manifest lists evidence digests.
RECORDED_PRESENT: Final[str] = "present"
RECORDED_ABSENT: Final[str] = "absent"
RECORDED_UNUSABLE: Final[str] = "unusable"


def _digests(data: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """``(recorded, {name: sha256})`` from a manifest's ADR-0251 ``evidence_digests``.

    Each entry is ``{"sha256": "sha256:<hex>", "size_bytes": n}``, keyed by a
    capsule-relative path, and is compared by its ``sha256`` alone, as
    ``nova verify`` does. The map is used only when every name is a string, every
    entry carries a string ``sha256`` and there are at most
    :data:`MAX_DIGEST_ENTRIES` entries; otherwise it is ``unusable`` and empty, and
    no value in it is turned into text.
    """
    if "evidence_digests" not in data:
        return RECORDED_ABSENT, {}
    digests = data["evidence_digests"]
    if not isinstance(digests, dict) or len(digests) > MAX_DIGEST_ENTRIES:
        return RECORDED_UNUSABLE, {}
    out: dict[str, str] = {}
    for name, entry in digests.items():
        sha = entry.get("sha256") if isinstance(entry, dict) else None
        if not isinstance(name, str) or not isinstance(sha, str):
            return RECORDED_UNUSABLE, {}
        out[name] = sha
    return RECORDED_PRESENT, out


def _name_list(names: list[str]) -> dict[str, Any]:
    """Sorted *names*, at most :data:`MAX_ITEMS` of them, with the full count."""
    return {"names": names[:MAX_ITEMS], "count": len(names), "truncated": len(names) > MAX_ITEMS}


#: An id, label or version (ULIDs, ``flaky-agent-1``, ``0.110.0.dev3+g1``): no
#: character a path, URL, e-mail address or sentence needs (``/``, ``\\``, ``:``,
#: ``@``, space).
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}")
#: An asset reference: ``name@version``, or typed and pinned as
#: ``model:foo@1.0.0+sha256:<hex>``. Like a token, but ``:`` is allowed.
_ASSET_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+:-]{0,255}")
#: An ISO 8601 timestamp, as the lineage writer records ``created_at``.
_TIMESTAMP = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:?\d{2})?"
)
#: A capsule-relative file name: up to four segments, no ``..``, no absolute path.
_CAPSULE_REF = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,127}){0,3}"
)
#: A field name shown in ``withheld_edge_fields``; any other name is shown as
#: :data:`UNNAMED_FIELD`, so a key cannot carry content into the result.
_FIELD_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")
UNNAMED_FIELD: Final[str] = "<unnamed field>"
#: The cursor form ``get_capsule_lineage`` returns: a byte offset into the file.
_LINEAGE_CURSOR = re.compile(r"e:([0-9]{1,12})")


def _token(value: object) -> str | None:
    return value if isinstance(value, str) and _TOKEN.fullmatch(value) else None


def _asset_ref(value: object) -> str | None:
    return value if isinstance(value, str) and _ASSET_REF.fullmatch(value) else None


def _member(allowed: frozenset[str]) -> Callable[[object], str | None]:
    def check(value: object) -> str | None:
        return value if isinstance(value, str) and value in allowed else None

    return check


def _timestamp(value: object) -> str | None:
    return value if isinstance(value, str) and _TIMESTAMP.fullmatch(value) else None


#: Each returned top-level edge field and the check its value must pass.
_EDGE_CHECKS: Final[dict[str, Callable[[object], str | None]]] = {
    "schema_version": _token,
    "edge_id": _token,
    "edge_type": _member(EDGE_TYPES),
    "direction": _member(EDGE_DIRECTIONS),
    "created_at": _timestamp,
    "confidence": _member(EDGE_CONFIDENCES),
    "capsule_run_id": _token,
}
_ENDPOINT_CHECKS: Final[dict[str, Callable[[object], str | None]]] = {
    "kind": _member(ENDPOINT_KINDS),
    "run_id": _token,
    "asset_ref": _asset_ref,
}


#: Returned by ``diff_capsules`` in place of a value the summary would withhold.
NOT_IN_FORM: Final[str] = "[value withheld: not in the field's form]"


def _shown_name(name: str) -> str:
    """A file name the author chose, or :data:`NOT_IN_FORM` when it could be prose."""
    from novafabric.trust.novaseal._quoted import is_name_path  # noqa: PLC0415

    return name if is_name_path(name) else NOT_IN_FORM


def _file_list(names: list[str]) -> dict[str, Any]:
    """:func:`_name_list` of file names, each in place but only in a name's form."""
    listed = _name_list(names)
    listed["names"] = [_shown_name(name) for name in listed["names"]]
    return listed


#: The removed-seal findings whose every variable part is in NovaFabric's own form: the
#: run id it names, and the folder a seal was renamed to (anyone can name a folder).
_KEPT_SEAL: Final[str] = r"\.seal\.unsealed-\d{8}T\d{6}Z(?:-\d+)?"
_KEPT_SEALS: Final[str] = rf"{_KEPT_SEAL}(?:, {_KEPT_SEAL})*"
_PLAIN_REMOVED_SEAL: Final[tuple[re.Pattern[str], ...]] = (
    re.compile(
        rf"run {_TOKEN.pattern} was sealed \(the NovaSeal log holds its seal\), but \.seal/ is "
        r"gone and no unseal record explains it: this is tampering, not an unseal\. The "
        r"capsule's evidence (?:still matches|does not match) what was sealed\."
    ),
    re.compile(
        r"capsule is unsealed, and unseal-record\.json does not explain the removed seal at "
        rf"{_KEPT_SEALS}/"
    ),
    re.compile(
        rf"capsule is not sealed, {_KEPT_SEALS}/ is a kept seal, and unseal-record\.json "
        r"cannot be used \(\w+\)"
    ),
)
#: Returned for any other finding, such as one that quotes a name not in its form.
REMOVED_SEAL_WITHHELD: Final[str] = (
    "capsule is not sealed, and the sign of a removed seal (tampering or damage) has a "
    "detail that is withheld here; run nova verify on the capsule"
)


def _removed_seal_line(why: str) -> str:
    """The first line of a removed-seal finding, or :data:`REMOVED_SEAL_WITHHELD`."""
    from novafabric.trust.novaseal.removed_seal import CANNOT_TELL_SEALED  # noqa: PLC0415

    line = why.split("\n", 1)[0]
    if line == CANNOT_TELL_SEALED or any(p.fullmatch(line) for p in _PLAIN_REMOVED_SEAL):
        return line
    return REMOVED_SEAL_WITHHELD


#: Strings :func:`_bounded` itself writes in place of a value.
_MARKERS: Final[frozenset[str]] = frozenset(
    {TOO_LARGE, HUGE_NUMBER, "[nested value omitted]", "nan", "inf", "-inf"}
)


def _counts_only(value: Any) -> bool:
    """True for ``usage_totals``' form: plain names over numbers, nested or not."""
    if isinstance(value, dict):
        return all(
            _FIELD_NAME.fullmatch(key) and _counts_only(item) for key, item in value.items()
        )
    if isinstance(value, str):
        return value in _MARKERS
    return value is None or isinstance(value, int | float)


def _in_form(key: str, shown: Any) -> bool:
    """True when *shown*, a summary field after :func:`_bounded`, may be returned.

    A number, a boolean, null or a YAML timestamp (already ISO 8601 text) cannot
    carry text. Text is returned only in the field's form, never rewritten:
    otherwise a path, an address or an instruction comes back as written.
    """
    if shown is None or isinstance(shown, int | float):
        return True
    if key == "usage_totals":
        return _counts_only(shown)
    if not isinstance(shown, str):
        return False
    if shown in _MARKERS:
        return True
    if key in ("created_at", "finished_at"):
        return _TIMESTAMP.fullmatch(shown) is not None
    if key == "deployment_environment":
        from novafabric.capture.deployment_env import (  # noqa: PLC0415
            ENVIRONMENT_VALUE_PATTERN,
        )

        return ENVIRONMENT_VALUE_PATTERN.match(shown) is not None
    return _TOKEN.fullmatch(shown) is not None


def _summary_value(key: str, value: Any) -> Any:
    """*value* bounded, or :data:`NOT_IN_FORM`."""
    shown = _bounded(value)
    return shown if _in_form(key, shown) else NOT_IN_FORM


def _field_name(name: object) -> str:
    text = str(name)
    return text if _FIELD_NAME.fullmatch(text) else UNNAMED_FIELD


def _edge_view(record: dict[str, Any], withheld: set[str]) -> dict[str, Any]:
    """The structural fields of one lineage edge whose values have their expected form.

    A field outside the allowlist, or an allowlisted field whose value is not of its
    expected form (an enum member, an id-shaped token, a timestamp, a capsule-relative
    file name), is left out and its name added to *withheld*. Values are never
    rewritten: they are returned exactly or not at all.
    """
    view: dict[str, Any] = {}
    allowed = {*_EDGE_CHECKS, "emitter", "source", "target", "evidence_refs"}
    for key in record:
        if key not in allowed:
            withheld.add(_field_name(key))
    for key, check in _EDGE_CHECKS.items():
        if key in record:
            value = check(record[key])
            if value is None:
                withheld.add(key)
            else:
                view[key] = value
    emitter = record.get("emitter")
    if "emitter" in record and not isinstance(emitter, dict):
        withheld.add("emitter")
    elif isinstance(emitter, dict):
        shown: dict[str, str] = {}
        for key, item in emitter.items():
            value = _token(item) if key in ("name", "version") else None
            if value is None:
                withheld.add("emitter." + _field_name(key))
            else:
                shown[key] = value
        view["emitter"] = shown
    for end in ("source", "target"):
        endpoint: dict[str, Any] = record[end]
        shown = {}
        for key, item in endpoint.items():
            endpoint_check = _ENDPOINT_CHECKS.get(key)
            value = endpoint_check(item) if endpoint_check is not None else None
            if value is None:
                withheld.add(f"{end}." + _field_name(key))
            else:
                shown[key] = value
        view[end] = shown
    if "evidence_refs" in record:
        refs = record["evidence_refs"]
        kept = (
            [ref for ref in refs if isinstance(ref, str) and _CAPSULE_REF.fullmatch(ref)]
            if isinstance(refs, list)
            else []
        )
        if not isinstance(refs, list) or len(kept) < len(refs) or len(kept) > MAX_ITEMS:
            withheld.add("evidence_refs")
        view["evidence_refs"] = kept[:MAX_ITEMS]
    return view


def _lineage_page(
    data: bytes, start: int, page: int
) -> tuple[list[dict[str, Any]], int, int | None]:
    """Up to *page* usable edge records of ``lineage.jsonl``, from byte offset *start*.

    Returns the records, the number of unusable lines passed over on the way, and
    the byte offset of the next usable-or-not line still to read (None at the end
    of the file). A page reads at most :data:`MAX_LINEAGE_SCAN_LINES` non-blank
    lines, so it can end with fewer than *page* records and a next offset.
    A line is usable when it is a JSON object whose ``source`` and
    ``target`` are objects. Lines are split on ``\\n`` only, so a U+2028 inside a
    value does not cut an edge in two. Blank lines are not counted, and no
    unusable line is ever returned.
    """
    records: list[dict[str, Any]] = []
    skipped = 0
    scanned = 0
    pos = start
    if pos == 0 and data.startswith(b"\xef\xbb\xbf"):  # a UTF-8 BOM an editor added
        pos = 3
    while pos < len(data):
        newline = data.find(b"\n", pos)
        line_end = len(data) if newline < 0 else newline
        line = data[pos:line_end]
        if line.strip():
            if len(records) == page or scanned == MAX_LINEAGE_SCAN_LINES:
                return records, skipped, pos
            scanned += 1
            try:
                record = json.loads(line.decode("utf-8", errors="replace"))
            except (ValueError, RecursionError):
                record = None
            if (
                isinstance(record, dict)
                and isinstance(record.get("source"), dict)
                and isinstance(record.get("target"), dict)
            ):
                records.append(record)
            else:
                skipped += 1
        pos = line_end + 1
    return records, skipped, None


def _removed_seal(directory: Path) -> str | None:
    """Why this capsule, with no ``.seal``, is tampered with; None when it is not."""
    from novafabric.trust.novaseal.manifest_digest import removed_seal_detail  # noqa: PLC0415

    return removed_seal_detail(directory)


def _unsigned_seal(directory: Path) -> bool:
    """True for a ``.seal`` that holds no signed manifest: emptied, linked or special.

    Both members are read with ``lstat``, so no link is followed.
    """
    seal_dir = directory / ".seal"
    if not os.path.lexists(seal_dir):
        return False
    try:
        return not (
            stat.S_ISDIR(seal_dir.lstat().st_mode)
            and stat.S_ISREG((directory / SEALED_ENVELOPE).lstat().st_mode)
        )
    except OSError:
        return True


def _manifest_too_large(directory: Path) -> bool:
    """True when ``capsule.yaml`` is over :data:`MAX_REPLAY_MANIFEST_BYTES`."""
    try:
        status = (directory / "capsule.yaml").lstat()
    except OSError:
        return False  # the reader says what is wrong with it
    return stat.S_ISREG(status.st_mode) and status.st_size > MAX_REPLAY_MANIFEST_BYTES


def _tampered_flag(directory: Path, *, find_removal: bool = True) -> dict[str, Any]:
    """What the directory itself says against it; a key is absent when there is nothing.

    ``tampered: true`` for a removed seal or one with no signed manifest.
    ``torn_streams`` names the record streams that end in a partial record: a
    write was cut short and that record is lost, as ``nova validate``, ``replay``
    and ``diff`` report. Without *find_removal* a removed seal is not looked for:
    that parses the manifest.
    """
    flags: dict[str, Any] = {}
    if _unsigned_seal(directory) or (find_removal and _removed_seal(directory) is not None):
        flags["tampered"] = True
    torn = torn_jsonl_streams(directory)
    if torn:
        flags["torn_streams"] = [_shown_name(name) for name in torn]
    return flags


@dataclass(frozen=True)
class _SignedManifest(CapsuleManifest):
    """A sealed manifest, with the SHA-256 of the signed payload it was parsed from."""

    payload_sha256: str = ""


def _digest_fields(
    directory: Path, payload_sha256: str | None, *, removed: bool = False
) -> dict[str, Any]:
    """The seal's digest of the signed manifest, or why there is none.

    *payload_sha256* must come from the read whose signature verified.
    """
    from novafabric.trust.novaseal.manifest_digest import (  # noqa: PLC0415
        digest_fields,
        no_seal_digest_fields,
    )

    if payload_sha256:
        return digest_fields("signed", payload_sha256)
    if os.path.lexists(directory / ".seal"):
        return digest_fields("seal_invalid")
    return no_seal_digest_fields(directory, removed=removed)


#: ``wire_capture`` values under which every record the run counted is in the capsule.
_WIRE_CAPTURE_WHOLE: Final[frozenset[str]] = frozenset(
    {"installed", "installed-contended", "scoped-concurrent"}
)
#: ``wire_capture`` values that say calls may be missing from the capsule.
_WIRE_CAPTURE_GAPS: Final[frozenset[str]] = frozenset(
    {"unavailable", "not-reported", "none-active", "skipped-concurrent", "scoped-truncated"}
)


def _capture_gaps(manifest: dict[str, Any]) -> dict[str, dict[str, str]]:
    """``{"capture_gaps": {...}}`` when the manifest says something was not captured.

    Without it a ``model_call_count`` of 0 from a runner that cannot record calls reads as
    "no call was made". Only fixed words are returned, never the recorded reason.
    """
    metadata = manifest.get("metadata")
    tags = manifest.get("tags")
    metadata = metadata if isinstance(metadata, dict) else {}
    tags = tags if isinstance(tags, dict) else {}
    gaps: dict[str, str] = {}
    # Command capture and the SDK write ``metadata``; framework adapters write ``tags``.
    state = metadata.get("wire_capture", tags.get("wire_capture"))
    if state is not None and not (isinstance(state, str) and state in _WIRE_CAPTURE_WHOLE):
        known = isinstance(state, str) and state in _WIRE_CAPTURE_GAPS
        gaps["wire_capture"] = state if known else "unrecognised"
    if metadata.get("in_pod_capsule_sync") == "failed":
        gaps["in_pod_capsule_sync"] = "failed"
    if metadata.get("workload_output") == "incomplete":
        gaps["workload_output"] = "incomplete"
    return {"capture_gaps": gaps} if gaps else {}


def _capture_flags(manifest: dict[str, Any]) -> dict[str, bool]:
    """Whether capture stopped part way, or recorded tampering by the workload.

    Both live in ``metadata``, which the summary withholds: without these flags a
    capture killed half way reads as ``status: success``. The recorded notes are
    free text and are not returned.
    """
    metadata = manifest.get("metadata")
    return {
        "capture_incomplete": capture_incomplete_note(manifest) is not None,
        "capture_tampered": bool(
            isinstance(metadata, dict) and metadata.get("capture_tampered")
        ),
    }


def _lineage_seal_check(
    directory: Path, manifest: CapsuleManifest, state: str, data: bytes
) -> str:
    """The :data:`SEAL_CHECKS` key for the lineage bytes *data*.

    *manifest* comes from :meth:`EvidenceScope._read_manifest`, which refuses a
    signed payload whose signature does not verify.
    """
    if not manifest.sealed:
        return "seal_invalid" if os.path.lexists(directory / ".seal") else "unsealed"
    digests = manifest.data.get("evidence_digests")
    if not isinstance(digests, dict):
        return "no_digests"
    if "lineage.jsonl" not in digests:
        return "match" if state == "absent" else "not_covered"
    if state != "present":
        return "missing"
    entry = digests["lineage.jsonl"]
    actual = "sha256:" + hashlib.sha256(data).hexdigest()
    return "match" if isinstance(entry, dict) and entry.get("sha256") == actual else "modified"


class _ReplayInput(Exception):
    """A file replay reads that ``replay_support`` cannot use: ``(code, file name)``."""

    def __init__(self, code: str, name: str) -> None:
        super().__init__(code)
        self.code = code
        self.name = name


def _replay_file(
    directory: Path, name: str, max_bytes: int | None = None
) -> str | None:
    """The text of one capsule file replay reads, bounded; None when absent."""
    try:
        data = read_capsule_file(
            directory,
            name,
            max_bytes=MAX_REPLAY_FILE_BYTES if max_bytes is None else max_bytes,
            operation=_OPERATION,
        )
        return decode_utf8(data)
    except FileNotFoundError:
        return None
    except CapsuleFileTooLargeError:
        raise _ReplayInput("input_too_large", name) from None
    except (CapsuleEntryError, OSError, ValueError):
        raise _ReplayInput("required_file_unusable", name) from None


def _replay_yaml(name: str, text: str) -> Any:
    try:
        return _bounded_yaml.safe_load(text)
    except YamlLimitError:
        raise _ReplayInput("input_too_large", name) from None
    except (yaml.YAMLError, ValueError, RecursionError):
        raise _ReplayInput("required_file_unusable", name) from None


def _replay_mapping(
    directory: Path, name: str, max_bytes: int | None = None
) -> dict[str, Any] | None:
    text = _replay_file(directory, name, max_bytes)
    if text is None:
        return None
    value = _replay_yaml(name, text) or {}
    if not isinstance(value, dict):
        raise _ReplayInput("required_file_unusable", name)
    return value


def _replay_records(directory: Path, name: str) -> tuple[list[dict[str, Any]], int]:
    """The records of one call stream, and how many lines are not JSON.

    Such a line is passed over, as ``nova replay`` does, and counted so that the
    answer can say so; a line that is JSON but no object is unusable."""
    records: list[dict[str, Any]] = []
    skipped = 0
    for line in split_lines(_replay_file(directory, name) or ""):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            skipped += 1
            continue
        except (ValueError, RecursionError):
            raise _ReplayInput("required_file_unusable", name) from None
        if not isinstance(record, dict):
            raise _ReplayInput("required_file_unusable", name)
        if len(records) == MAX_REPLAY_RECORDS:
            raise _ReplayInput("input_too_large", name)
        records.append(record)
    return records, skipped


def _response_texts(model_calls: list[dict[str, Any]]) -> list[bool]:
    """One entry per response ``--mode semantic`` would compare: whether it has text."""
    has_text = []
    for record in model_calls:
        choices = record.get("gen_ai.response.choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            message = choices[0].get("message")
            if isinstance(message, dict):
                has_text.append(bool(message.get("content")))
    return has_text


def _replay_modes(directory: Path, seal_invalid: bool) -> tuple[dict[str, Any], dict[str, int]]:
    """Per mode, what stops ``nova replay`` up front. Codes and counts only.

    Also returns the call lines that are not JSON, per file: replay leaves them out.

    Calls the checks the engine calls, in the engine's order, and writes nothing.
    No message of theirs is returned: they quote the command line and tool names.
    One check is left out: tool-call schema drift, which evaluates schemas the capsule
    supplies.
    """
    from novafabric.capture.record_roles import (  # noqa: PLC0415
        legacy_link_pairs,
        logical_model_calls,
    )
    from novafabric.replay._contract import (  # noqa: PLC0415
        interceptable_tool_calls,
        not_served_tool_calls,
        proxy_pairs,
    )
    from novafabric.replay._echo_recovery import (  # noqa: PLC0415
        recover_tool_results_from_echo,
    )
    from novafabric.replay._engine import _withheld_refusal, exact_findings  # noqa: PLC0415
    from novafabric.replay._errors import CapsuleNotReplayableError  # noqa: PLC0415
    from novafabric.replay._flags import ReplayFlags  # noqa: PLC0415
    from novafabric.replay._policy import (  # noqa: PLC0415
        PolicyEvaluator,
        ReplayPolicyMalformedError,
    )
    from novafabric.replay._recorded_pack import recorded_pack_of_text  # noqa: PLC0415
    from novafabric.replay._replayability import (  # noqa: PLC0415
        entry_files_unread,
        require_reexecution_plan,
    )
    from novafabric.replay._servability import not_servable_by_system  # noqa: PLC0415

    manifest = _replay_mapping(directory, "capsule.yaml")
    if manifest is None:
        raise _ReplayInput("required_file_missing", "capsule.yaml")
    policy = _replay_mapping(directory, "replay.yaml", MAX_REPLAY_YAML_BYTES) or {}
    lock_text = _replay_file(directory, "env.lock", MAX_REPLAY_YAML_BYTES)
    env_lock = None if lock_text is None else _replay_yaml("env.lock", lock_text)
    recorded, lost_models = _replay_records(directory, "model-calls.jsonl")
    if legacy_link_pairs(recorded) > MAX_REPLAY_RECORD_PAIRS:
        raise _ReplayInput("input_too_large", "model-calls.jsonl")
    model_calls = logical_model_calls(recorded)
    tool_calls, lost_tools = _replay_records(directory, "tool-calls.jsonl")
    if proxy_pairs(tool_calls) > MAX_REPLAY_RECORD_PAIRS:
        raise _ReplayInput("input_too_large", "tool-calls.jsonl")
    skipped = {
        name: count
        for name, count in (("model-calls.jsonl", lost_models), ("tool-calls.jsonl", lost_tools))
        if count
    }

    modes: dict[str, dict[str, Any]] = {
        name: {"blockers": [], "notes": ["call_lines_not_read"] if skipped else []}
        for name in _REPLAY_MODES
    }

    def block(mode: str, code: str, **detail: Any) -> None:
        modes[mode]["blockers"].append({"code": code, **detail})

    if seal_invalid:
        block("mocked", "capsule_seal_invalid")
        block("intervention", "capsule_seal_invalid")
    responses = _response_texts(model_calls)
    if len(responses) < 2:
        modes["semantic"]["notes"].append("no_score_fewer_than_two_responses")
    elif not any(responses):  # tool-call-only turns: nothing to compare
        modes["semantic"]["notes"].append("no_score_no_response_text")

    # A schema the capsule supplies is never evaluated here: a "pattern" in it can
    # backtrack for hours holding the GIL, which no call timeout can interrupt.
    drift_unchecked = any(
        call.get("arguments_schema_ref") or call.get("result_schema_ref") for call in tool_calls
    )
    if drift_unchecked:
        modes["exact"]["notes"].append("schema_drift_not_checked")
    with entry_files_unread():
        for code, _message in exact_findings(
            env_lock if isinstance(env_lock, dict) else {}, model_calls, None, manifest,
            unreadable=skipped,
        ):
            if not any(b["code"] == code for b in modes["exact"]["blockers"]):
                block("exact", code)
        guard: str | None = None
        reexecutes = True
        try:
            require_reexecution_plan(manifest, "mocked")
        except CapsuleNotReplayableError as exc:
            reexecutes, guard = False, exc.guard
    # A server reads no file a capsule names, so this one guard cannot be decided here.
    undecided = guard == "entry_not_verifiable"
    if not reexecutes:
        detail = {} if guard is None else {"guard": guard}
        if undecided:
            modes["mocked"]["notes"].append("entry_file_not_checked")
        else:
            block("mocked", "no_reexecutable_command", **detail)
        modes["intervention"]["notes"].append(
            "entry_file_not_checked" if undecided else "workload_not_reexecuted"
        )
    modes["intervention"]["notes"].append("needs_intervention_file")
    if undecided:
        modes["exact"]["blockers"] = [
            b for b in modes["exact"]["blockers"] if b["code"] != "no_reexecutable_command"
        ]
        modes["exact"]["notes"].append("entry_file_not_checked")
    if _withheld_refusal(recorded, tool_calls) is not None:
        block("intervention", "content_withheld")

    try:
        proof = _replay_file(directory, "redaction-proof.json")
    except _ReplayInput:  # as in the engine: a proof that cannot be used states no version
        proof = None
    served = recover_tool_results_from_echo(
        tool_calls, recorded, pack=recorded_pack_of_text(proof)
    )
    try:
        evaluator = PolicyEvaluator(policy, ReplayFlags(mode="mocked"))
    except ReplayPolicyMalformedError:
        block("mocked", "replay_policy_malformed")
        block("intervention", "replay_policy_malformed")
    else:
        coverage = evaluator.coverage(served)
        unservable = not_servable_by_system(recorded, coverage)
        if unservable:
            block(
                "mocked",
                "model_call_not_servable",
                count=sum(int(v.get("count", 0)) for v in unservable.values()),
                lifted_by="--permissive",
            )
        withheld = _withheld_refusal(recorded, interceptable_tool_calls(served), coverage)
        if withheld is not None:
            block("mocked", "content_withheld")
        not_served = not_served_tool_calls(served, coverage)
        if not_served:
            block("mocked", "tool_surface_not_served", lifted_by="--permissive")
        # Intervention intercepts no tool: every allow=false stops a strict one.
        denies = evaluator.unheld_denies(served) if reexecutes or undecided else []
        if denies:
            block(
                "intervention",
                "tool_override_unenforceable",
                count=len(denies),
                lifted_by="--permissive",
            )
        unenforceable = evaluator.unenforceable_overrides(served)
        if unenforceable:
            block(
                "mocked",
                "tool_override_unenforceable",
                count=len(unenforceable),
                lifted_by="--permissive",
            )

    for name, mode in modes.items():
        mode["status"] = (
            "blocked"
            if mode["blockers"]
            else "unknown"
            if (undecided and name in ("mocked", "exact"))
            or (drift_unchecked and name == "exact")
            else "no_known_blocker"
        )
        mode["reexecutes_workload"] = name == "mocked" or (
            name == "intervention" and reexecutes
        )
    return modes, skipped


def _scope_directories(root: Path, index: int) -> list[Path]:
    """The real directories directly under scope *root*, sorted.

    Raises ``scope_unreadable`` when the scope cannot be listed or its entries
    cannot be examined: an empty answer would read as "no capsules".
    """
    found: list[Path] = []
    try:
        for entry in sorted(root.iterdir()):
            try:
                mode = entry.lstat().st_mode
            except FileNotFoundError:
                continue  # removed since it was listed
            if stat.S_ISDIR(mode):
                found.append(entry)
    except OSError as exc:  # the type only: the text holds the host path
        raise EvidenceToolError(
            SCOPE_UNREADABLE, f"scope {index} cannot be read ({type(exc).__name__})"
        ) from None
    return found


def _marker_unreadable(directory: Path) -> bool:
    """True when a capsule marker cannot be examined, so "not a capsule" is unknown."""
    for marker in CAPSULE_MARKERS:
        try:
            (directory / marker).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True
    return False


def _is_unexaminable(exc: OSError) -> bool:
    """True when *exc* leaves it open whether the entry exists (a permission, I/O).

    A name too long for the file system cannot exist, so it is plainly absent.
    """
    return not isinstance(exc, FileNotFoundError | NotADirectoryError) and (
        exc.errno != errno.ENAMETOOLONG
    )


def _int_arg(name: str, value: object, *, default: int, low: int, high: int) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise EvidenceToolError(INVALID_ARGUMENT, f"{name} must be an integer")
    if not low <= value <= high:
        raise EvidenceToolError(INVALID_ARGUMENT, f"{name} must be between {low} and {high}")
    return value


@dataclass(frozen=True)
class EvidenceScope:
    """The scope directories a server may read, as canonical real paths."""

    roots: tuple[Path, ...]

    @classmethod
    def from_paths(cls, paths: Sequence[str | os.PathLike[str]]) -> EvidenceScope:
        """Resolve the operator's scope directories once.

        Raises:
            ScopeError: no directory was given, too many were, one is not a
                directory, or one resolves to the filesystem root.
        """
        if not paths:
            raise ScopeError("at least one scope directory is required")
        if len(paths) > MAX_SCOPE_ROOTS:
            raise ScopeError(f"at most {MAX_SCOPE_ROOTS} scope directories are accepted")
        roots: list[Path] = []
        for given in paths:
            real = Path(os.path.realpath(os.fspath(given)))
            if not real.is_dir():
                raise ScopeError(f"scope {os.fspath(given)!r} is not a directory")
            if real == Path(real.anchor):
                raise ScopeError(
                    f"scope {os.fspath(given)!r} is the filesystem root; name the "
                    "directory that holds your capsules"
                )
            if real not in roots:
                roots.append(real)
        return cls(tuple(roots))

    # -- addressing ---------------------------------------------------------

    def _root_indices(self, root: object) -> list[int]:
        if root is None:
            return list(range(len(self.roots)))
        if isinstance(root, bool) or not isinstance(root, int):
            raise EvidenceToolError(INVALID_ARGUMENT, "root must be an integer scope index")
        if not 0 <= root < len(self.roots):
            raise EvidenceToolError(
                INVALID_ARGUMENT, f"root must be between 0 and {len(self.roots) - 1}"
            )
        return [root]

    def resolve(self, capsule: object, root: object = None) -> tuple[int, Path]:
        """The ``(scope index, directory)`` of the capsule named *capsule*.

        Raises:
            EvidenceToolError: ``invalid_argument`` for a name that is not one
                safe path segment, ``outside_scope`` for a link or a name that
                resolves outside its scope directory, ``capsule_not_found``,
                or ``ambiguous_capsule`` when more than one scope holds it and
                no *root* was given.
        """
        if not isinstance(capsule, str):
            raise EvidenceToolError(INVALID_ARGUMENT, "capsule must be a string")
        found: list[tuple[int, Path]] = []
        unreadable: list[int] = []
        for index in self._root_indices(root):
            try:
                child = safe_child(self.roots[index], capsule, field="capsule")
            except UnsafePathSegmentError as exc:
                raise EvidenceToolError(INVALID_ARGUMENT, str(exc)) from None
            except PathEscapeError:
                raise EvidenceToolError(
                    OUTSIDE_SCOPE,
                    f"capsule {capsule!r} in scope {index} is a symbolic link or resolves "
                    "outside the scope directory; it is not followed",
                ) from None
            try:
                mode = child.lstat().st_mode
            except OSError as exc:
                if _is_unexaminable(exc):
                    unreadable.append(index)
                continue
            if not stat.S_ISDIR(mode):
                continue
            if self._is_capsule(child):
                found.append((index, child))
            elif _marker_unreadable(child):
                unreadable.append(index)
        if not found and unreadable:
            # "Not found" would say there is no such run, which was never established.
            raise EvidenceToolError(
                CAPSULE_UNREADABLE,
                f"capsule {capsule!r} in scopes {unreadable} cannot be examined",
            )
        if not found:
            raise EvidenceToolError(CAPSULE_NOT_FOUND, f"no capsule named {capsule!r} in scope")
        if unreadable and len(found) == 1:
            # The one that can be read need not be the one that was meant.
            raise EvidenceToolError(
                CAPSULE_UNREADABLE,
                f"capsule {capsule!r} is in scope {found[0][0]}, but scopes {unreadable} "
                "cannot be examined for the same name; pass root",
            )
        if len(found) > 1:
            raise EvidenceToolError(
                AMBIGUOUS_CAPSULE,
                f"capsule {capsule!r} exists in scopes {[i for i, _ in found]}; pass root",
            )
        return found[0]

    @staticmethod
    def _is_capsule(directory: Path) -> bool:
        return any(is_capsule_regular_file(directory, marker) for marker in CAPSULE_MARKERS)

    # -- output hygiene -----------------------------------------------------

    def _scrub(self, value: Any) -> Any:
        """Replace scope paths with ``<scope N>``, mask secrets, then cut every string.

        The order matters: cutting first could leave the head of a secret or of
        a scope path too short for its pattern to match, and return it.
        """
        from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415

        if isinstance(value, str):
            for index, root in enumerate(self.roots):
                value = value.replace(str(root), f"<scope {index}>")
            return _clip(redact_secrets_in_text(value))
        if isinstance(value, dict):
            return {self._scrub(k): self._scrub(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self._scrub(v) for v in value]
        return value

    def _clean(self, payload: dict[str, Any]) -> dict[str, Any]:
        cleaned: dict[str, Any] = self._scrub(payload)
        return cleaned

    # -- tools --------------------------------------------------------------

    def list_capsules(
        self, root: object = None, cursor: object = None, limit: object = None
    ) -> dict[str, Any]:
        """One page of the capsules directly under the scope directories.

        Linked entries and directories without a capsule marker are never
        listed. ``next_cursor`` is ``None`` on the last page. A capsule whose
        name is not one safe, decodable path segment (a non-UTF-8 byte name,
        a control or invisible formatting character) could never be named in
        a later call, so it is skipped and counted in ``skipped_unaddressable``.
        So is a name the secret-redaction pass would change (a 64-hex digest,
        say, matches a bare-key rule): it would be returned masked, so it could
        not be named either, and a cursor built from the masked text would
        resume the next page at the wrong place, skipping or repeating
        capsules.

        A directory whose markers cannot be examined is counted in
        ``skipped_unreadable``; a scope that cannot be read is an error.
        """
        from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415

        page = _int_arg("limit", limit, default=DEFAULT_PAGE_SIZE, low=1, high=MAX_PAGE_SIZE)
        indices = self._root_indices(root)
        start_index, after = self._parse_cursor(cursor, indices)
        items: list[dict[str, Any]] = []
        next_cursor: str | None = None
        skipped = 0
        unreadable = 0
        for index in indices:
            if index < start_index:
                continue
            for directory in _scope_directories(self.roots[index], index):
                name = directory.name
                if index == start_index and after is not None and name <= after:
                    continue
                if not self._is_capsule(directory):
                    unreadable += _marker_unreadable(directory)
                    continue
                if not is_safe_path_segment(name) or redact_secrets_in_text(name) != name:
                    skipped += 1
                    continue
                if len(items) == page:
                    last = items[-1]
                    next_cursor = f"{last['root']}/{last['capsule']}"
                    break
                items.append(
                    {
                        "root": index,
                        "capsule": name,
                        "sealed": os.path.lexists(directory / ".seal"),
                    }
                )
            if next_cursor is not None:
                break
        return self._clean(
            {
                # Built here and already bounded: at most MAX_PAGE_SIZE entries of
                # one safe path segment (<= 255 bytes) each.
                "capsules": items,
                "count": len(items),
                "next_cursor": next_cursor,
                "skipped_unaddressable": skipped,
                "skipped_unreadable": unreadable,
            }
        )

    def _parse_cursor(self, cursor: object, indices: list[int]) -> tuple[int, str | None]:
        if cursor is None:
            return indices[0], None
        if not isinstance(cursor, str) or "/" not in cursor:
            raise EvidenceToolError(INVALID_ARGUMENT, "cursor is not one this server returned")
        head, _, name = cursor.partition("/")
        # Compared as text: int() raises on "²" (which isdigit accepts) and on
        # a digit string past Python's conversion limit.
        if not name or head not in {str(index) for index in indices}:
            raise EvidenceToolError(INVALID_ARGUMENT, "cursor is not one this server returned")
        return int(head), name

    def get_capsule_summary(self, capsule: object, root: object = None) -> dict[str, Any]:
        """Allowlisted manifest fields of one capsule; never content, never verified here."""
        index, directory = self.resolve(capsule, root)
        manifest = self._read_manifest(directory)
        data = manifest.data
        marks = _tampered_flag(directory)
        signed = manifest.payload_sha256 if isinstance(manifest, _SignedManifest) else None
        fields = {
            key: _summary_value(key, data[key]) for key in SUMMARY_FIELDS if key in data
        }
        refused = [key for key, value in fields.items() if value == NOT_IN_FORM]
        for key in refused:
            del fields[key]
        withheld = sorted(
            {
                _field_name(_text(key))
                for key in data
                if key not in SUMMARY_FIELDS and key != "evidence_digests"
            }.union(refused)
        )
        digests = data.get("evidence_digests")
        evidence_files: dict[str, Any] | None = None
        if isinstance(digests, dict):
            names = sorted(_text(key) for key in digests)
            evidence_files = {
                "count": len(names),
                "names": [_shown_name(name) for name in names[:MAX_ITEMS]],
                "truncated": len(names) > MAX_ITEMS,
            }
        return self._clean(
            {
                "root": index,
                "capsule": directory.name,
                "manifest_source": manifest.source,
                "sealed": manifest.sealed,
                "signature_checked": False,
                **_digest_fields(directory, signed, removed="tampered" in marks),
                **_capture_flags(data),
                **_capture_gaps(data),
                **marks,
                "fields": fields,
                "withheld_fields": _bounded(withheld),
                "evidence_files": _bounded(evidence_files),
            }
        )

    @staticmethod
    def _read_manifest(directory: Path) -> CapsuleManifest:
        """The capsule's manifest (the signed payload when sealed), or a tool error.

        A sealed manifest is returned only when the envelope's DSSE signature
        verifies: an edited payload is not what was signed.
        """
        try:
            # Every tool that reads through here returns _tampered_flag.
            manifest = read_capsule_manifest(
                directory, operation=_OPERATION, flags_unusable_seal=True
            )
            if manifest is not None and manifest.sealed:
                manifest = EvidenceScope._signed_manifest(directory)
        except CapsuleManifestError as exc:
            reason = "a link, special file, over-size or not a mapping"
            if isinstance(exc.__cause__, YamlLimitError):
                reason = str(exc.__cause__)  # names the limit, never a path or a value
            elif isinstance(exc.__cause__, PermissionError):
                what = "seal" if exc.rel == SEALED_ENVELOPE else "manifest"
                raise EvidenceToolError(
                    CAPSULE_UNREADABLE,
                    f"the capsule's {what} cannot be read: no permission to read {exc.rel}",
                ) from None
            raise EvidenceToolError(
                CAPSULE_UNREADABLE,
                f"the capsule manifest {exc.rel} is present but cannot be used ({reason})",
            ) from None
        if manifest is None:
            raise EvidenceToolError(CAPSULE_UNREADABLE, "the capsule has no manifest")
        return manifest

    @staticmethod
    def _signed_manifest(directory: Path) -> CapsuleManifest:
        """The payload of one read of the envelope, after its signature verified."""
        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            derive_capsule_id,
        )
        from novafabric.trust.novaseal.envelope import (  # noqa: PLC0415
            verify_envelope_encoding,
        )

        try:
            raw = read_capsule_file(
                directory,
                SEALED_ENVELOPE,
                max_bytes=MAX_ENVELOPE_BYTES,
                operation=_OPERATION,
            )
            verify_envelope_encoding(raw)
        except Exception:  # noqa: BLE001 - whatever stops the check, nothing is shown
            raise EvidenceToolError(
                CAPSULE_UNREADABLE,
                "the sealed manifest's signature does not verify; run verify_capsule",
            ) from None
        return _SignedManifest(
            manifest_view(signed_payload(raw)),
            SEALED_ENVELOPE,
            payload_sha256=derive_capsule_id(raw),
        )

    def diff_capsules(
        self,
        capsule_a: object,
        capsule_b: object,
        root_a: object = None,
        root_b: object = None,
    ) -> dict[str, Any]:
        """Compare what two manifests claim: summary fields and evidence digests.

        Opens no evidence file and returns no digest value; fields outside
        :data:`SUMMARY_FIELDS` are not compared. The claims are not verified.
        """
        index_a, dir_a, manifest_a = self._diff_side("a", capsule_a, root_a)
        index_b, dir_b, manifest_b = self._diff_side("b", capsule_b, root_b)
        data_a, data_b = manifest_a.data, manifest_b.data

        same: list[str] = []
        different: dict[str, Any] = {}
        only_a: dict[str, Any] = {}
        only_b: dict[str, Any] = {}
        not_compared: list[str] = []
        for key in SUMMARY_FIELDS:
            if key in data_a and key in data_b:
                print_a, print_b = _fingerprint(data_a[key]), _fingerprint(data_b[key])
                if print_a is None or print_b is None:
                    not_compared.append(key)
                elif print_a == print_b:
                    same.append(key)
                else:
                    different[key] = {
                        "a": _summary_value(key, data_a[key]),
                        "b": _summary_value(key, data_b[key]),
                    }
            elif key in data_a:
                only_a[key] = _summary_value(key, data_a[key])
            elif key in data_b:
                only_b[key] = _summary_value(key, data_b[key])

        recorded_a, digests_a = _digests(data_a)
        recorded_b, digests_b = _digests(data_b)
        files_only_a: list[str] = []
        files_only_b: list[str] = []
        digest_differs: list[str] = []
        same_count = 0
        if recorded_a == recorded_b == RECORDED_PRESENT:
            files_only_a = sorted(set(digests_a) - set(digests_b))
            files_only_b = sorted(set(digests_b) - set(digests_a))
            common = set(digests_a) & set(digests_b)
            digest_differs = sorted(n for n in common if digests_a[n] != digests_b[n])
            same_count = len(common) - len(digest_differs)

        def side(index: int, directory: Path, manifest: CapsuleManifest) -> dict[str, Any]:
            return {
                "root": index,
                "capsule": directory.name,
                "manifest_source": manifest.source,
                "sealed": manifest.sealed,
                **_capture_flags(manifest.data),
                **_capture_gaps(manifest.data),
                **_tampered_flag(directory),
            }

        result = self._clean(
            {
                "a": side(index_a, dir_a, manifest_a),
                "b": side(index_b, dir_b, manifest_b),
                "signature_checked": False,
                "basis": DIFF_BASIS,
                "fields": {
                    "same": same,
                    "different": different,
                    "only_a": only_a,
                    "only_b": only_b,
                    "not_compared": not_compared,
                },
                "evidence_files": {
                    "recorded": {"a": recorded_a, "b": recorded_b},
                    "only_a": _file_list(files_only_a),
                    "only_b": _file_list(files_only_b),
                    "digest_differs": _file_list(digest_differs),
                    "same_count": same_count,
                },
            }
        )
        # Values are compared whole but shown cut, masked and bounded: say so when
        # two different values look the same once shown.
        for shown in result["fields"]["different"].values():
            shown["display_identical"] = shown["a"] == shown["b"]
        return result

    def _diff_side(
        self, side: str, capsule: object, root: object
    ) -> tuple[int, Path, CapsuleManifest]:
        """Resolve and read one side of a diff; a refusal names the side."""
        try:
            index, directory = self.resolve(capsule, root)
            return index, directory, self._read_manifest(directory)
        except EvidenceToolError as exc:
            message = exc.message.replace("; pass root", f"; pass root_{side}")
            if message.startswith("root must"):
                message = f"root_{side}" + message[len("root") :]
            raise EvidenceToolError(exc.code, f"capsule_{side}: {message}") from None

    def get_capsule_lineage(
        self,
        capsule: object,
        root: object = None,
        cursor: object = None,
        limit: object = None,
    ) -> dict[str, Any]:
        """One page of a capsule's own lineage edges (structure only) and its run links.

        Reads ``lineage.jsonl`` inside the capsule and never the registry lineage
        store. The file is not checked against the seal. A page parses only its
        own lines: ``next_cursor`` is a byte offset into the file.
        """
        page = _int_arg("limit", limit, default=DEFAULT_LINEAGE_PAGE, low=1, high=MAX_LINEAGE_PAGE)
        start = self._lineage_cursor(cursor)
        index, directory = self.resolve(capsule, root)
        manifest = self._read_manifest(directory)

        run_links: dict[str, str] = {}
        withheld_links: list[str] = []
        for key in RUN_LINK_FIELDS:
            if manifest.data.get(key) is not None:
                value = _token(manifest.data[key])
                if value is None:
                    withheld_links.append(key)
                else:
                    run_links[key] = value

        state = "present"
        data = b""
        try:
            data = read_capsule_file(
                directory, "lineage.jsonl", max_bytes=MAX_LINEAGE_BYTES, operation=_OPERATION
            )
        except FileNotFoundError:
            state = "absent"
        except (CapsuleEntryError, OSError, ValueError):
            state = "unusable"
        seal_check = _lineage_seal_check(directory, manifest, state, data)
        removed = _removed_seal(directory)
        if removed is not None:
            seal_check = "seal_removed"
        if seal_check not in SHOWN_SEAL_CHECKS:
            data, start = b"", 0
            if seal_check in ("seal_invalid", "seal_removed"):
                run_links, withheld_links = {}, []
        if start and (start > len(data) or data[start - 1 : start] != b"\n"):
            raise EvidenceToolError(INVALID_ARGUMENT, "cursor is not one this server returned")
        records, skipped, next_offset = _lineage_page(data, start, page)

        withheld: set[str] = set()
        edges = [_edge_view(record, withheld) for record in records]
        names = sorted(withheld)
        return self._clean(
            {
                "root": index,
                "capsule": directory.name,
                "manifest_source": manifest.source,
                "sealed": manifest.sealed,
                "signature_checked": False,
                **_capture_flags(manifest.data),
                **_tampered_flag(directory),
                "seal_check": seal_check,
                "basis": LINEAGE_BASIS,
                "run_links": run_links,
                "withheld_run_links": withheld_links,
                "lineage_file": state,
                "edges": edges,
                "count": len(edges),
                "withheld_edge_fields": _name_list(names),
                "skipped_lines": skipped,
                "next_cursor": None if next_offset is None else f"e:{next_offset}",
            }
        )

    @staticmethod
    def _lineage_cursor(cursor: object) -> int:
        if cursor is None:
            return 0
        match = _LINEAGE_CURSOR.fullmatch(cursor) if isinstance(cursor, str) else None
        if match is None:
            raise EvidenceToolError(INVALID_ARGUMENT, "cursor is not one this server returned")
        return int(match.group(1))

    def replay_support(self, capsule: object, root: object = None) -> dict[str, Any]:
        """Which ``nova replay`` modes have no known blocker. Executes nothing.

        ``status`` per mode is ``blocked``, ``unknown`` or ``no_known_blocker``;
        the last says only that no up-front refusal was found.
        """
        from novafabric.replay._capsule_seal import read_capsule_seal  # noqa: PLC0415

        index, directory = self.resolve(capsule, root)
        oversized = _manifest_too_large(directory)
        if not is_capsule_regular_file(directory, ".seal/manifest.dsse") and os.path.lexists(
            directory / ".seal"
        ):
            seal = {"state": "invalid"}  # emptied or linked: nothing is opened through it
            refused = True
        elif oversized:
            seal = {"state": "not_checked"}  # every seal check parses the manifest
            refused = False
        else:
            seal = read_capsule_seal(directory).as_dict()
            refused = read_capsule_seal(directory, serving=True).state == "invalid"
        flags: dict[str, bool] = {}
        skipped: dict[str, int] = {}
        try:
            if oversized:
                raise _ReplayInput("input_too_large", "capsule.yaml")
            # Read first: another file being unusable must not drop these flags.
            manifest = _replay_mapping(directory, "capsule.yaml")
            if manifest is not None:
                flags = _capture_flags(manifest)
            modes, skipped = _replay_modes(directory, refused)
        except _ReplayInput as exc:
            status = "unknown" if exc.code == "input_too_large" else "blocked"
            modes = {
                name: {"status": status, "blockers": [{"code": exc.code, "file": exc.name}]}
                for name in _REPLAY_MODES
            }
        return self._clean(
            {
                "root": index,
                "capsule": directory.name,
                "basis": REPLAY_SUPPORT_BASIS,
                "executed": False,
                "seal": seal,
                **flags,
                **_tampered_flag(directory, find_removal=not oversized),
                **({"skipped_lines": skipped} if skipped else {}),
                "modes": modes,
            }
        )

    def verify_capsule(self, capsule: object, root: object = None) -> dict[str, Any]:
        """Verify one capsule offline, from the capsule alone. Fails closed."""
        index, directory = self.resolve(capsule, root)
        try:
            manifest_data = self._read_manifest(directory).data
        except EvidenceToolError:
            manifest_data = {}  # the verifier below says why the capsule fails
        flags = _capture_flags(manifest_data)
        base: dict[str, Any] = {
            "root": index,
            "capsule": directory.name,
            "verification_level": VERIFICATION_LEVEL,
            # A seal shows that files are as sealed, never that every event was written.
            "completeness": "not_checked",
            "not_covered_by_seal": None,
        }
        try:
            seal_mode: int | None = (directory / ".seal").lstat().st_mode
        except FileNotFoundError:
            seal_mode = None
        except OSError:
            seal_mode = 0  # present but unreadable: refused below, never "unsealed"

        kind: IncompleteKind | None = "marker" if flags["capture_incomplete"] else None
        if kind is None and seal_mode is None:
            kind = incomplete_capsule_kind(directory)
        elif kind is None and manifest_marks_incomplete(directory):
            kind = "marker"
        flags["capture_incomplete"] = kind is not None
        incomplete = [] if kind is None else [incomplete_capsule_message(kind, directory)]

        if seal_mode is None:
            removed = _removed_seal(directory)
            why = (
                "capsule is not sealed (no .seal/ directory)"
                if removed is None
                else _removed_seal_line(removed)
            )
            return self._clean(
                {
                    **base,
                    **flags,
                    **_tampered_flag(directory),
                    "sealed": False,
                    **_digest_fields(directory, None, removed=removed is not None),
                    "valid": False,
                    "errors": [why, *incomplete],
                }
            )
        if not stat.S_ISDIR(seal_mode):
            # A linked or special .seal is planted, never written by NovaFabric:
            # refuse it before anything opens a member through it.
            return self._clean(
                {
                    **base,
                    **flags,
                    **_tampered_flag(directory),
                    "sealed": True,
                    **_digest_fields(directory, None),
                    "valid": False,
                    "errors": [".seal is a link or not a directory; it is not followed"],
                }
            )
        from novafabric.trust.novaseal.capsule_verify import verify_capsule  # noqa: PLC0415
        from novafabric.trust.novaseal.manifest_digest import (  # noqa: PLC0415
            report_digest_fields,
        )

        report = verify_capsule(directory, None)
        result = report.result
        errors = report.all_errors(quote_free_text=False)
        errors.extend(line for line in incomplete if line not in errors)
        flags["capture_tampered"] = report.capture_tampered is not None
        uncovered = (
            _file_list(list(report.binding.unlisted)) if report.binding.digests_present else None
        )
        return self._clean(
            {
                **base,
                **flags,
                **_tampered_flag(directory),
                "not_covered_by_seal": uncovered,
                "sealed": True,
                **report_digest_fields(report),
                "valid": bool(report.valid) and not incomplete,
                "signature_ok": bool(result.signature_ok),
                "capsule_binding_ok": bool(report.binding.ok),
                "capsule_id_ok": bool(report.capsule_id_ok),
                "timestamp_ok": result.timestamp_ok,
                "timestamp_trust": _bounded(result.timestamp_trust),
                "log_inclusion": _bounded(result.log_inclusion),
                "identity_trust": _bounded(result.identity_trust),
                "unanchored_claims": _bounded(report.strict_claims()),
                # First line only: a parser error goes on to quote the file it
                # could not parse, which can hold the command line or the host.
                "errors": [str(e).split("\n", 1)[0] for e in errors[:MAX_ERRORS]],
                "errors_truncated": len(errors) > MAX_ERRORS,
            }
        )

    def _open_bundle(self, bundle: object, root: object) -> tuple[int, str, BinaryIO]:
        """The ``(scope index, file name, handle)`` of the bundle named *bundle*."""
        if not (
            isinstance(bundle, str)
            and is_safe_path_segment(bundle)
            and bundle.endswith(".zip")
        ):
            raise EvidenceToolError(
                INVALID_ARGUMENT, "bundle must be the name of a .zip file directly in scope"
            )
        found: list[int] = []
        unreadable: list[int] = []
        for index in self._root_indices(root):
            try:
                (self.roots[index] / bundle).lstat()
            except OSError as exc:
                if _is_unexaminable(exc):
                    unreadable.append(index)
                continue
            found.append(index)
        if not found and unreadable:
            raise EvidenceToolError(
                BUNDLE_UNREADABLE, f"bundle {bundle!r} in scopes {unreadable} cannot be examined"
            )
        if not found:
            raise EvidenceToolError(BUNDLE_NOT_FOUND, f"no bundle named {bundle!r} in scope")
        if unreadable and len(found) == 1:
            raise EvidenceToolError(
                BUNDLE_UNREADABLE,
                f"bundle {bundle!r} is in scope {found[0]}, but scopes {unreadable} "
                "cannot be examined for the same name; pass root",
            )
        if len(found) > 1:
            raise EvidenceToolError(
                AMBIGUOUS_BUNDLE, f"bundle {bundle!r} exists in scopes {found}; pass root"
            )
        try:
            handle = open_capsule_file(self.roots[found[0]], bundle, operation=_OPERATION)
        except CapsuleLinkError:
            raise EvidenceToolError(
                OUTSIDE_SCOPE, f"bundle {bundle!r} is a symbolic link; it is not followed"
            ) from None
        except (CapsuleEntryError, OSError):
            raise EvidenceToolError(
                BUNDLE_UNREADABLE, f"bundle {bundle!r} is not a readable regular file"
            ) from None
        return found[0], bundle, handle

    def verify_bundle(self, bundle: object, root: object = None) -> dict[str, Any]:
        """Verify one Evidence Bundle offline, with the ``nova verify`` recipe. Fails closed.

        ``run_ids``, ``unsigned_members``, ``seal_notes`` and ``errors`` repeat a value
        the bundle's author chose only in its form; a run id or member name outside it
        is :data:`NOT_IN_FORM` at its place in the list.
        """
        from novafabric.diff._engine import ReadLimits  # noqa: PLC0415
        from novafabric.evidence.bundle import seal_notes_of  # noqa: PLC0415
        from novafabric.serve.evidence_verify import (  # noqa: PLC0415
            evidence_trust_anchors,
            verify_bundle_handle,
        )

        index, name, handle = self._open_bundle(bundle, root)
        with handle:
            if os.fstat(handle.fileno()).st_size > MAX_BUNDLE_BYTES:
                raise EvidenceToolError(
                    BUNDLE_UNREADABLE, f"the bundle is larger than {MAX_BUNDLE_BYTES} bytes"
                )
            try:
                anchors = evidence_trust_anchors()
            except Exception:  # noqa: BLE001 - a broken anchor is never "no anchor"
                raise EvidenceToolError(
                    BUNDLE_UNREADABLE, "the operator's evidence trust list cannot be used"
                ) from None
            try:
                check = verify_bundle_handle(
                    handle,
                    trusted_public_pems=anchors,
                    tsa_chain_check=lambda _token, _data: None,
                    proof_limits=ReadLimits(*_BUNDLE_PARSE_LIMITS),
                )
            except Exception as exc:  # noqa: BLE001 - hostile input: type only, no content
                raise EvidenceToolError(
                    BUNDLE_UNREADABLE,
                    f"the bundle cannot be verified ({type(exc).__name__})",
                ) from None
        report = check.fields()
        unsigned = _file_list(sorted(report.pop("unsigned_members")))
        report["run_ids"] = [_token(run_id) or NOT_IN_FORM for run_id in report["run_ids"]]
        report["seal_notes"] = [
            note
            for predicate in check.outcome.signatures.run_predicates
            for note in seal_notes_of(predicate, quote_free_text=False)
        ]
        errors = [
            *check.outcome.problems(quote_free_text=False),
            *check.timestamp_errors,
        ]
        return self._clean(
            {
                "root": index,
                "bundle": name,
                "verification_level": BUNDLE_VERIFICATION_LEVEL,
                "valid": check.ok,
                # Signed records can be whole while the capture was not.
                "completeness": "not_checked",
                **{key: _bounded(value) for key, value in report.items()},
                "unsigned_members": unsigned,
                # First line only: a parser error goes on to quote the file.
                "errors": [str(e).split("\n", 1)[0] for e in errors[:MAX_ERRORS]],
                "errors_truncated": len(errors) > MAX_ERRORS,
            }
        )
