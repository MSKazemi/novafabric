# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Capture stage: encrypt a data subject's PII under its DEK (ADR-0314, experimental).

``nova capture --pii-subject <id>`` adds this stage to the capture's masking step. It
has the same two entry points as the ADR-0135 :class:`~novafabric.masking.MaskingPipeline`
(``run`` over capsule files, ``mask_mapping`` over the manifest) and walks the same
targets in the same order, so the capture orchestrator calls it exactly where it calls
the masking pipeline and needs no change of its own.

For every string value it detects PII spans (the cap-001 :class:`PIIDetector`, plus
every literal occurrence of the subject id itself) and replaces each span with a
:mod:`novafabric.pii.envelope` token encrypted under the subject's DEK from
:meth:`DEKStore.get_or_create_dek`. Each protected span is recorded in the capsule's
``redaction_manifest.json`` (field path, rule, subject HMAC, ``protection``), which is
what ``nova pii status`` and ``nova pii erase`` read.

Failure posture (never block the workload; never fall back to plaintext):

* the DEK cannot be created or used → every span is **masked** instead
  (``[REDACTED:<subject-hmac>:<rule>]``, data-losing), a structured warning is logged
  once, and a ``masker_errors[]`` entry (``action_taken: redact``) is added per field;
* an unexpected error while rewriting a file → the file is re-processed in mask-only
  mode; if that fails too its content is **dropped** (``action_taken: drop``);
* a text file over ``MAX_ARTIFACT_SCAN_BYTES`` is protected a line at a time; when
  that cannot be done (UTF-16 text, or one line over the bound) its content is
  **withheld** (``reason: oversize``, ``action_taken: drop``).

Never raises into capture. Never logs plaintext, the raw subject id or key material.

The capsule is untrusted input by the time this stage runs (after the post-workload
sweep, ``capture/tamper.py``), so every read and write goes through
:mod:`novafabric._capsule_fs`: no link is followed and no FIFO opened, and every file is
rewritten by an atomic rename that keeps its mode bits -- a hard link planted at a
target is replaced, never written through, and ``redaction_manifest.json`` can never be
redirected outside the capsule.
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, overload

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    is_capsule_regular_file,
    open_capsule_file,
    replace_capsule_file,
    writable_folder,
)
from novafabric._lines import split_lines
from novafabric.capture import secrets as _secrets
from novafabric.capture.file_effects import FILE_EFFECTS_REF
from novafabric.compliance.pii.detector import PIIDetector, PIISpan, RegexDetector
from novafabric.compliance.pii.manifest import RedactionManifest, RedactionManifestEntry
from novafabric.masking._pipeline import (
    RECEIPTS_FILE,
    UnmaskedFileError,
    _NothingChanged,
    _removed,
    _root_held,
    _walk,
    _walk_mode,
    _walk_receipt,
    _withheld,
    bounded_lines,
    default_targets,
)
from novafabric.pii.dek.store import DataSubjectDEK, DEKStore, open_dek_store
from novafabric.pii.envelope import (
    TOKEN_RE,
    decode_text,
    seal_value,
    subject_hash_prefix,
    subject_ref,
    utf16_encoding,
    utf16_tail,
)

logger = logging.getLogger(__name__)

STAGE_ID = "novafabric.pii.envelope"
STAGE_VERSION = "1"
MANIFEST_FILENAME = "redaction_manifest.json"
SUBJECT_ENTITY = "SUBJECT_ID"
#: A subject id shorter than this is not searched for literally (too many false hits).
_MIN_LITERAL_SUBJECT = 4
#: The ``operation`` named in a ``_capsule_fs`` refusal.
_FILE_OPERATION = "the --pii-subject capture stage"
#: ``reason`` of a file-effects record this stage changed (marked ``complete: false``).
_FILE_EFFECTS_REDACTED_REASON = "the --pii-subject capture stage redacted this record at capture"

#: Markers earlier stages wrote; a span overlapping one is never re-processed.
_EXISTING_MARKER_RE = re.compile(r"\[(?:NFPII|REDACTED|MASKED)[^\]]*\]")
_ENTITY_SAFE_RE = re.compile(r"[^A-Z0-9_]")


class _MaskOnly(Exception):
    """Internal: the DEK path is unavailable; mask instead."""


@dataclass(frozen=True)
class _Span:
    start: int
    end: int
    entity: str


