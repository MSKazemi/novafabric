"""Capsule content full-text search index (ADR-0204 P1, experimental).

A persisted SQLite FTS5 index over the **redacted** text of local run
capsules, stored in the registry database beside ``runs_cache``. Same
contract as ``runs_cache``: a derived, rebuildable cache — never the source
of truth; per-run deletable; rebuilt from disk by ``nova search --reindex``.

Normative invariants (``the private design/spec/content-search-v0.md``):

1. **Corpus ⊆ secret-scan targets** — only files listed in
   :data:`novafabric.capture.secrets.SCAN_TARGETS` are ever indexed.
   :class:`StreamNotAllowedError` guards this at write time. Since ADR-0209
   the scanner covers more streams than the v0 corpus, so the corpus is
   **pinned** to :data:`_CORPUS` (a strict subset) rather than derived from
   ``SCAN_TARGETS``; indexing the extended event streams is ADR-0204 P2 and
   requires a ``corpus_rev`` bump.
2. **Post-redaction only** — a capsule is indexed only after ``capsule.yaml``
   exists, which every in-tree capture path writes *after*
   ``SecretScannerV0.scan_and_redact()`` has run.
3. **User input is data, never syntax** — :func:`build_match_expression`
   quotes every token as an FTS5 string literal; bare FTS5 operators in user
   input are matched literally.
4. **Size bounds** — per-doc, per-capsule, and per-source-file caps below,
   plus per-record, per-manifest and per-run limits on what one run makes the
   indexer hold. A run over a limit is indexed in part, counted and logged,
   and a search that covers it says its results are incomplete.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import (
    CapsuleRootChangedError,
    capsule_roots_held,
    check_capsule_root_pins,
    open_capsule_member_or_none,
)
from novafabric._lines import MAX_JSONL_LINE_BYTES, iter_bounded_lines
from novafabric._time_bounds import lower_bound, upper_bound
from novafabric.capture.secrets import SCAN_TARGETS

logger = logging.getLogger(__name__)

# ── constants (spec §"Size bounds", §"Snippet format") ───────────────────

CORPUS_REV = "v0"
DEFAULT_MAX_DOC_BYTES = 64 * 1024
DEFAULT_MAX_DOCS_PER_CAPSULE = 10_000
MAX_SOURCE_FILE_BYTES = 256 * 1024 * 1024
DEFAULT_MAX_LINE_BYTES = MAX_JSONL_LINE_BYTES  # one JSONL record
DEFAULT_MAX_RUN_BYTES = 32 * 1024 * 1024  # text indexed from one run's records
# A YAML value costs more to hold than a JSON one, so capsule.yaml gets this
# fraction of the record value limit.
_MANIFEST_VALUE_DIVISOR = 8
#: What starts another YAML value: a line break, or a flow or sequence marker.
_YAML_VALUE_MARKS = (b"\n", b"\r", b"\xc2\x85", b"\xe2\x80\xa8", b",", b"[", b"{", b"- ")
# The values of one record, estimated before it is parsed from the `{`, `[` and
# `,` in its bytes (those inside strings count too).
DEFAULT_MAX_LINE_VALUES = 1_000_000
_MAX_LISTED_PARTIAL_RUNS = 20
SNIPPET_TOKENS = 12
SNIPPET_MARKERS = ("«", "»")
SNIPPET_ELLIPSIS = "…"
MAX_MATCHES_PER_RUN = 8
_SCAN_ROW_CAP = 5000  # hard bound on doc-level rows examined per query

# The v0 corpus, deliberately PINNED (not derived from SCAN_TARGETS): ADR-0209
# extended the secret scanner to the extended event streams, but their corpus
# inclusion is gated on ADR-0204 P2 + a corpus_rev bump. Invariant 1 (corpus ⊆
# SCAN_TARGETS) is enforced below and pinned by tests/query/test_content_index.py.
_CORPUS: tuple[tuple[str, str], ...] = (
    ("model-calls.jsonl", "model-call-messages"),
    ("tool-calls.jsonl", "tool-call-arguments"),
    ("trace.jsonl", "trace"),
    ("capsule.yaml", "capsule-yaml"),
)

if not set(_CORPUS) <= set(SCAN_TARGETS):  # pragma: no cover — import-time guard
    raise RuntimeError(
        "content-index corpus must be a subset of the secret-scan targets "
        "(ADR-0204 invariant 1)"
    )

_ALLOWED_STREAMS: frozenset[str] = frozenset(kind for _, kind in _CORPUS)

_DDL = """
CREATE TABLE IF NOT EXISTS capsule_docs (
    doc_id   INTEGER PRIMARY KEY,
    run_id   TEXT NOT NULL,
    stream   TEXT NOT NULL,
    ref      TEXT NOT NULL,
    line_no  INTEGER,
    text     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_capsule_docs_run ON capsule_docs(run_id);

CREATE VIRTUAL TABLE IF NOT EXISTS capsule_fts USING fts5(
    text,
    content='capsule_docs',
    content_rowid='doc_id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TABLE IF NOT EXISTS capsule_index_state (
    run_id     TEXT PRIMARY KEY,
    indexed_at TEXT NOT NULL,
    doc_count  INTEGER NOT NULL,
    skipped    INTEGER NOT NULL DEFAULT 0,
    corpus_rev TEXT NOT NULL
);
"""

FTS5_UNAVAILABLE_MSG = (
    "content search requires SQLite FTS5 (not available in this Python build)"
)


# ── errors ────────────────────────────────────────────────────────────────


class ContentSearchError(Exception):
    """Base error for the capsule content search subsystem."""


class ContentIndexUnavailableError(ContentSearchError):
    """The host SQLite build lacks the FTS5 extension."""


class StreamNotAllowedError(ContentSearchError):
    """Refusal to index a stream outside the secret-scan corpus (invariant 1)."""


class EmptyQueryError(ContentSearchError):
    """The query contains no searchable tokens."""


# ── availability / schema ─────────────────────────────────────────────────

_fts5_probe_result: bool | None = None


def fts5_available() -> bool:
    """True when this Python's ``sqlite3`` can create FTS5 tables (cached)."""
    global _fts5_probe_result  # noqa: PLW0603 — process-wide capability cache
    if _fts5_probe_result is None:
        probe = sqlite3.connect(":memory:")
        try:
            probe.execute("CREATE VIRTUAL TABLE __fts5_probe USING fts5(x)")
            _fts5_probe_result = True
        except sqlite3.OperationalError:
            _fts5_probe_result = False
        finally:
            probe.close()
    return _fts5_probe_result


def ensure_content_index(conn: sqlite3.Connection) -> None:
    """Create the content-index tables if absent. Idempotent, additive.

    Raises :class:`ContentIndexUnavailableError` when FTS5 is missing —
    metadata search (``runs_cache``) is unaffected either way.
    """
    if not fts5_available():
        raise ContentIndexUnavailableError(FTS5_UNAVAILABLE_MSG)
    # One transaction for the whole schema. ``executescript`` commits each
    # statement on its own, so the tables used to appear one by one, and a
    # concurrent delete saw ``capsule_docs`` without ``capsule_index_state``
    # ("no such table", an intermittent 500 on DELETE /api/runs/{id}). SQLite
    # DDL, including CREATE VIRTUAL TABLE, is transactional.
    try:
        conn.executescript("BEGIN IMMEDIATE;\n" + _DDL + "\nCOMMIT;")
    except sqlite3.Error:
        if conn.in_transaction:
            conn.rollback()
        raise


def content_index_enabled() -> bool:
    """False when ``NOVA_CONTENT_INDEX`` opts out of indexing at ingest."""
    return os.environ.get("NOVA_CONTENT_INDEX", "").strip().lower() not in {
        "off", "0", "false", "no",
    }


def _env_count(name: str, default: int, unit: int = 1) -> int:
    """*name* as a positive integer times *unit*, or *default* when unset or unusable."""
    raw = os.environ.get(name)
    if raw:
        try:
            return max(1, int(raw)) * unit
        except ValueError:
            pass
    return default


def _max_doc_bytes() -> int:
    return _env_count("NOVA_CONTENT_INDEX_MAX_DOC_KB", DEFAULT_MAX_DOC_BYTES, 1024)


def _max_line_bytes() -> int:
    return _env_count("NOVA_CONTENT_INDEX_MAX_LINE_KB", DEFAULT_MAX_LINE_BYTES, 1024)


def _max_run_bytes() -> int:
    return _env_count("NOVA_CONTENT_INDEX_MAX_RUN_KB", DEFAULT_MAX_RUN_BYTES, 1024)


def _max_line_values() -> int:
    return _env_count("NOVA_CONTENT_INDEX_MAX_LINE_VALUES", DEFAULT_MAX_LINE_VALUES)


def _max_docs_per_capsule() -> int:
    raw = os.environ.get("NOVA_CONTENT_INDEX_MAX_DOCS")
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    return DEFAULT_MAX_DOCS_PER_CAPSULE


# ── extraction (spec §"Indexed fields", corpus_rev = "v0") ────────────────


@dataclass
class Doc:
    """One indexed text unit — a row of ``capsule_docs``."""

    run_id: str
    stream: str
    ref: str
    line_no: int | None
    text: str


@dataclass
class IndexResult:
    """Outcome of indexing one capsule."""

    run_id: str
    doc_count: int
    skipped: int


@dataclass
class ReindexStats:
    """Outcome of a :func:`reindex` sweep."""

    indexed: int = 0
    removed: int = 0
    skipped_docs: int = 0
    errors: list[str] = field(default_factory=list)


def _truncate_utf8(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _strings_from_content(content: Any) -> list[str]:
    """String content of a message ``content`` field (str or parts list)."""
    if isinstance(content, str):
        return [content] if content else []
    out: list[str] = []
    if isinstance(content, list):
        for part in content:
            if isinstance(part, str) and part:
                out.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str) and text:
                    out.append(text)
    return out


def _extract_model_call(record: dict[str, Any]) -> str | None:
    pieces: list[str] = []
    messages = record.get("gen_ai.request.messages")
    if isinstance(messages, list):
        for m in messages:
            if isinstance(m, dict):
                pieces.extend(_strings_from_content(m.get("content")))
    choices = record.get("gen_ai.response.choices")
    if isinstance(choices, list):
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            message = choice.get("message")
            if isinstance(message, dict):
                pieces.extend(_strings_from_content(message.get("content")))
            else:
                pieces.extend(_strings_from_content(choice.get("content")))
    return "\n".join(pieces) if pieces else None


def _extract_tool_call(record: dict[str, Any]) -> str | None:
    pieces: list[str] = []
    for key in ("tool_name", "name"):
        name = record.get(key)
        if isinstance(name, str) and name:
            pieces.append(name)
            break
    arguments = record.get("arguments")
    if isinstance(arguments, str) and arguments:
        pieces.append(arguments)
    elif arguments is not None:
        try:
            pieces.append(json.dumps(arguments, ensure_ascii=False, default=str))
        except (TypeError, ValueError):  # pragma: no cover — default=str covers
            pass
    for key in ("result", "output", "summary"):
        value = record.get(key)
        if isinstance(value, str) and value:
            pieces.append(value)
        elif isinstance(value, (dict, list)):
            try:
                pieces.append(json.dumps(value, ensure_ascii=False, default=str))
            except (TypeError, ValueError):  # pragma: no cover
                pass
    return "\n".join(pieces) if pieces else None


def _extract_trace(record: dict[str, Any]) -> str | None:
    pieces: list[str] = []
    name = record.get("name")
    if isinstance(name, str) and name:
        pieces.append(name)
    attributes = record.get("attributes")
    if isinstance(attributes, dict):
        pieces.extend(v for v in attributes.values() if isinstance(v, str) and v)
    return "\n".join(pieces) if pieces else None


def _extract_capsule_yaml(manifest: dict[str, Any]) -> str | None:
    pieces: list[str] = []
    command = manifest.get("command")
    if isinstance(command, list):
        joined = " ".join(str(c) for c in command)
        if joined:
            pieces.append(joined)
    elif isinstance(command, str) and command:
        pieces.append(command)
    tags = manifest.get("tags")
    if isinstance(tags, dict):
        for k, v in tags.items():
            pieces.append(str(k))
            if isinstance(v, str) and v:
                pieces.append(v)
    elif isinstance(tags, list):
        pieces.extend(str(t) for t in tags)
    metadata = manifest.get("metadata")
    if isinstance(metadata, dict):
        pieces.extend(v for v in metadata.values() if isinstance(v, str) and v)
    return "\n".join(pieces) if pieces else None


_JSONL_EXTRACTORS = {
    "model-call-messages": _extract_model_call,
    "tool-call-arguments": _extract_tool_call,
    "trace": _extract_trace,
}


def _too_many_values(line: bytes, limit: int) -> bool:
    return line.count(b"{") + line.count(b"[") + line.count(b",") > limit


@dataclass
class _Left:
    """What one run's extraction left out, by reason."""

    over_record: int = 0
    over_run: int = 0
    over_docs: int = 0
    over_manifest: int = 0
    cut: int = 0  # indexed, but only up to the document limit
    unusable: int = 0  # malformed, a link, a special file, over the file cap

    @property
    def over_limits(self) -> int:
        return (
            self.over_record + self.over_run + self.over_docs
            + self.over_manifest + self.cut
        )


def _manifest_docs(path: Path, run_id: str, stream: str, left: _Left) -> list[Doc]:
    """The document of ``capsule.yaml``: none, or one. It has its own limits."""
    import yaml  # noqa: PLC0415 — heavy import kept off module load

    from novafabric import _bounded_yaml  # noqa: PLC0415
    from novafabric.serve.capsule_loader import (  # noqa: PLC0415
        index_max_manifest_bytes,
    )

    handle = open_capsule_member_or_none(path, operation="the content index")
    if handle is None:  # a link or special file: never followed
        left.unusable += 1
        return []
    max_bytes = index_max_manifest_bytes()
    try:
        with handle:
            raw = handle.read(max_bytes + 1)
    except OSError:
        left.unusable += 1
        return []
    max_values = _max_line_values() // _MANIFEST_VALUE_DIVISOR
    if len(raw) > max_bytes or sum(raw.count(m) for m in _YAML_VALUE_MARKS) > max_values:
        left.over_manifest += 1
        return []
    try:
        manifest = _bounded_yaml.safe_load_capsule(raw.decode("utf-8", errors="replace")) or {}
    except yaml.YAMLError:
        left.unusable += 1
        return []
    if not isinstance(manifest, dict):
        left.unusable += 1
        return []
    text = _extract_capsule_yaml(manifest)
    if not text:
        return []
    kept = _truncate_utf8(text, _max_doc_bytes())
    if kept != text:
        left.cut += 1
    return [Doc(run_id=run_id, stream=stream, ref=path.name, line_no=None, text=kept)]


def _record_docs(
    path: Path,
    run_id: str,
    stream: str,
    left: _Left,
    *,
    byte_share: int,
    doc_share: int,
) -> tuple[list[Doc], int]:
    """The documents of one record file and the text bytes they take.

    The file is read a line at a time. Once a record does not fit in
    *byte_share*, the rest of the file is counted without being parsed.
    """
    handle = open_capsule_member_or_none(path, operation="the content index")
    if handle is None:  # a link or special file: never followed
        left.unusable += 1
        return [], 0
    extractor = _JSONL_EXTRACTORS[stream]
    max_doc_bytes = _max_doc_bytes()
    max_line_values = _max_line_values()
    docs: list[Doc] = []
    used = 0
    full = False
    with handle:
        for line_no, raw in iter_bounded_lines(handle, _max_line_bytes()):
            if raw is not None and not raw.strip():
                continue
            if full:
                left.over_run += 1
                continue
            if raw is None or _too_many_values(raw, max_line_values):
                left.over_record += 1
                continue
            try:
                record = json.loads(raw.decode("utf-8", errors="replace").strip())
                if not isinstance(record, dict):
                    left.unusable += 1
                    continue
                text = extractor(record)
            except (ValueError, RecursionError):
                left.unusable += 1
                continue
            if not text:
                continue  # record with no extractable text — no doc, not skipped
            if len(docs) >= doc_share:
                left.over_docs += 1
                continue
            kept = _truncate_utf8(text, max_doc_bytes)
            size = len(kept.encode("utf-8"))
            if used + size > byte_share:
                full = True
                left.over_run += 1
                continue
            used += size
            if kept != text:
                left.cut += 1
            docs.append(Doc(
                run_id=run_id, stream=stream, ref=path.name,
                line_no=line_no, text=kept,
            ))
    return docs, used


def extract_docs(
    capsule_dir: Path,
    run_id: str,
) -> tuple[list[Doc], int]:
    """Extract the indexable docs of one capsule.

    Returns ``(docs, skipped)`` where ``skipped`` counts fully-dropped
    what is not wholly searchable (malformed lines, over-limit records,
    oversized source files, and records cut at the document limit, which are
    indexed up to the cut). Tolerant by design: a malformed line never raises
    out of this function.

    ``capsule.yaml`` is read first, outside the run limit, so the run stays
    findable by its command and tags. The record files are then served
    smallest first, each taking at most an equal part of the text bytes and
    documents still free, so no one file leaves the others out and what a
    small file does not use goes to the larger ones.
    """
    left = _Left()
    found: dict[str, list[Doc]] = {}
    record_files: list[tuple[int, str, str]] = []  # (size, filename, stream)

    for filename, stream in _CORPUS:
        path = capsule_dir / filename
        if not path.exists() or not path.is_file():
            continue  # absent stream — not an error
        size = path.stat().st_size
        if size > MAX_SOURCE_FILE_BYTES:
            logger.warning(
                "content index: %s/%s exceeds %d bytes — file skipped",
                run_id, filename, MAX_SOURCE_FILE_BYTES,
            )
            left.unusable += 1
        elif filename == "capsule.yaml":
            found[filename] = _manifest_docs(path, run_id, stream, left)
        else:
            record_files.append((size, filename, stream))

    room = _max_run_bytes()
    docs_room = _max_docs_per_capsule() - len(found.get("capsule.yaml", []))
    record_files.sort(key=lambda item: item[0])
    for position, (_size, filename, stream) in enumerate(record_files):
        files_left = len(record_files) - position
        found[filename], used = _record_docs(
            capsule_dir / filename, run_id, stream, left,
            byte_share=room // files_left, doc_share=docs_room // files_left,
        )
        room -= used
        docs_room -= len(found[filename])

    if left.over_limits:
        logger.warning(
            "content index: run %s partially indexed, left out of search:"
            " %d record(s) over the record limits (NOVA_CONTENT_INDEX_MAX_LINE_KB,"
            " NOVA_CONTENT_INDEX_MAX_LINE_VALUES),"
            " %d over the run limit (NOVA_CONTENT_INDEX_MAX_RUN_KB),"
            " %d over the document count (NOVA_CONTENT_INDEX_MAX_DOCS),"
            " %d capsule.yaml over its limit (NOVA_INDEX_MAX_MANIFEST_KB),"
            " %d searchable only up to the document limit"
            " (NOVA_CONTENT_INDEX_MAX_DOC_KB);"
            " after raising a limit run `nova search --reindex --all`",
            run_id, left.over_record, left.over_run, left.over_docs, left.over_manifest,
            left.cut,
        )
    docs = [d for filename, _ in _CORPUS for d in found.get(filename, [])]
    return docs, left.over_limits + left.unusable


# ── writes (indexer owns all writes; no triggers) ─────────────────────────


#: Every table the content index reads or writes; a reader needs all of them.
_REQUIRED_TABLES: frozenset[str] = frozenset(
    {"capsule_docs", "capsule_fts", "capsule_index_state"}
)


def _present_tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, ?, ?)",
        tuple(sorted(_REQUIRED_TABLES)),
    ).fetchall()
    return {r[0] for r in rows}


