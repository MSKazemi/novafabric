"""The masking pipeline: bounded, fail-closed masker execution (ADR-0135).

Runs at capture, over the same targets the ADR-0009 secret scanner walks --
the structured streams (``SCAN_TARGETS``), the artifact files
(``env.lock``, ``assets.jsonl``, ``lineage.jsonl``) and every other text file the
capsule keeps: under ``inputs/`` and ``outputs/``, a job scheduler's logs and job
script, and what the workload wrote there (one value per line) -- plus the
manifest, via :meth:`MaskingPipeline.mask_mapping`, before ``capsule.yaml`` is
written. Binary artifacts are not offered to maskers (a masker takes a string,
never a raw blob -- ADR-0135 D1); the built-in scanner still covers them. It runs
**after** the built-in scanners and **before** the capsule is finalized; the
orchestrator's final ADR-0009 residual pass runs after it, so the built-in rules
always have the last word over masker output.
Built-in redaction is never disabled — maskers observe already-redacted
markers. Every mask a masker applies is attributed in the redaction proof
(``masker_findings[]``); every failure/abort is recorded
(``masker_errors[]``) and the affected field is fail-closed (redacted or
dropped, per ``on_error``) — a masker error never un-redacts, never writes
a raw value, and never crashes or blocks the captured workload.
"""
from __future__ import annotations

import functools
import hashlib
import hmac
import io
import json
import logging
import os
import queue
import re
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Any, BinaryIO, TextIO

import yaml

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    capsule_root_is_pinned,
    capsule_roots_held,
    open_capsule_file,
    read_capsule_text,
    remove_capsule_file,
    replace_capsule_file,
    writable_folder,
)
from novafabric._lines import split_lines
from novafabric.capture import secrets as _secrets
from novafabric.capture._ulid import new_ulid
from novafabric.capture.file_effects import FILE_EFFECTS_REF
from novafabric.capture.secrets import (
    ARTIFACT_SCAN_TARGETS,
    SCAN_TARGETS,
    iter_artifact_targets,
    iter_other_targets,
)
from novafabric.capture.streams import CAPSULE_STREAMS
from novafabric.masking._models import UNCHANGED, MaskContext, MaskField
from novafabric.masking._registry import LoadedMasker, import_guard, refused_imports

logger = logging.getLogger(__name__)

_PIPELINE_ID = "novafabric.masking.pipeline"
_PIPELINE_VERSION = "0.1.0"
_PIPELINE_MARKER = f"[MASKED:{_PIPELINE_ID}]"


def _utf8(value: str) -> bytes:
    """UTF-8 bytes of *value*, lone surrogates included.

    An argv or environment byte that is not UTF-8 reaches Python as a lone
    surrogate (``surrogateescape``), which a strict encode rejects.
    """
    return value.encode("utf-8", "surrogatepass")


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


class UnmaskedFileError(OSError):
    """Files that could be neither masked, withheld nor removed.

    Raised once every other file has been done, so the capsule stays unfinished
    rather than being sealed with them. An ``OSError``: it is one. ``done`` holds
    the ``masker_errors`` entries of the files that were withheld, when
    :func:`withhold_streams` raised it.
    """

    def __init__(self, refs: list[str], done: list[dict[str, Any]] | None = None) -> None:
        super().__init__(f"could not mask, withhold or remove: {', '.join(refs)}")
        self.refs = list(refs)
        self.done = list(done or [])


class _NothingChanged(Exception):
    """Internal: raised by a streamed rewrite that changed no byte, which drops it."""


@contextmanager
def _root_held(capsule_dir: Path) -> Iterator[None]:
    """Hold *capsule_dir* to the directory it is now, so a link put in its place is refused.

    ``nova capture`` has pinned it already, and that pin stays. Recovery and an
    in-process capture have not.

    Raises:
        CapsuleRootChangedError: *capsule_dir* is not a real directory.
    """
    if capsule_root_is_pinned(capsule_dir) or not os.path.lexists(capsule_dir):
        yield
        return
    with capsule_roots_held(capsule_dir):
        yield


class _MaskerTimeout(Exception):
    """Internal: a masker call exceeded its ``timeout_ms`` budget."""


#: One queued masker call: its future, the callable and its arguments.
_Job = tuple[Future[Any], Callable[..., Any], tuple[Any, ...]]


class _DaemonWorker:
    """One daemon thread running masker calls in order; never joined at interpreter exit."""

    def __init__(self) -> None:
        self._queue: queue.SimpleQueue[_Job | None] = queue.SimpleQueue()
        threading.Thread(target=self._loop, name="nova-masker", daemon=True).start()

    def _loop(self) -> None:
        while (item := self._queue.get()) is not None:
            future, fn, args = item
            if not future.set_running_or_notify_cancel():
                continue
            try:
                future.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 — handed to the caller
                future.set_exception(exc)

    def submit(self, fn: Callable[..., Any], *args: Any) -> Future[Any]:
        future: Future[Any] = Future()
        self._queue.put((future, fn, args))
        return future

    def close(self) -> None:
        self._queue.put(None)