def _entity(name: str) -> str:
    cleaned = _ENTITY_SAFE_RE.sub("_", name.upper())[:32]
    return cleaned or "PII"


class SubjectEnvelopeStage:
    """Encrypts one identified data subject's PII under its per-subject DEK.

    Args:
        subject_id: The data subject this capture's PII belongs to. Stored only in
            ``dek.db`` (outside the capsule); the capsule carries its HMAC.
        pepper: ``NOVA_PII_PEPPER`` bytes for the subject HMAC. Required.
        detector: cap-001 detector; defaults to the regex detector.
        dek_store_factory: opens the DEK store; defaults to
            ``$NOVAFABRIC_HOME/dek.db``.
        legal_basis: recorded on each manifest entry.
    """

    def __init__(
        self,
        subject_id: str,
        *,
        pepper: bytes,
        detector: PIIDetector | None = None,
        dek_store_factory: Callable[[], DEKStore] | None = None,
        tenant_id: str = "default",
        legal_basis: str = "operator_declared_compliance",
    ) -> None:
        if not subject_id:
            raise ValueError("subject_id must be a non-empty string")
        if not pepper:
            raise ValueError(
                "NOVA_PII_PEPPER is required to reference the subject without storing it"
            )
        self._subject_id = subject_id
        self._ref = subject_ref(pepper, subject_id)
        self._detector: PIIDetector = detector or RegexDetector()
        self._factory = dek_store_factory or open_dek_store
        self._tenant_id = tenant_id
        self._legal_basis = legal_basis
        self._dek: DataSubjectDEK | None = None
        self._dek_failed = False
        self._entries: list[RedactionManifestEntry] = []

    # -- DEK ---------------------------------------------------------------

    def _get_dek(self) -> DataSubjectDEK:
        if self._dek is not None:
            return self._dek
        if self._dek_failed:
            raise _MaskOnly()
        store: DEKStore | None = None
        try:
            store = self._factory()
            self._dek = store.get_or_create_dek(self._subject_id, tenant_id=self._tenant_id)
        except Exception as exc:  # noqa: BLE001 — degrade to masking, never plaintext
            self._dek_failed = True
            logger.warning(
                "pii_envelope_dek_unavailable",
                extra={
                    "event": "pii_envelope_dek_unavailable",
                    "subject_sha256_prefix": subject_hash_prefix(self._subject_id),
                    "error_type": type(exc).__name__,
                    "fallback": "mask",
                },
            )
            raise _MaskOnly() from None
        finally:
            if store is not None:
                try:
                    store.close()
                except Exception:  # noqa: BLE001
                    pass
        return self._dek

    # -- spans ---------------------------------------------------------------

    def _spans(self, value: str) -> list[_Span]:
        blocked = [(m.start(), m.end()) for m in _EXISTING_MARKER_RE.finditer(value)]
        found: list[PIISpan] = list(self._detector.detect(value))
        if len(self._subject_id) >= _MIN_LITERAL_SUBJECT:
            start = value.find(self._subject_id)
            while start != -1:
                end = start + len(self._subject_id)
                found.append(PIISpan(start=start, end=end, entity_type=SUBJECT_ENTITY, score=1.0))
                start = value.find(self._subject_id, end)

        def _keep(s: PIISpan) -> bool:
            if s.start < 0 or s.end > len(value) or s.end <= s.start:
                return False
            if any(s.start < b_end and b_start < s.end for b_start, b_end in blocked):
                return False
            # A match glued to ASCII letters/digits is part of a larger token (a
            # digest, an id, a ciphertext group) -- not a PII value. ASCII only:
            # str.isalnum() is true for CJK and accented letters, so an address
            # written straight after them stayed plaintext (compliance-privacy-17).
            if s.start > 0 and _token_char(value[s.start - 1]):
                return False
            return not (s.end < len(value) and _token_char(value[s.end]))

        kept = sorted((s for s in found if _keep(s)), key=lambda s: (s.start, -s.end))
        merged: list[_Span] = []
        for s in kept:
            ent = _entity(s.entity_type)
            if merged and s.start < merged[-1].end:
                last = merged[-1]
                ents = last.entity.split("+")
                if ent not in ents:
                    ents.append(ent)
                merged[-1] = _Span(last.start, max(last.end, s.end), "+".join(ents)[:64])
            else:
                merged.append(_Span(s.start, s.end, ent))
        return merged

    # -- one value -------------------------------------------------------------

    def _protect(
        self, value: str, ref: str, run_id: str, errors: list[dict[str, Any]],
        *, mask_only: bool = False,
    ) -> str:
        spans = self._spans(value)
        if not spans:
            return value
        dek: DataSubjectDEK | None = None
        if not mask_only:
            try:
                dek = self._get_dek()
            except _MaskOnly:
                dek = None
        if dek is None:
            errors.append(self._error(ref, "redact"))
        now = datetime.now(timezone.utc).isoformat()
        out: list[str] = []
        cursor = 0
        envelopes_before = 0
        protection: Literal["envelope", "mask"]
        for span in spans:
            prefix = value[cursor:span.start]
            envelopes_before += len(TOKEN_RE.findall(prefix))
            out.append(prefix)
            plaintext = value[span.start:span.end]
            if dek is not None:
                token = seal_value(
                    plaintext,
                    dek=dek,
                    subject_ref_value=self._ref,
                    run_id=run_id,
                    field_path=ref,
                    span_index=envelopes_before,
                    entity_type=span.entity,
                ).to_token()
                envelopes_before += 1
                protection = "envelope"
            else:
                token = f"[REDACTED:{self._ref}:{span.entity}]"
                protection = "mask"
            out.append(token)
            cursor = span.end
            self._entries.append(
                RedactionManifestEntry(
                    field_path=ref,
                    detection_rule_id=span.entity,
                    legal_basis=self._legal_basis,
                    subject_id_hmac=self._ref,
                    redacted_at_utc=now,
                    protection=protection,
                )
            )
        out.append(value[cursor:])
        return "".join(out)

    def _error(self, ref: str, action: str, *, reason: str = "raised") -> dict[str, Any]:
        return {
            "masker_id": STAGE_ID,
            "masker_version": STAGE_VERSION,
            "target_ref": ref,
            "reason": reason,
            "action_taken": action,
            "detail_hash": None,
        }

    # -- pipeline interface (duck-typed like MaskingPipeline) -------------------

    def run(
        self,
        capsule_dir: Path,
        run_id: str,
        targets: list[tuple[str, str]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Protect every scan target in *capsule_dir*. Returns ``([], errors)``.

        No ``masker_findings[]`` are emitted: a finding carries ``match_hash`` (a
        SHA-256 of the matched value), and a hash of a low-entropy PII value would
        survive the erasure it is meant to support (EDPB 01/2025).
        """
        with _root_held(capsule_dir):
            return self._run_held(capsule_dir, run_id, targets)

    def _run_held(
        self, capsule_dir: Path, run_id: str, targets: list[tuple[str, str]] | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        errors: list[dict[str, Any]] = []
        stuck: list[str] = []
        walk = default_targets(capsule_dir) if targets is None else targets
        for filename, _kind in walk:
            if not is_capsule_regular_file(capsule_dir, filename):
                continue
            with writable_folder(capsule_dir, filename):
                try:
                    self._file(capsule_dir, filename, run_id, errors, mask_only=False)
                except Exception:  # noqa: BLE001 — must not crash capture
                    logger.warning(
                        "pii_envelope_file_failed",
                        extra={"event": "pii_envelope_file_failed", "target_ref": filename},
                    )
                    try:
                        self._file(capsule_dir, filename, run_id, errors, mask_only=True)
                        errors.append(self._error(filename, "redact"))
                    except Exception:  # noqa: BLE001 — last resort: drop, never plaintext
                        try:
                            replace_capsule_file(
                                capsule_dir, filename, b"", operation=_FILE_OPERATION
                            )
                        except Exception:  # noqa: BLE001 — the other files go on
                            if not _removed(capsule_dir, filename):
                                stuck.append(filename)
                                continue
                        errors.append(self._error(filename, "drop"))
        with writable_folder(capsule_dir, MANIFEST_FILENAME):
            self._write_manifest(capsule_dir, run_id)
        if stuck:
            raise UnmaskedFileError(stuck)
        return [], errors

    def mask_mapping(
        self, obj: dict[str, Any], ref: str, kind: str, run_id: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """Protect every string of an in-memory mapping (the manifest). Never raises."""
        errors: list[dict[str, Any]] = []

        def apply(path: str, value: str) -> str:
            locator = ref + (f" {path}" if path else "")
            return self._protect(value, locator, run_id, errors)

        try:
            new_obj, _changed = _walk(obj, "", apply)
        except Exception:  # noqa: BLE001
            logger.warning(
                "pii_envelope_manifest_failed",
                extra={"event": "pii_envelope_manifest_failed", "target_ref": ref},
            )

            def mask(path: str, value: str) -> str:
                locator = ref + (f" {path}" if path else "")
                return self._protect(value, locator, run_id, errors, mask_only=True)

            new_obj, _changed = _walk(obj, "", mask)
            errors.append(self._error(ref, "redact"))
        return new_obj, [], errors

    # -- files ---------------------------------------------------------------

    def _file(
        self, root: Path, filename: str, run_id: str, errors: list[dict[str, Any]],
        *, mask_only: bool,
    ) -> None:
        mode = _walk_mode(filename)
        if mode == "jsonl":
            self._jsonl(root, filename, run_id, errors, mask_only)
        elif mode == "yaml":
            # A ``.json`` file (file-effects.json) is read and written as JSON, in
            # the layout file_effects.render_record writes: a YAML rewrite left it
            # unreadable to every JSON reader. Text that is not valid JSON raises,
            # and run() falls back to mask-only, then to dropping the content.
            as_json = filename.endswith(".json")
            data, file_mode = _read(root, filename)
            raw = data.decode("utf-8")
            obj = json.loads(raw) if as_json else _bounded_yaml.safe_load(raw)
            if isinstance(obj, str):
                # A file that parses to one bare string (the capsule is untrusted by
                # now: a rewritten env.lock, say) used to be skipped unscanned, so
                # its PII stayed in plaintext with no error. Protect it as text.
                self._text(root, filename, run_id, errors, mask_only)
                return
            if not isinstance(obj, (dict, list)):
                return

            def apply(p: str, v: str) -> str:
                locator = filename + (f" {p}" if p else "")
                return self._protect(v, locator, run_id, errors, mask_only=mask_only)

            new_obj, changed = _walk(obj, "", apply)
            if changed:
                if filename == FILE_EFFECTS_REF and isinstance(new_obj, dict):
                    # Replay resolves the recorded paths. A protected path names no
                    # file, so it would be counted as one the run never touched: the
                    # record has to say itself that it cannot be used.
                    new_obj["complete"] = False
                    new_obj["reason"] = _FILE_EFFECTS_REDACTED_REASON
                text = (
                    json.dumps(new_obj, indent=2, sort_keys=True) + "\n"
                    if as_json
                    else yaml.dump(new_obj, allow_unicode=True)
                )
                _rewrite(root, filename, text, file_mode)
        else:
            self._text(root, filename, run_id, errors, mask_only)

    def _walk_event(
        self, obj: Any, path: str, apply: Callable[[str, str], str]
    ) -> tuple[Any, bool]:
        """:func:`_walk` for one event record, plus numbers that spell the subject id.

        ``_walk`` hands only strings to *apply*, so a subject id that is a number
        (``--pii-subject 4815162342``) written as a JSON number
        (``{"customer_id": 4815162342}``) stayed in plaintext with no manifest entry
        and no error: the stage reported nothing to protect without having looked.
        A number whose JSON text *equals* the subject id is now protected like the
        same digits in a string, which turns it into a token string. Other numbers
        are left alone, so counts and timestamps keep their type. Only event
        streams take this path; NovaFabric's own typed metadata (``capsule.yaml``,
        ``file-effects.json``) does not.
        """
        if isinstance(obj, bool):
            return obj, False
        if isinstance(obj, (int, float)):
            text = json.dumps(obj)
            if len(self._subject_id) < _MIN_LITERAL_SUBJECT or text != self._subject_id:
                return obj, False
            new = apply(path, text)
            return (new, True) if new != text else (obj, False)
        if isinstance(obj, dict):
            out: dict[Any, Any] = {}
            changed = False
            for key, val in obj.items():
                child = f"{path}.{key}" if path else str(key)
                new_val, val_changed = self._walk_event(val, child, apply)
                out[key] = new_val
                changed = changed or val_changed
            return (out if changed else obj), changed
        if isinstance(obj, list):
            items: list[Any] = []
            changed = False
            for i, val in enumerate(obj):
                new_val, val_changed = self._walk_event(val, f"{path}[{i}]", apply)
                items.append(new_val)
                changed = changed or val_changed
            return (items if changed else obj), changed
        return _walk(obj, path, apply)

    def _jsonl(
        self, root: Path, filename: str, run_id: str, errors: list[dict[str, Any]],
        mask_only: bool,
    ) -> None:
        data, file_mode = _read(root, filename)
        raw = data.decode("utf-8")
        out: list[str] = []
        changed_any = False
        for lineno, line in enumerate(split_lines(raw, keepends=True), start=1):
            stripped = line.strip()
            if not stripped:
                out.append(line)
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError:
                # Unparseable: protect it as one text value so PII cannot survive.
                body = line.rstrip("\r\n")
                new = self._protect(body, f"{filename}#L{lineno}", run_id, errors,
                                    mask_only=mask_only)
                changed_any = changed_any or new != body
                out.append(new + line[len(body):])
                continue

            def apply(p: str, v: str, _n: int = lineno) -> str:
                locator = f"{filename}#L{_n}" + (f" {p}" if p else "")
                return self._protect(v, locator, run_id, errors, mask_only=mask_only)

            # A receipt's numbers are measurements and its hash covers the line.
            receipt = _walk_receipt(obj, apply) if filename == RECEIPTS_FILE else None
            new_obj, changed = receipt or self._walk_event(obj, "", apply)
            if changed:
                out.append(json.dumps(new_obj) + ("\n" if line.endswith("\n") else ""))
                changed_any = True
            else:
                out.append(line)
        if changed_any:
            _rewrite(root, filename, "".join(out), file_mode)

    def _text(
        self, root: Path, filename: str, run_id: str, errors: list[dict[str, Any]],
        mask_only: bool,
    ) -> None:
        read = _read(root, filename, max_bytes=_secrets.MAX_ARTIFACT_SCAN_BYTES)
        if read is None:
            if not self._large_text(root, filename, run_id, errors, mask_only):
                self._withhold_oversize(root, filename, errors)
            return
        data, file_mode = read
        decoded = decode_text(data)
        if decoded is None:
            return  # binary: documented as not covered
        text, encoding = decoded
        out: list[str] = []
        changed = False
        for lineno, line in enumerate(split_lines(text, keepends=True), start=1):
            body = line.rstrip("\r\n")
            new = self._protect(body, f"{filename}#L{lineno}", run_id, errors,
                                mask_only=mask_only)
            changed = changed or new != body
            out.append(new + line[len(body):])
        if changed:
            _rewrite(
                root, filename, "".join(out), file_mode, encoding=encoding,
                tail=utf16_tail(data, text, encoding),
            )

    def _large_text(
        self, root: Path, filename: str, run_id: str, errors: list[dict[str, Any]],
        mask_only: bool,
    ) -> bool:
        """Protect a text file over the bound a line at a time, so all its output is kept.

        False, with the file as it was, when that cannot be done: it is binary or
        UTF-16 text, or a line of it is itself over the bound.
        """
        limit = _secrets.MAX_ARTIFACT_SCAN_BYTES
        with open_capsule_file(root, filename, operation=_FILE_OPERATION) as handle:
            head = handle.read(_secrets._STREAM_WINDOW_BYTES)
            if b"\x00" in head or utf16_encoding(head) is not None:
                return False
            file_mode = os.fstat(handle.fileno()).st_mode & 0o7777
            text = io.TextIOWrapper(handle, encoding="latin-1", newline="")
            text.seek(0)
            if any(raw is None for raw, _ending, _size in bounded_lines(text, limit)):
                return False
            text.seek(0)

            def protected() -> Iterator[bytes]:
                changed = False
                for lineno, (raw, ending, _size) in enumerate(bounded_lines(text, limit), 1):
                    assert raw is not None  # checked above; the file is ours to read
                    # Per line, as decode_text reads a whole file: UTF-8, else Latin-1,
                    # so bytes outside a protected span are kept.
                    try:
                        body, encoding = raw.decode("utf-8"), "utf-8"
                    except UnicodeDecodeError:
                        body, encoding = raw.decode("latin-1"), "latin-1"
                    new = self._protect(body, f"{filename}#L{lineno}", run_id, errors,
                                        mask_only=mask_only)
                    changed = changed or new != body
                    yield new.encode(encoding) + ending
                if not changed:
                    raise _NothingChanged

            try:
                replace_capsule_file(
                    root, filename, protected(), operation=_FILE_OPERATION,
                    file_mode=file_mode,
                )
            except _NothingChanged:
                pass  # the file stays as it was
        return True

    def _withhold_oversize(
        self, root: Path, filename: str, errors: list[dict[str, Any]]
    ) -> None:
        """Fail closed: a text file too large to protect is replaced by a marker.

        A binary one (a NUL byte in its first window, and not UTF-16 text) is left
        alone, as below the bound: binary artifacts are documented as not covered.
        """
        with open_capsule_file(root, filename, operation=_FILE_OPERATION) as handle:
            head = handle.read(_secrets._STREAM_WINDOW_BYTES)
            if b"\x00" in head and utf16_encoding(head) is None:
                return
            file_mode = os.fstat(handle.fileno()).st_mode & 0o7777
        # A file name may spell the subject id; it must not reach the content or a log.
        shown = filename.replace(self._subject_id, "<subject>")
        _rewrite(
            root, filename, _withheld(shown, "too large for --pii-subject"), file_mode
        )
        errors.append(self._error(filename, "drop", reason="oversize"))
        logger.warning(
            "--pii-subject withheld the content of %s: it is over %d bytes, too large "
            "to protect (recorded in redaction-proof.json masker_errors)",
            shown,
            _secrets.MAX_ARTIFACT_SCAN_BYTES,
            extra={"event": "pii_envelope_file_oversize"},
        )

    def _write_manifest(self, capsule_dir: Path, run_id: str) -> None:
        if not self._entries:
            return
        manifest = RedactionManifest(capsule_id=run_id, entries=list(self._entries))
        replace_capsule_file(
            capsule_dir,
            MANIFEST_FILENAME,
            manifest.model_dump_json(indent=2).encode("utf-8"),
            operation=_FILE_OPERATION,
        )


@overload
def _read(root: Path, rel: str) -> tuple[bytes, int]: ...
@overload
def _read(root: Path, rel: str, *, max_bytes: int) -> tuple[bytes, int] | None: ...
def _read(root: Path, rel: str, *, max_bytes: int | None = None) -> tuple[bytes, int] | None:
    """``(bytes, mode bits)`` of capsule file *rel*, following no link, never a FIFO.

    ``None`` when *max_bytes* is given and the file is larger.
    """
    with open_capsule_file(root, rel, operation=_FILE_OPERATION) as handle:
        st = os.fstat(handle.fileno())
        if max_bytes is not None and st.st_size > max_bytes:
            return None
        return handle.read(), st.st_mode & 0o7777


def _rewrite(
    root: Path, rel: str, text: str, file_mode: int, *, encoding: str = "utf-8",
    tail: bytes = b"",
) -> None:
    """Replace capsule file *rel* by a rename (never written through), keeping its mode."""
    replace_capsule_file(
        root, rel, text.encode(encoding) + tail, operation=_FILE_OPERATION, file_mode=file_mode
    )


def _token_char(ch: str) -> bool:
    """An ASCII letter or digit: what glues a match into a larger token."""
    return ch.isascii() and ch.isalnum()


class ChainedCaptureStages:
    """Run several masking-pipeline-shaped stages in order, as one pipeline.

    Lets ``nova capture`` add :class:`SubjectEnvelopeStage` after the operator's
    ADR-0135 maskers without changing the orchestrator's single
    ``masking_pipeline`` slot.
    """

    def __init__(self, stages: list[Any]) -> None:
        self._stages = [s for s in stages if s is not None]

    def run(
        self,
        capsule_dir: Path,
        run_id: str,
        targets: list[tuple[str, str]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        findings: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        stuck: list[str] = []
        for stage in self._stages:
            try:
                f, e = stage.run(capsule_dir, run_id, targets=targets)
            except UnmaskedFileError as exc:  # the later stages still have their files
                stuck += [ref for ref in exc.refs if ref not in stuck]
                continue
            findings.extend(f)
            errors.extend(e)
        if stuck:
            raise UnmaskedFileError(stuck)
        return findings, errors

    def mask_mapping(
        self, obj: dict[str, Any], ref: str, kind: str, run_id: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        findings: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for stage in self._stages:
            obj, f, e = stage.mask_mapping(obj, ref, kind, run_id)
            findings.extend(f)
            errors.extend(e)
        return obj, findings, errors