def _tables_present(conn: sqlite3.Connection) -> bool:
    """True only when the whole content-index schema exists (not just ``capsule_docs``)."""
    return _present_tables(conn) == _REQUIRED_TABLES


def _delete_run_rows(conn: sqlite3.Connection, run_id: str) -> None:
    """FTS5 external-content delete protocol + content/state row removal."""
    # Take the write lock before reading: sqlite3 only opens a transaction at the
    # first write, so two processes could both read the same rows and both send
    # the FTS5 'delete' for them, which corrupts the index.
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    rows = conn.execute(
        "SELECT doc_id, text FROM capsule_docs WHERE run_id = ?", (run_id,)
    ).fetchall()
    for doc_id, text in rows:
        conn.execute(
            "INSERT INTO capsule_fts(capsule_fts, rowid, text)"
            " VALUES('delete', ?, ?)",
            (doc_id, text),
        )
    conn.execute("DELETE FROM capsule_docs WHERE run_id = ?", (run_id,))
    conn.execute("DELETE FROM capsule_index_state WHERE run_id = ?", (run_id,))


def index_docs(conn: sqlite3.Connection, run_id: str, docs: list[Doc], *,
               skipped: int = 0, capsule_dir: Path | None = None) -> IndexResult:
    """Replace ``run_id``'s rows with ``docs`` in one transaction.

    Enforces the corpus-subset invariant: any doc whose ``stream`` is not a
    secret-scanner ``target_kind`` raises :class:`StreamNotAllowedError`
    before any write happens. The ``capsule_index_state`` row is written
    last, so an interrupted index leaves an absent state row ⇒ "reindex me".

    With *capsule_dir*, nothing is written if that directory has gone by the
    time the write lock is held: its rows are only removed.
    """
    for doc in docs:
        if doc.stream not in _ALLOWED_STREAMS:
            raise StreamNotAllowedError(
                f"stream {doc.stream!r} is not a secret-scan target "
                f"(allowed: {sorted(_ALLOWED_STREAMS)}) — refusing to index "
                "unscanned content (ADR-0204 invariant 1)"
            )
    ensure_content_index(conn)
    with conn:
        _delete_run_rows(conn, run_id)
        # A delete moves the capsule away before it removes the rows, so docs
        # extracted before it must not be written back. Checked under the write lock.
        if capsule_dir is not None and not capsule_dir.is_dir():
            return IndexResult(run_id=run_id, doc_count=0, skipped=0)
        for doc in docs:
            cur = conn.execute(
                "INSERT INTO capsule_docs(run_id, stream, ref, line_no, text)"
                " VALUES (?,?,?,?,?)",
                (doc.run_id, doc.stream, doc.ref, doc.line_no, doc.text),
            )
            conn.execute(
                "INSERT INTO capsule_fts(rowid, text) VALUES (?, ?)",
                (cur.lastrowid, doc.text),
            )
        conn.execute(
            "INSERT OR REPLACE INTO capsule_index_state"
            " (run_id, indexed_at, doc_count, skipped, corpus_rev)"
            " VALUES (?,?,?,?,?)",
            (
                run_id,
                datetime.now(timezone.utc).isoformat(),
                len(docs),
                skipped,
                CORPUS_REV,
            ),
        )
    return IndexResult(run_id=run_id, doc_count=len(docs), skipped=skipped)