class _MaskerRaised(Exception):
    """A masker's own code raised; ``detail`` describes what, for its hash."""

    def __init__(self, detail: str) -> None:
        super().__init__()
        self.detail = detail


class _ImportRefused(_MaskerRaised):
    """A masker asked for a module from the capsule being replayed."""


def _invoke(
    masker: Any, field: MaskField, value: str, context: MaskContext, untrusted_root: Path | None
) -> Any:
    """One masker call, on the worker thread.

    Whatever its code raises -- ``SystemExit`` and ``KeyboardInterrupt`` included --
    becomes a plain failure here. A signal reaches only the main thread, so an
    interrupt seen there is a real one. A result is reduced to ``UNCHANGED``, a plain
    ``str`` or ``None``: none of the masker's own methods runs on the main thread.

    Nothing is imported from *untrusted_root*; a masker that tries has failed,
    whatever it then returns.
    """
    with import_guard(untrusted_root) as refused:
        try:
            result = masker.mask(field, value, context)
            if result is not UNCHANGED:
                result = str.__str__(result) if isinstance(result, str) else None
        except BaseException as exc:  # noqa: BLE001 — fail closed, never end the process
            if not refused:
                try:
                    detail = repr(exc)
                except BaseException:  # noqa: BLE001
                    detail = "unprintable"
                raise _MaskerRaised(detail) from None
    if refused:
        raise _ImportRefused(f"import refused: {refused}")
    return result