def index_capsule(
    conn: sqlite3.Connection, capsule_dir: Path, run_id: str
) -> IndexResult:
    """Extract + (re)index one capsule. Idempotent delete-then-insert."""
    docs, skipped = extract_docs(capsule_dir, run_id)
    # A held capsule that changed while it was read: nothing of it is indexed.
    check_capsule_root_pins(operation="content indexing")
    return index_docs(conn, run_id, docs, skipped=skipped, capsule_dir=capsule_dir)


def delete_run(conn: sqlite3.Connection, run_id: str) -> None:
    """Remove a run's content-index rows (erasure/GC contract). Idempotent.

    A partial schema (an older install, or one another connection is still
    creating) is completed first rather than failing the delete.

    Inside a transaction the caller has open, nothing is committed: the rows go
    with the caller's commit, and a failure here undoes only this delete.
    Otherwise the delete is committed.
    """
    present = _present_tables(conn)
    if not present:
        return
    if not conn.in_transaction:
        if present != _REQUIRED_TABLES:
            ensure_content_index(conn)
        with conn:
            _delete_run_rows(conn, run_id)
        return
    # A savepoint, because a caller may go on after a failure: committing half of
    # the FTS5 delete protocol would corrupt the index.
    conn.execute("SAVEPOINT delete_content_run")
    try:
        if present != _REQUIRED_TABLES:
            if not fts5_available():
                raise ContentIndexUnavailableError(FTS5_UNAVAILABLE_MSG)
            # Not ensure_content_index: ``executescript`` commits what is pending.
            for statement in _DDL.split(";"):
                conn.execute(statement)
        _delete_run_rows(conn, run_id)
    except BaseException:
        if conn.in_transaction:  # SQLite ends it itself on some errors (disk full)
            conn.execute("ROLLBACK TO delete_content_run")
            conn.execute("RELEASE delete_content_run")
        raise
    conn.execute("RELEASE delete_content_run")


def maybe_index_capsule(
    conn: sqlite3.Connection, capsule_dir: Path, run_id: str
) -> None:
    """Fail-open ingest hook — never raises into the ingest pipeline.

    No-op when ``NOVA_CONTENT_INDEX=off`` or FTS5 is unavailable. Runs that
    already carry a current ``capsule_index_state`` row are skipped (capsules
    are immutable post-capture; ``--reindex --all`` forces re-extraction), so
    repeated full scans — e.g. serve-startup ``ingest_all`` — stay O(new
    capsules). A failure is logged and leaves the run without a state row, so
    the next ``--reindex`` repairs it; ``runs_cache`` population is never
    blocked.
    """
    if not content_index_enabled():
        return
    if not fts5_available():
        logger.debug("content index: FTS5 unavailable — skipping %s", run_id)
        return
    try:
        if _tables_present(conn):
            row = conn.execute(
                "SELECT corpus_rev FROM capsule_index_state WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            if row is not None and row[0] == CORPUS_REV:
                return
    except sqlite3.Error:  # pragma: no cover — treat as "not indexed yet"
        pass
    try:
        index_capsule(conn, capsule_dir, run_id)
    except Exception as exc:  # noqa: BLE001 — fail-open by contract (D3)
        logger.warning("content index: indexing %s failed: %s", run_id, exc)


def reindex(
    conn: sqlite3.Connection,
    capsule_dir: Path,
    *,
    force: bool = False,
) -> ReindexStats:
    """Backfill/repair sweep over the capsule directory (idempotent).

    Indexes capsules without a current ``capsule_index_state`` row (all
    capsules when ``force``), and garbage-collects rows whose capsule
    directory no longer exists.
    """
    import yaml  # noqa: PLC0415

    from novafabric.registry.runs_cache import manifest_run_id  # noqa: PLC0415
    from novafabric.serve.capsule_loader import (  # noqa: PLC0415
        discover_capsule_dirs,
        load_manifest_for_index,
    )

    ensure_content_index(conn)
    stats = ReindexStats()
    state_rows = conn.execute("SELECT run_id FROM capsule_index_state").fetchall()
    already = {r[0] for r in state_rows}

    present: set[str] = set()
    for d in discover_capsule_dirs(capsule_dir):
        try:
            with capsule_roots_held(d):
                try:
                    m = load_manifest_for_index(d)
                except (FileNotFoundError, yaml.YAMLError):
                    continue
                check_capsule_root_pins(operation="content indexing")
                run_id = manifest_run_id(m, d.name) or d.name
                present.add(run_id)
                if not force and run_id in already:
                    continue
                result = index_capsule(conn, d, run_id)
        except StreamNotAllowedError:
            raise
        except (ContentSearchError, CapsuleRootChangedError) as exc:
            stats.errors.append(f"{d.name}: {exc}")
            continue
        stats.indexed += 1
        stats.skipped_docs += result.skipped

    known = conn.execute(
        "SELECT run_id FROM capsule_index_state"
        " UNION SELECT DISTINCT run_id FROM capsule_docs"
    ).fetchall()
    for (run_id,) in known:
        if run_id not in present:
            delete_run(conn, run_id)
            stats.removed += 1
    return stats


# ── query (spec §"Query syntax and MATCH escaping") ───────────────────────


def build_match_expression(query: str) -> str:
    """Convert raw user input into a safe FTS5 MATCH expression.

    Every token becomes a quoted FTS5 string literal (internal ``"``
    doubled), AND-joined; a trailing ``*`` on a token (len > 1) becomes a
    prefix term with the ``*`` outside the quotes. Bare FTS5 operators
    arrive quoted and therefore match literally. Raises
    :class:`EmptyQueryError` for empty/whitespace-only input.
    """
    tokens = query.split()
    if not tokens:
        raise EmptyQueryError("empty query")
    parts: list[str] = []
    for tok in tokens:
        if tok.endswith("*") and len(tok) > 1:
            base = tok[:-1]
            parts.append('"' + base.replace('"', '""') + '"*')
        else:
            parts.append('"' + tok.replace('"', '""') + '"')
    return " ".join(parts)


@dataclass
class ContentMatch:
    """One doc-level hit inside a run."""

    stream: str
    ref: str
    line_no: int | None
    snippet: str


@dataclass
class RunContentHits:
    """All (capped) content matches for one run, best-rank order."""

    run_id: str
    created_at: str | None
    status: str | None
    matches: list[ContentMatch]
    matches_truncated: bool = False


def _run_filters(
    since: str | None, until: str | None, status: str | None
) -> tuple[list[str], list[Any]]:
    """SQL conditions on ``runs_cache`` (alias ``r``) and their parameters."""
    where: list[str] = []
    params: list[Any] = []
    if since:
        where.append("r.created_at >= ?")
        params.append(lower_bound(since))
    if until:
        where.append("r.created_at > '' AND r.created_at <= ?")
        params.append(upper_bound(until))
    if status and status != "all":
        where.append("r.status = ?")
        params.append(status)
    return where, params


@dataclass
class PartialRuns:
    """Runs a search covers whose text is only partly in the index."""

    total: int
    run_ids: list[str]  # the first few, by run_id

    def as_dict(self) -> dict[str, Any]:
        return {"total": self.total, "run_ids": self.run_ids}


def has_content_index(conn: sqlite3.Connection) -> bool:
    """Whether the index tables are there, for a caller that must not create them."""
    return _tables_present(conn)


def search_record(
    hits: list[RunContentHits], truncated: bool, partial: PartialRuns
) -> dict[str, Any]:
    """What ``nova search --json`` prints for one search."""
    return {
        "items": [
            {
                "run_id": h.run_id,
                "created_at": h.created_at,
                "status": h.status,
                "matches": [
                    {
                        "stream": m.stream,
                        "ref": m.ref,
                        "line_no": m.line_no,
                        "snippet": m.snippet,
                    }
                    for m in h.matches
                ],
                "matches_truncated": h.matches_truncated,
            }
            for h in hits
        ],
        "truncated": truncated,
        "snippet_markers": list(SNIPPET_MARKERS),
        "incomplete": partial.total > 0,
        "partly_indexed": partial.as_dict(),
    }


def has_indexed_runs(conn: sqlite3.Connection) -> bool:
    """False when no capsule was ever indexed, so an empty search says nothing."""
    ensure_content_index(conn)
    return conn.execute("SELECT 1 FROM capsule_index_state LIMIT 1").fetchone() is not None


def partly_indexed_runs(
    conn: sqlite3.Connection,
    *,
    since: str | None = None,
    until: str | None = None,
    status: str | None = None,
    create: bool = True,
) -> PartialRuns:
    """The partly indexed runs within the filters of a content search.

    A search over them can miss text, so its caller says the results are
    incomplete rather than let an empty answer read as "not there". Without *create*
    the tables must be there already (:func:`has_content_index`, ``runs_cache``).
    """
    if create:
        from novafabric.registry.runs_cache import ensure_runs_cache  # noqa: PLC0415

        ensure_content_index(conn)
        ensure_runs_cache(conn)
    from novafabric.serve.capsule_loader import UNREADABLE_STATUS  # noqa: PLC0415

    where, params = _run_filters(since, until, status)
    covered = ""
    if where:
        # The status and date of an unreadable run were never read, so no
        # filter may leave it out of the notice.
        covered = f" AND (({' AND '.join(where)}) OR r.status = ?)"
        params.append(UNREADABLE_STATUS)
    source = (
        " FROM capsule_index_state s LEFT JOIN runs_cache r ON r.run_id = s.run_id"
        f" WHERE s.skipped > 0{covered}"
    )
    total = conn.execute(f"SELECT COUNT(*){source}", params).fetchone()[0]
    rows = conn.execute(
        f"SELECT s.run_id{source} ORDER BY s.run_id LIMIT {_MAX_LISTED_PARTIAL_RUNS}",
        params,
    ).fetchall()
    return PartialRuns(total, [r[0] for r in rows])


def search_content(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = 20,
    since: str | None = None,
    until: str | None = None,
    status: str | None = None,
    stream: str | None = None,
    max_matches_per_run: int = MAX_MATCHES_PER_RUN,
    create: bool = True,
) -> list[RunContentHits]:
    """FTS5 content search, grouped by run in bm25 rank order.

    ``since``/``until``/``status`` filter on the joined ``runs_cache``
    columns; ``stream`` restricts the corpus stream. Raises
    :class:`ContentIndexUnavailableError` without FTS5 and
    :class:`EmptyQueryError` for blank queries. Without *create* the tables must be
    there already (:func:`has_content_index`, ``runs_cache``).
    """
    if create:
        from novafabric.registry.runs_cache import ensure_runs_cache  # noqa: PLC0415

        ensure_content_index(conn)
        ensure_runs_cache(conn)
    match = build_match_expression(query)

    run_where, run_params = _run_filters(since, until, status)
    where = ["capsule_fts MATCH ?", *run_where]
    params: list[Any] = [match, *run_params]
    if stream:
        if stream not in _ALLOWED_STREAMS:
            raise StreamNotAllowedError(
                f"unknown stream {stream!r} (allowed: {sorted(_ALLOWED_STREAMS)})"
            )
        where.append("d.stream = ?")
        params.append(stream)

    select = (
        "SELECT d.run_id, d.stream, d.ref, d.line_no,"
        f" snippet(capsule_fts, 0, '{SNIPPET_MARKERS[0]}', '{SNIPPET_MARKERS[1]}',"
        f" '{SNIPPET_ELLIPSIS}', {SNIPPET_TOKENS}) AS snip,"
        " r.created_at, r.status"
        " FROM capsule_fts"
        " JOIN capsule_docs d ON d.doc_id = capsule_fts.rowid"
        " LEFT JOIN runs_cache r ON r.run_id = d.run_id"
    )

    hits: dict[str, RunContentHits] = {}
    while len(hits) < limit:
        # Each pass reads at most _SCAN_ROW_CAP rows. A pass that fills the cap
        # may have stopped before other matching runs, so search again without
        # the runs already found. Every pass adds a run, or is the last one.
        clauses = list(where)
        if hits:
            clauses.append(f"d.run_id NOT IN ({', '.join('?' for _ in hits)})")
        sql = (
            f"{select} WHERE {' AND '.join(clauses)}"
            f" ORDER BY bm25(capsule_fts) LIMIT {_SCAN_ROW_CAP}"
        )
        try:
            rows = conn.execute(sql, [*params, *hits]).fetchall()
        except sqlite3.OperationalError as exc:  # defense in depth — quoted input
            raise ContentSearchError(f"content query failed: {exc}") from exc

        for run_id, doc_stream, ref, line_no, snip, created_at, run_status in rows:
            entry = hits.get(run_id)
            if entry is None:
                if len(hits) >= limit:
                    continue  # run cap reached; keep scanning to fill/truncate
                entry = RunContentHits(
                    run_id=run_id, created_at=created_at, status=run_status,
                    matches=[],
                )
                hits[run_id] = entry
            if len(entry.matches) >= max_matches_per_run:
                entry.matches_truncated = True
                continue
            entry.matches.append(
                ContentMatch(stream=doc_stream, ref=ref, line_no=line_no, snippet=snip)
            )
        if len(rows) < _SCAN_ROW_CAP:
            break
    return list(hits.values())