class MaskingPipeline:
    """Ordered chain of operator-registered maskers (ADR-0135 D3–D5)."""

    def __init__(
        self,
        maskers: list[LoadedMasker],
        tenant: str = "local",
        untrusted_root: Path | None = None,
    ) -> None:
        self._maskers = list(maskers)
        self._tenant = tenant
        #: The capsule being replayed: no masker call imports anything from it.
        self._untrusted_root = untrusted_root
        # Keys match_hash; never written anywhere, so a finding cannot be
        # dictionary-reversed or linked to another capture (compliance-privacy-19).
        self._match_key = os.urandom(32)
        self._worker: _DaemonWorker | None = None
        #: Maskers that overran their budget once: skipped (fail-closed) from then on.
        self._timed_out: set[str] = set()

    def fresh(self) -> MaskingPipeline:
        """The same maskers for another capsule, with its own ``match_hash`` key."""
        return MaskingPipeline(self._maskers, self._tenant, self._untrusted_root)

    # -- public entry point -------------------------------------------------

    def run(
        self,
        capsule_dir: Path,
        run_id: str,
        targets: list[tuple[str, str]] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Mask every scan target in ``capsule_dir``; return (findings, errors).

        ``targets`` (capsule-relative ``(ref, kind)`` pairs) restricts the walk,
        e.g. to a file written after the main pass; by default every target the
        built-in scanner walks is masked (:func:`default_targets`).

        An unexpected pipeline failure is logged, recorded in the errors list,
        and capture continues (fail-safe for the workload).

        Raises:
            UnmaskedFileError: a file could be neither masked, withheld nor
                removed; every other file is done.
            CapsuleRootChangedError: *capsule_dir* is not a real directory.
        """
        if not self._maskers:
            return [], []
        with _root_held(capsule_dir):
            return self._run_held(capsule_dir, run_id, targets)

    def _run_held(
        self, capsule_dir: Path, run_id: str, targets: list[tuple[str, str]] | None
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        findings: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        stuck: list[str] = []
        try:
            walk = default_targets(capsule_dir) if targets is None else targets
            for filename, kind in walk:
                path = capsule_dir / filename
                if not path.is_file() or path.is_symlink():
                    continue
                with writable_folder(capsule_dir, filename):
                    # A finding says a value was replaced: those of a pass that
                    # did not get to write the file are taken back.
                    found = len(findings)
                    try:
                        mode = _walk_mode(filename)
                        # Read and rewrite through the no-follow helpers: the capsule
                        # is untrusted once the workload has run.
                        if mode == "jsonl":
                            self._mask_jsonl(
                                capsule_dir, filename, kind, run_id, findings, errors
                            )
                        elif mode == "yaml":
                            self._mask_yaml(
                                capsule_dir, filename, kind, run_id, findings, errors
                            )
                        else:
                            self._mask_text(
                                capsule_dir, filename, kind, run_id, findings, errors
                            )
                    except Exception:  # noqa: BLE001 — must not crash capture
                        logger.exception(
                            "novafabric.masking: pipeline failed on %s; masking it as text",
                            filename,
                        )
                        del findings[found:]
                        # Fail closed (compliance-privacy-05): the error used to say
                        # "redact" while the file was left as it was. Mask it as plain
                        # text; when even that cannot run, withhold its content.
                        try:
                            action = self._fail_closed_file(
                                capsule_dir, filename, kind, run_id, findings, errors
                            )
                        except Exception:  # noqa: BLE001 — the other files go on
                            del findings[found:]
                            if not _removed(capsule_dir, filename):
                                stuck.append(filename)
                                continue
                            action = "drop"
                        errors.append(_pipeline_error(filename, action))
        finally:
            self._close()
        if stuck:
            raise UnmaskedFileError(stuck)
        return findings, errors

    def _fail_closed_file(
        self,
        root: Path,
        filename: str,
        kind: str,
        run_id: str,
        findings: list[dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> str:
        """After a file's structured masking raised: mask it as text, else withhold it.

        Returns the ``action_taken`` to record — ``redact`` when the text pass ran,
        ``drop`` when the file's content was replaced by a placeholder (binary, or
        the text pass failed too). The schema allows only these two: a
        masking error never leaves the value in place. Energy receipts have the
        text of every field withheld instead (:func:`_withhold_receipts`).
        """
        try:
            # Receipts are never masked as raw lines: that would break their hashes.
            if filename == RECEIPTS_FILE:
                _withhold_receipts(root, "masking failed")
                return "drop"
            if self._mask_text(root, filename, kind, run_id, findings, errors):
                return "redact"
        except Exception:  # noqa: BLE001 — fall through to withholding the file
            logger.exception("novafabric.masking: text fallback failed on %s", filename)
        _rewrite(root, filename, _withheld(filename))
        return "drop"

    # -- per-file walkers ---------------------------------------------------

    def _mask_jsonl(
        self,
        root: Path,
        filename: str,
        kind: str,
        run_id: str,
        findings: list[dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> None:
        raw = read_capsule_text(root, filename, operation=_FILE_OPERATION)
        out_lines: list[str] = []
        changed_any = False
        byte_pos = 0
        for lineno, line in enumerate(split_lines(raw, keepends=True), start=1):
            line_start = byte_pos
            byte_pos += len(line.encode("utf-8"))
            stripped = line.strip()
            if not stripped:
                out_lines.append(line)
                continue

            def apply(json_path: str, value: str, _n: int = lineno, _o: int = line_start) -> str:
                ref = f"{filename}#L{_n}" + (f" {json_path}" if json_path else "")
                field = MaskField(target_kind=kind, target_ref=ref, byte_offset=_o)
                return self._apply_chain(field, value, run_id, findings, errors)

            try:
                obj = json.loads(stripped)
                receipt = _walk_receipt(obj, apply) if filename == RECEIPTS_FILE else None
                new_obj, changed = receipt or _walk(obj, "", apply)
            except (ValueError, RecursionError):
                # Not JSON that can be walked — malformed, or nested past the
                # recursion limit (tool arguments are arbitrary JSON). Mask the line
                # as text: passing it through left its values unmasked, and a
                # RecursionError used to abort the whole file (compliance-privacy-05).
                body = line.rstrip("\r\n")
                masked = apply("", body)
                out_lines.append(masked + line[len(body):])
                changed_any = changed_any or masked != body
                continue
            if changed:
                newline = "\n" if line.endswith("\n") else ""
                out_lines.append(json.dumps(new_obj) + newline)
                changed_any = True
            else:
                out_lines.append(line)
        if changed_any:
            _rewrite(root, filename, "".join(out_lines))

    def _mask_yaml(
        self,
        root: Path,
        filename: str,
        kind: str,
        run_id: str,
        findings: list[dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> None:
        # A ``.json`` file (file-effects.json) is read and written as JSON: a
        # YAML rewrite left it unreadable to everything that parses it as JSON.
        # Text that is not valid JSON raises, and the caller masks it as text.
        as_json = filename.endswith(".json")
        raw = read_capsule_text(root, filename, operation=_FILE_OPERATION)
        obj = json.loads(raw) if as_json else _bounded_yaml.safe_load(raw)
        if not isinstance(obj, (dict, list)):
            return

        def apply(yaml_path: str, value: str) -> str:
            ref = f"{filename}" + (f" {yaml_path}" if yaml_path else "")
            field = MaskField(target_kind=kind, target_ref=ref, byte_offset=0)
            return self._apply_chain(field, value, run_id, findings, errors)

        new_obj, changed = _walk(obj, "", apply)
        if changed:
            if filename == FILE_EFFECTS_REF and isinstance(new_obj, dict):
                # Replay resolves the recorded paths. A masked path names no file,
                # so it would be counted as one the run never touched: the record
                # has to say itself that it cannot be used.
                new_obj["complete"] = False
                new_obj["reason"] = "operator maskers redacted this record at capture"
            text = (
                json.dumps(new_obj, indent=2, sort_keys=True) + "\n"
                if as_json
                else yaml.dump(new_obj, allow_unicode=True)
            )
            _rewrite(root, filename, text)

    def _mask_text(
        self,
        root: Path,
        filename: str,
        kind: str,
        run_id: str,
        findings: list[dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> bool:
        """Mask a free-text file (``outputs/**``, a job log, ...) one line at a time.

        Each line, without its terminator, is one value (ref ``<file>#L<n>``). A
        binary artifact is skipped: maskers take strings, never raw blobs (ADR-0135
        D1), and the built-in scanner covers it. A file over the scan bound is read
        a line at a time (:meth:`_mask_large_text`).
        Returns whether the file was scanned (False for a skipped one).
        """
        with open_capsule_file(root, filename, operation=_FILE_OPERATION) as fh:
            st = os.fstat(fh.fileno())
            if st.st_size > _secrets.MAX_ARTIFACT_SCAN_BYTES:
                return self._mask_large_text(
                    fh, root, filename, kind, run_id, findings, errors
                )
            data = fh.read()
        if _secrets._is_binary(data):
            return False
        out: list[str] = []
        changed = False
        byte_pos = 0
        for lineno, line in enumerate(split_lines(data.decode("utf-8"), keepends=True), start=1):
            line_start = byte_pos
            byte_pos += len(line.encode("utf-8"))
            body = line.rstrip("\r\n")
            if not body.strip():
                out.append(line)
                continue
            field = MaskField(
                target_kind=kind, target_ref=f"{filename}#L{lineno}", byte_offset=line_start
            )
            new = self._apply_chain(field, body, run_id, findings, errors)
            changed = changed or new != body
            out.append(new + line[len(body):])
        if changed:
            _rewrite(root, filename, "".join(out), file_mode=st.st_mode & 0o7777)
        return True

    def _mask_large_text(
        self,
        fh: BinaryIO,
        root: Path,
        filename: str,
        kind: str,
        run_id: str,
        findings: list[dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> bool:
        """:meth:`_mask_text` for a file too large to hold: all its output is kept.

        A line over the bound cannot be given to a masker, so it alone is replaced
        by a marker and recorded. Whether a file is binary is decided by its start,
        as the built-in scanner decides it; a later byte that is not UTF-8 is written
        back as it was.
        """
        if _secrets._looks_binary(fh.read(_secrets._STREAM_WINDOW_BYTES)):
            return False
        fh.seek(0)
        lines = bounded_lines(
            io.TextIOWrapper(fh, encoding="latin-1", newline=""),
            _secrets.MAX_ARTIFACT_SCAN_BYTES,
        )

        def masked() -> Iterator[bytes]:
            byte_pos = 0
            changed = False
            for lineno, (raw, ending, size) in enumerate(lines, start=1):
                line_start = byte_pos
                byte_pos += size + len(ending)
                ref = f"{filename}#L{lineno}"
                if raw is None:
                    errors.append(_pipeline_error(ref, "drop", reason="oversize"))
                    logger.warning(
                        "novafabric.masking: %s is too long to mask; the line is withheld", ref
                    )
                    changed = True
                    yield _LINE_WITHHELD + ending
                    continue
                body = raw.decode("utf-8", errors="surrogateescape")
                if body.strip():
                    field = MaskField(target_kind=kind, target_ref=ref, byte_offset=line_start)
                    new = self._apply_chain(field, body, run_id, findings, errors)
                    changed = changed or new != body
                    body = new
                yield body.encode("utf-8", errors="surrogateescape") + ending
            if not changed:
                raise _NothingChanged

        try:
            replace_capsule_file(
                root,
                filename,
                masked(),
                operation=_FILE_OPERATION,
                file_mode=os.fstat(fh.fileno()).st_mode & 0o7777,
            )
        except _NothingChanged:
            pass  # the file stays as it was
        return True

    def mask_mapping(
        self,
        obj: dict[str, Any],
        ref: str,
        kind: str,
        run_id: str,
        *,
        keep: Callable[[str, str], bool] | None = None,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
        """Mask every string value of an in-memory mapping (the manifest).

        ``capsule.yaml`` is written from a data structure, after the main pass,
        so maskers see it here -- before it is written or signed -- exactly as the
        built-in scanner's :meth:`SecretScannerV0.redact_manifest` does. Returns
        ``(new_obj, findings, errors)``; the input is not mutated. Never raises.

        A failure never returns a value unmasked: a string that cannot be masked
        becomes a marker, and a top-level entry that cannot be walked is
        withheld. Both are recorded in ``errors``.

        *keep*, given a string's path and value, names the ones that are not
        shown to the maskers: values the writer itself defines.
        """
        findings: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        if not self._maskers:
            return obj, findings, errors

        def failed(target_ref: str, action: str) -> None:
            # No traceback: an exception message can quote the value.
            logger.warning("novafabric.masking: pipeline failed on %s; value withheld", target_ref)
            errors.append(_pipeline_error(target_ref, action))

        def apply(path: str, value: str) -> str:
            if keep is not None and keep(path, value):
                return value
            target_ref = ref + (f" {path}" if path else "")
            field = MaskField(target_kind=kind, target_ref=target_ref, byte_offset=0)
            try:
                return self._apply_chain(field, value, run_id, findings, errors)
            except Exception:  # noqa: BLE001 — must not crash capture
                failed(target_ref, "redact")
                return _PIPELINE_MARKER

        new_obj: dict[str, Any] = {}
        try:
            for key, value in obj.items():
                try:
                    new_obj[key], _changed = _walk(value, str(key), apply)
                except Exception:  # noqa: BLE001 — e.g. nested past the recursion limit
                    # Withhold the entry; an empty container keeps its type.
                    failed(f"{ref} {key}", "drop")
                    new_obj[key] = (
                        type(value)() if isinstance(value, (dict, list)) else _PIPELINE_MARKER
                    )
        finally:
            self._close()
        return new_obj, findings, errors

    # -- masker chain -------------------------------------------------------

    def _apply_chain(
        self,
        field: MaskField,
        value: str,
        run_id: str,
        findings: list[dict[str, Any]],
        errors: list[dict[str, Any]],
    ) -> str:
        """Run every masker over one value in declared order (ADR-0135 D3)."""
        current = value
        applied = 0
        for loaded in self._maskers:
            spec = loaded.spec
            if len(_utf8(current)) > spec.max_input_bytes:
                current = self._fail_closed(loaded, field, "oversize", None, errors)
                continue
            context = MaskContext(
                run_id=run_id,
                tenant=self._tenant,
                masker_config=MappingProxyType(spec.config),
            )
            try:
                result = self._call_bounded(loaded, field, current, context)
            except _MaskerTimeout:
                current = self._fail_closed(loaded, field, "timeout", None, errors)
                continue
            except _MaskerRaised as exc:
                current = self._fail_closed(loaded, field, "raised", exc.detail, errors)
                continue
            except Exception as exc:  # noqa: BLE001 — fail-closed, never crash capture
                current = self._fail_closed(loaded, field, "raised", repr(exc), errors)
                continue
            if result is UNCHANGED or result == current:
                continue  # declined / no-op: no finding (spec §Edge cases)
            if not isinstance(result, str) or (current and current in result):
                # Not a string, or the pre-mask value leaks through verbatim.
                current = self._fail_closed(loaded, field, "declined_invalid", None, errors)
                continue
            findings.append({
                "finding_id": new_ulid(),
                "masker_id": loaded.masker_id,
                "masker_version": loaded.masker_version,
                "pattern_id": loaded.pattern_id,
                "target_kind": field.target_kind,
                "target_ref": field.target_ref,
                "byte_offset": field.byte_offset,
                "byte_length": len(_utf8(current)),
                "match_hash": self._match_hash(current),
                "redaction_strategy": "mask",
                "replacement": result,
                "chain_position": applied,
            })
            applied += 1
            current = result
        return current

    def _match_hash(self, value: str) -> str:
        """``sha256:``-prefixed HMAC-SHA256 of *value* under this pipeline's key.

        A finding's value is often the PII itself (``user.email``); a plain
        SHA-256 of it, sealed into a WORM capsule, is dictionary-reversible and
        survives ``nova pii erase``. Within one capture equal values still share
        a hash, which is all attribution needs.
        """
        digest = hmac.new(self._match_key, _utf8(value), hashlib.sha256)
        return "sha256:" + digest.hexdigest()

    def _fail_closed(
        self,
        loaded: LoadedMasker,
        field: MaskField,
        reason: str,
        detail: str | None,
        errors: list[dict[str, Any]],
    ) -> str:
        """Apply the most restrictive action and record the failure (D5)."""
        masker_id = loaded.masker_id
        errors.append({
            "masker_id": masker_id,
            "masker_version": loaded.masker_version,
            "target_ref": field.target_ref,
            "reason": reason,
            "action_taken": loaded.spec.on_error,
            "detail_hash": None if detail is None else _sha256(detail.encode("utf-8")),
        })
        logger.warning(
            "novafabric.masking: masker %r %s on %s; field %sed (fail-closed)",
            masker_id, reason, field.target_ref, loaded.spec.on_error,
        )
        if loaded.spec.on_error == "drop":
            return ""
        return f"[MASKED:{masker_id}]"

    # -- bounded execution --------------------------------------------------

    def _call_bounded(
        self, loaded: LoadedMasker, field: MaskField, value: str, context: MaskContext
    ) -> Any:
        """Run one masker call under its ``timeout_ms`` budget (D5).

        A masker that overran its budget once is not called again: every later
        value it would see times out at once (fail-closed). Calls run on a daemon
        thread, which the interpreter never waits for at exit — the
        ``ThreadPoolExecutor`` used before was joined by an exit hook whatever
        ``shutdown(wait=False)`` said, and a fresh one per timed-out value left one
        stuck thread per value: ``nova capture`` could never exit
        (compliance-privacy-06).
        """
        masker_id = loaded.spec.id
        if masker_id in self._timed_out:
            raise _MaskerTimeout()
        # Process-wide: a masker may have kept what it fell back to without the module.
        if refused_imports():
            raise _ImportRefused("import refused earlier")
        if self._worker is None:
            self._worker = _DaemonWorker()
        future = self._worker.submit(
            _invoke, loaded.masker, field, value, context, self._untrusted_root
        )
        try:
            result = future.result(timeout=loaded.spec.timeout_ms / 1000.0)
            # Another thread's refusal may have changed what this call used.
            if refused_imports():
                raise _ImportRefused("import refused during the call")
            return result
        except _ImportRefused:
            logger.warning(
                "novafabric.masking: an import from a source capsule was refused; masker %r "
                "is not called again in this process and what it would see is withheld",
                masker_id,
            )
            raise
        except TimeoutError:
            if future.done():
                raise  # it finished as the budget ran out → reason "raised"
            # Abandon the (stuck) worker — a daemon, so it never blocks exit — and
            # stop calling this masker; others get a fresh worker on their next call.
            self._worker = None
            self._timed_out.add(masker_id)
            raise _MaskerTimeout() from None

    def _close(self) -> None:
        if self._worker is not None:
            self._worker.close()
            self._worker = None


#: Every line of it carries ``payload_hash``, a hash of the rest of the line.
RECEIPTS_FILE = "energy-receipts.jsonl"

#: What stands for a receipt field a masker dropped (some may not be empty) and
#: for one withheld.
_FIELD_DROPPED = "[MASKED]"
_FIELD_WITHHELD = "[novafabric: withheld]"


@functools.cache
def _receipt_vocabulary() -> dict[str, re.Pattern[str]]:
    """Path → the values NovaFabric itself writes there; none can carry free text."""
    from novafabric.energy import _receipt as receipt  # noqa: PLC0415

    def one_of(*values: str) -> str:
        return "|".join(re.escape(v) for v in values)

    ulid = "[0-9A-HJKMNP-TV-Z]{26}"
    digest = "sha256:[0-9a-f]{64}"
    moment = r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?"
    enums: dict[str, type[Enum]] = {
        "action_ref.kind": receipt.ActionKind,
        "measurement_source": receipt.MeasurementSource,
        "measurement_scope": receipt.MeasurementScope,
        "confidence": receipt.Confidence,
        "attribution_method": receipt.AttributionMethod,
        "carbon_accounting_mode": receipt.CarbonAccountingMode,
        "hardware.accelerator_kind": receipt.AcceleratorKind,
        "hardware.counters_available": receipt.CounterName,
    }
    patterns = {path: one_of(*(m.value for m in enum)) for path, enum in enums.items()}
    patterns |= {
        "schema_version": r"0\.1\.\d{1,4}",
        "receipt_id": ulid,
        "run_id": ulid,
        "capsule_id": f"(capsule:)?{ulid}",
        "payload_hash": digest,
        "seal.merkle_leaf_hash": digest,
        "generated_at": moment,
        "grid_intensity_source.retrieved_at": moment,
        "sampling.integrator": one_of("counter_delta", "trapezoidal", "left_riemann", "none"),
        "error_model.kind": one_of("relative", "absolute", "interval", "none"),
        "grid_intensity_source.method": one_of(
            "api_marginal", "api_average", "static_table", "declared"
        ),
        "grid_intensity_source.double_count_guard": one_of(
            "location_unique", "market_certificate_id", "none"
        ),
    }
    return {path: re.compile(pattern) for path, pattern in patterns.items()}


def _walk_receipt(obj: Any, apply: Callable[[str, str], str]) -> tuple[Any, bool] | None:
    """:func:`_walk` for one energy receipt; None when *obj* is not a receipt.

    Values NovaFabric defines are not shown to *apply*. ``payload_hash`` is computed
    again for a changed receipt whose hash matched before the change, so masking
    does not read as tampering and a receipt that was already bad stays bad.
    """
    from novafabric.energy._receipt import EnergyReceipt  # noqa: PLC0415

    try:
        before = EnergyReceipt.model_validate(obj)
    except ValueError:
        return None
    vocabulary = _receipt_vocabulary()

    def shown(path: str, value: str) -> str:
        pattern = vocabulary.get(path.split("[", 1)[0])
        if pattern is not None and pattern.fullmatch(value):
            return value
        new = apply(path, value)
        return new if new or not value else _FIELD_DROPPED

    new_obj, changed = _walk(obj, "", shown)
    if changed and before.payload_hash == before.compute_payload_hash():
        try:
            after = EnergyReceipt.model_validate(new_obj)
        except ValueError:  # a number written as a string was masked: leave it bad
            pass
        else:
            new_obj = {**new_obj, "payload_hash": after.compute_payload_hash()}
    return new_obj, changed


def _withhold_receipts(root: Path, why: str) -> None:
    """Withhold the text of every receipt, keeping its figures and a matching hash.

    A line that is not a receipt is replaced whole.
    """
    raw = read_capsule_text(root, RECEIPTS_FILE, operation=_FILE_OPERATION)
    out: list[str] = []
    for line in split_lines(raw, keepends=True):
        stripped = line.strip()
        if not stripped:
            out.append(line)
            continue
        try:
            receipt = _walk_receipt(json.loads(stripped), lambda _p, _v: _FIELD_WITHHELD)
        except (ValueError, RecursionError):
            receipt = None
        body = (
            f"[novafabric: line withheld — {why}]" if receipt is None else json.dumps(receipt[0])
        )
        out.append(body + line[len(line.rstrip("\r\n")):])
    _rewrite(root, RECEIPTS_FILE, "".join(out))


#: Files parsed as structured data, all NovaFabric's own; any other file is free text
#: (one value per line) even when it happens to be YAML or JSON -- re-serializing an
#: arbitrary workload file would rewrite bytes nobody masked.
_STRUCTURED_YAML: frozenset[str] = frozenset(
    {"capsule.yaml", "env.lock", "file-effects.json", "replay.yaml"}
)
_STRUCTURED_JSONL: frozenset[str] = frozenset(
    name
    for name in (
        *(name for name, _ in SCAN_TARGETS + ARTIFACT_SCAN_TARGETS),
        *CAPSULE_STREAMS,
        RECEIPTS_FILE,
    )
    if name.endswith(".jsonl")
)

#: What stands for a line too long to give to a masker.
_LINE_WITHHELD = b"[novafabric: line withheld \xe2\x80\x94 too long to mask]"


#: The ``operation`` named in a ``_capsule_fs`` refusal.
_FILE_OPERATION = "the masking pipeline"


def bounded_lines(text: TextIO, limit: int) -> Iterator[tuple[bytes | None, bytes, int]]:
    """``(body, ending, len(body))`` of each line of *text*, holding one line of it.

    *text* is a Latin-1 reader with ``newline=""``, so a character is a byte and a
    line ends where :func:`~novafabric._lines.split_lines` ends it. *body* is None
    for a line of more than *limit* bytes; its length is still given.
    """
    most = limit + 2  # a whole line: the limit and the two bytes that can end it
    while line := text.readline(most):
        size = len(line.rstrip("\r\n"))
        fits = size <= limit
        while len(line) == most and not line.endswith(("\n", "\r")):
            line = text.readline(most)
            size += len(line.rstrip("\r\n"))
            fits = False
        body = line.rstrip("\r\n")
        ending = line[len(body):].encode("latin-1")
        yield (body.encode("latin-1") if fits else None), ending, size


def _pipeline_error(target_ref: str, action: str, *, reason: str = "raised") -> dict[str, Any]:
    """The ``masker_errors`` entry for a failure of the pipeline itself."""
    return {
        "masker_id": _PIPELINE_ID,
        "masker_version": _PIPELINE_VERSION,
        "target_ref": target_ref,
        "reason": reason,
        "action_taken": action,
        "detail_hash": None,
    }


def _withheld(filename: str, why: str = "masking failed") -> str:
    return f"[novafabric: {filename} withheld — {why}]\n"


def withhold_streams(
    capsule_dir: Path,
    targets: list[tuple[str, str]] | None = None,
    why: str = "masking failed",
) -> list[dict[str, Any]]:
    """Replace every file the maskers were to walk with a marker; one error entry each.

    For a masking step that raised, or that a capture never reached: which files it
    had finished is not known, so all of *targets* go. Energy receipts keep their
    figures (:func:`_withhold_receipts`). A file that cannot be rewritten is removed;
    one that can be neither raises :class:`UnmaskedFileError` after the others are
    done, and the capsule stays unfinished.
    """
    with _root_held(capsule_dir):
        return _withhold_held(capsule_dir, targets, why)


def _withhold_held(
    capsule_dir: Path, targets: list[tuple[str, str]] | None, why: str
) -> list[dict[str, Any]]:
    errors: list[dict[str, Any]] = []
    stuck: list[str] = []
    for filename, _kind in default_targets(capsule_dir) if targets is None else targets:
        path = capsule_dir / filename
        if not path.is_file() or path.is_symlink():
            continue
        with writable_folder(capsule_dir, filename):
            try:
                if filename == RECEIPTS_FILE:
                    _withhold_receipts(capsule_dir, why)
                else:
                    _rewrite(capsule_dir, filename, _withheld(filename, why))
            except (OSError, ValueError, CapsuleEntryError):
                if not _removed(capsule_dir, filename):
                    stuck.append(filename)
                    continue
        errors.append(_pipeline_error(filename, "drop"))
    if stuck:
        raise UnmaskedFileError(stuck, errors)
    return errors


def _removed(capsule_dir: Path, filename: str) -> bool:
    """Remove a file that could not be rewritten; False, and logged, if it stays.

    No link is followed: a folder or a capsule root that was swapped for one is
    refused, never removed through.
    """
    try:
        remove_capsule_file(capsule_dir, filename, operation=_FILE_OPERATION)
    except (OSError, CapsuleEntryError) as exc:
        logger.error(
            "novafabric.masking: %s can be neither rewritten nor removed (%s); "
            "it is not masked and the capsule stays unfinished",
            filename, type(exc).__name__,
        )
        return False
    return True


def run_or_withhold(
    pipeline: Any,
    capsule_dir: Path,
    run_id: str,
    targets: list[tuple[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """``pipeline.run``; when it raises, withhold every file it was to mask.

    An interrupt or exit is raised again, after the files are withheld.
    """
    try:
        findings, errors = (
            pipeline.run(capsule_dir, run_id=run_id)
            if targets is None
            else pipeline.run(capsule_dir, run_id, targets=targets)
        )
    except UnmaskedFileError:
        raise  # not a failed step: every other file is done
    except BaseException as exc:
        # No traceback: an exception message can quote a value.
        logger.error(
            "novafabric.masking: the masking step failed (%s); the files it was to "
            "mask are withheld", type(exc).__name__,
        )
        errors = withhold_streams(capsule_dir, targets)
        if not isinstance(exc, Exception):
            raise
        return [], errors
    return findings, errors


def _rewrite(root: Path, filename: str, text: str, *, file_mode: int | None = None) -> None:
    """Replace capsule file *filename* with *text*, never through a planted link."""
    replace_capsule_file(
        root, filename, text.encode("utf-8"), operation=_FILE_OPERATION, file_mode=file_mode
    )


def _walk_mode(ref: str) -> str:
    """``jsonl`` | ``yaml`` | ``text`` for a capsule-relative ref."""
    if ref in _STRUCTURED_JSONL:
        return "jsonl"
    return "yaml" if ref in _STRUCTURED_YAML else "text"


def default_targets(capsule_dir: Path) -> list[tuple[str, str]]:
    """Every ``(ref, kind)`` the built-in ADR-0009 scanner walks in ``capsule_dir``.

    The structured streams, then the artifact targets and every other file the
    capsule keeps, in the scanner's own order
    (:func:`novafabric.capture.secrets.iter_artifact_targets`,
    :func:`~novafabric.capture.secrets.iter_other_targets`) -- one enumeration, so
    the masking walk and the built-in walk cannot drift apart.
    """
    walk = list(SCAN_TARGETS)
    # A folder that cannot be read is passed over here: the scanner names it as skipped.
    for targets in (iter_artifact_targets, iter_other_targets):
        found = targets(capsule_dir, unreadable=lambda _folder: None)
        walk.extend((ref, kind) for _path, ref, kind in found)
    return walk


def _walk(
    obj: Any, path: str, apply: Callable[[str, str], str]
) -> tuple[Any, bool]:
    """Walk structured string values; return (possibly new obj, changed)."""
    if isinstance(obj, str):
        new = apply(path, obj)
        return new, new != obj
    if isinstance(obj, dict):
        out: dict[Any, Any] = {}
        changed = False
        for key, val in obj.items():
            child = f"{path}.{key}" if path else str(key)
            new_val, val_changed = _walk(val, child, apply)
            out[key] = new_val
            changed = changed or val_changed
        return (out if changed else obj), changed
    if isinstance(obj, list):
        items: list[Any] = []
        changed = False
        for i, val in enumerate(obj):
            new_val, val_changed = _walk(val, f"{path}[{i}]", apply)
            items.append(new_val)
            changed = changed or val_changed
        return (items if changed else obj), changed
    return obj, False
