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

"""Inspect AI ``.eval`` archive import and export — experimental (NF-024).

A ``.eval`` log is a ZIP: ``header.json`` (or ``_journal/start.json`` for an
unfinished run), one ``samples/<id>_epoch_<n>.json`` per sample, and summaries.
:func:`import_eval_archive` maps its scores through the score bridge
(:mod:`novafabric.eval.inspect_interop`) and writes a ledger naming **every**
member with its digest, so nothing is dropped silently.

Transcripts hold prompts and model output, so they are **not** copied by
default. ``include_content=True`` keeps the archive byte for byte inside the
capsule, and refuses to if the secret scanner matches anything in it: the
capsule's redaction proof does not cover this file.

The archive is untrusted input: member count, sizes, compression ratio and
names are bounded before anything is inflated. No ``inspect-ai`` dependency.
Zstandard members (the current Inspect default) need Python 3.14 or the
optional ``zstandard`` package (``novafabric[ocs-compress]``).
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import os
import re
import struct
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, BinaryIO

from pydantic import ValidationError

from novafabric._capsule_fs import (
    CapsuleLinkError,
    make_capsule_dir,
    read_capsule_file,
    refuse_capsule_links,
    replace_capsule_file,
)
from novafabric._decode_error import without_document
from novafabric._json_depth import NestingTooDeepError, check_nesting
from novafabric._safe_path import atomic_write_bytes
from novafabric.capsule._manifest_write import is_sealed
from novafabric.capture.secrets import (
    redact_identifiers,
    redact_json_strings,
    scan_text_rule_ids,
)
from novafabric.compliance.export._seal_guard import sealed_export
from novafabric.eval import inspect_interop
from novafabric.eval.inspect_interop import (
    _UNLISTED,
    EXPORT_NOTES_KEY,
    INSPECT_EXTENSION_NS,
    InspectImportResult,
    InspectLogError,
    _digest,
    count_log_values,
    export_inspect_log,
    import_inspect_data,
    read_log_bytes,
)
from novafabric.eval.score_store import ScoreTurnBusyError, capsule_scores, score_turn
from novafabric.eval.scores import SCORES_FILENAME, append_score, read_scores
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    MEMBER_READ_ERRORS,
    open_member,
)

#: Version of the ``.eval`` archive ↔ capsule mapping implemented here.
EVAL_ARCHIVE_MAPPING_VERSION = "1.0.0"

_EXT_DIR = f"extensions/{INSPECT_EXTENSION_NS}"
#: Capsule-relative path of the import ledger.
EVAL_LEDGER_PATH = f"{_EXT_DIR}/eval-import.json"
#: Capsule-relative path of the preserved archive (``include_content=True`` only).
EVAL_SOURCE_PATH = f"{_EXT_DIR}/source.eval"

_ZSTD = 93
_SAMPLE_RE = re.compile(r"^samples/(.+)_epoch_(\d+)\.json$")
_HEADER, _START = "header.json", "_journal/start.json"
#: Run states Inspect accepts in a log header.
_RUN_STATUSES = ("started", "success", "cancelled", "error")
#: What a synthesised errored sample says in place of the error it does not hold.
_ERROR_NOT_COPIED = "error text not copied by the NovaFabric import"


@dataclass(frozen=True)
class ArchiveLimits:
    """Bounds applied to an untrusted archive."""

    max_archive_bytes: int = 512 * 1024 * 1024
    max_members: int = 100_000
    max_member_bytes: int = 256 * 1024 * 1024
    max_total_bytes: int = 1024 * 1024 * 1024
    max_ratio: int = 200


class SecretsFoundError(InspectLogError):
    """Content was to be preserved, but the secret scanner matched it."""


@dataclass(frozen=True)
class EvalImportReport:
    """What :func:`import_eval_archive` wrote."""

    result: InspectImportResult
    source_sha256: str
    member_count: int
    sample_count: int
    content_preserved: bool
    ledger_path: Path


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _unsafe_name(name: str) -> bool:
    return name.startswith("/") or "\\" in name or ".." in name.split("/")


def _check_members(infos: list[zipfile.ZipInfo], limits: ArchiveLimits) -> None:
    if len(infos) > limits.max_members:
        raise InspectLogError(f"archive has {len(infos)} members (limit {limits.max_members})")
    total = 0
    for info in infos:
        name = info.filename
        if _unsafe_name(name):
            raise InspectLogError(f"unsafe member name {name!r}")
        if info.flag_bits & 0x1:
            raise InspectLogError(f"{name}: encrypted members are not supported")
        if info.file_size > limits.max_member_bytes:
            raise InspectLogError(f"{name} is larger than {limits.max_member_bytes} bytes")
        if (
            info.file_size > 10 * 1024 * 1024
            and info.file_size > info.compress_size * limits.max_ratio
        ):
            raise InspectLogError(f"{name}: compression ratio exceeds {limits.max_ratio}")
        total += info.file_size
    if total > limits.max_total_bytes:
        raise InspectLogError(
            f"archive declares {total} uncompressed bytes (limit {limits.max_total_bytes})"
        )


def _zstd_opener(name: str) -> tuple[Callable[[bytes], IO[bytes]], type[Exception]]:
    """What opens Zstandard data for sized reads that inflate in steps, and its error."""
    try:
        import zstandard

        return zstandard.ZstdDecompressor().stream_reader, zstandard.ZstdError
    except ImportError as exc:
        try:  # Python 3.14
            zstd = importlib.import_module("compression.zstd")
        except ImportError:
            raise InspectLogError(
                f"{name} is Zstandard-compressed; install the optional "
                "'zstandard' package (novafabric[ocs-compress])"
            ) from exc
        return lambda raw: zstd.ZstdFile(io.BytesIO(raw)), zstd.ZstdError


def _inflate_zstd(source: BinaryIO, info: zipfile.ZipInfo) -> bytes:
    """Decompress a method-93 member, stopping at its declared size.

    Not through ``zipfile``, which knows the method from Python 3.14 on: it may inflate
    the member whole for one sized read.
    """
    open_zstd, zstd_error = _zstd_opener(info.filename)
    source.seek(info.header_offset)
    local = source.read(30)
    if len(local) != 30 or local[:4] != b"PK\x03\x04":
        raise InspectLogError(f"{info.filename}: damaged local file header")
    name_len, extra_len = struct.unpack("<HH", local[26:30])
    source.seek(name_len + extra_len, io.SEEK_CUR)
    raw = source.read(info.compress_size)
    try:
        with open_zstd(raw) as reader:
            chunks: list[bytes] = []
            remaining = info.file_size + 1
            while remaining and (chunk := reader.read(min(remaining, 1 << 20))):
                chunks.append(chunk)
                remaining -= len(chunk)
    except (zstd_error, EOFError) as exc:
        raise InspectLogError(f"{info.filename}: damaged Zstandard data") from exc
    data = b"".join(chunks)
    if len(data) != info.file_size or zlib.crc32(data) != info.CRC:
        raise InspectLogError(f"{info.filename}: size or CRC mismatch")
    return data


def _read_member(zf: zipfile.ZipFile, source: BinaryIO, info: zipfile.ZipInfo) -> bytes:
    if info.compress_type == _ZSTD:
        return _inflate_zstd(source, info)
    try:
        with open_member(zf, info) as handle:
            return handle.read(info.file_size + 1)
    except MEMBER_READ_ERRORS as exc:
        raise InspectLogError(
            f"cannot read member {info.filename}: {type(exc).__name__}"
        ) from exc


def _json(data: bytes, name: str) -> Any:
    if b"\0" in data:  # UTF-16 or UTF-32, which the count would misread
        raise InspectLogError(f"{name} is not valid JSON")
    count_log_values(data, name)
    try:
        value = json.loads(data)
        check_nesting(value)
        return value
    except NestingTooDeepError as exc:
        raise InspectLogError(f"{name}: {exc}") from exc
    except (ValueError, RecursionError) as exc:
        raise InspectLogError(f"{name} is not valid JSON") from without_document(exc)


def _scan(name: str, data: bytes) -> list[str]:
    """Secret-rule ids matching a member, on the raw text and on its decoded strings."""
    text = data.decode("utf-8", errors="replace")
    hits = scan_text_rule_ids(text)
    if not hits and b"\0" not in data:
        count_log_values(data, name)  # refused, never stored without this scan
        try:
            value = json.loads(text)
            if redact_json_strings(value) != value:
                hits = ["secret-in-json-string"]
        except (ValueError, RecursionError):
            pass
    return [f"{name}: {rule}" for rule in hits]


def import_eval_archive(
    path: str | Path,
    capsule: str | Path,
    *,
    include_content: bool = False,
    limits: ArchiveLimits = ArchiveLimits(),
) -> EvalImportReport:
    """Import a ``.eval`` archive into *capsule* (created if missing).

    Scores go to ``scores.jsonl`` and the ledger to
    ``extensions/org.inspect/eval-import.json``. The ledger names every member
    with its digest and what happened to it. With *include_content* the archive
    is also stored unchanged, which is the only lossless mode.

    Secret-scanner matches in ids, names, status and score values are masked in
    the ledger, in the scores and in error messages; a masked sample id gets a
    short suffix so samples stay distinct.

    Raises:
        FileNotFoundError: *path* does not exist.
        InspectLogError: not a supported, in-bounds ``.eval`` archive; the
            capsule is sealed or already holds an ``.eval`` import.
        CapsuleLinkError: the capsule holds a symlink; nothing is written.
        SecretsFoundError: *include_content* and the scanner matched.
    """
    try:
        return _import_archive(Path(path), Path(capsule), include_content, limits)
    except InspectLogError as exc:
        # Messages quote member names, which come from the archive.
        raise type(exc)(redact_identifiers(str(exc))) from None


def _import_archive(
    src: Path, capsule_dir: Path, include_content: bool, limits: ArchiveLimits
) -> EvalImportReport:
    if is_sealed(capsule_dir):
        raise InspectLogError(f"{capsule_dir} is sealed; import before sealing")
    if capsule_dir.is_symlink():
        raise CapsuleLinkError(f"capsule {capsule_dir} is a symlink; eval import never follows one")
    if capsule_dir.is_dir():
        # Before the first write, not at whichever write meets the link.
        refuse_capsule_links(capsule_dir, operation="eval import")
    _refuse_second_import(capsule_dir)
    blob = read_log_bytes(src, limits.max_archive_bytes)
    stream = io.BytesIO(blob)
    try:
        zf = zipfile.ZipFile(stream)
    except ARCHIVE_OPEN_ERRORS as exc:
        raise InspectLogError(f"{src} is not a .eval (ZIP) archive") from exc

    members: list[dict[str, Any]] = []
    samples: list[dict[str, Any]] = []
    sample_meta: list[dict[str, Any]] = []
    omitted: list[str] = []
    header: dict[str, Any] | None = None
    start: dict[str, Any] | None = None
    secrets: list[str] = []
    kept_values = 0
    with zf:
        infos = zf.infolist()
        _check_members(infos, limits)
        # A re-logged sample repeats its member name; as in Inspect, the last wins.
        last = {info.filename: index for index, info in enumerate(infos)}
        for index, info in enumerate(infos):
            name = info.filename
            data = _read_member(zf, stream, info)
            entry: dict[str, Any] = {"name": name, "size": len(data), "sha256": _sha256(data)}
            members.append(entry)
            if include_content:
                secrets += _scan(name, data)
            if last[name] != index:
                entry["status"] = "superseded"
                continue
            match = _SAMPLE_RE.match(name)
            if name in (_HEADER, _START):
                parsed = _json(data, name)
                if not isinstance(parsed, dict):
                    raise InspectLogError(f"{name} is not a JSON object")
                if name == _HEADER:
                    header = parsed
                else:
                    start = parsed
                entry["status"] = "mapped"
            elif match:
                sample = _json(data, name)
                if not isinstance(sample, dict):
                    raise InspectLogError(f"{name} is not a JSON object")
                if "id" not in sample or str(sample["id"]) != match.group(1) or (
                    str(sample.get("epoch")) != match.group(2)
                ):
                    raise InspectLogError(f"{name}: id/epoch do not match the member name")
                entry["status"] = "mapped"
                # Only identity and scores reach the score bridge; every other
                # field may carry content and is named, never copied.
                kept = {k: sample[k] for k in ("id", "epoch", "scores") if k in sample}
                kept_values += count_log_values(json.dumps(kept).encode("utf-8"), name)
                if kept_values > inspect_interop.MAX_LOG_VALUES:
                    raise InspectLogError(
                        "the scores of all samples together hold more than "
                        f"{inspect_interop.MAX_LOG_VALUES} JSON values"
                    )
                samples.append(kept)
                omitted += [
                    f"{name}:{k}" for k in sample if k not in ("id", "epoch", "scores")
                ]
                sample_meta.append(
                    {
                        "id": sample["id"],
                        "epoch": sample["epoch"],
                        "member": name,
                        "uuid": sample.get("uuid"),
                        "errored": sample.get("error") is not None,
                        "scored": bool(sample.get("scores")),
                    }
                )
            else:
                entry["status"] = "not-mapped"

    if header is not None:
        # The start journal only stands in for a missing header; beside one it maps nothing.
        for entry in members:
            if entry["name"] == _START and entry["status"] == "mapped":
                entry["status"] = "not-mapped"
    head = header if header is not None else start
    if head is None:
        raise InspectLogError(f"{src}: neither {_HEADER} nor {_START} — not an Inspect log")
    log = {
        "version": head.get("version"),
        "eval": head.get("eval"),
        "results": head.get("results"),
        "samples": samples,
    }
    try:
        result = import_inspect_data(log, str(src))
    except ValidationError as exc:
        raise InspectLogError(f"{src}: a score cannot be represented") from exc
    if include_content:
        # Bytes outside any member (comments, prefix data) are stored too.
        secrets += _scan("<archive bytes>", blob)
    if secrets:
        raise SecretsFoundError(
            f"{src} was not imported: the secret scanner matched "
            + "; ".join(secrets[:5])
            + ". Import without content, or sanitise the log first."
        )
    result.omitted.extend(omitted)
    # Header values kept verbatim (task args, model args, metadata) can hold secrets.
    result.unmapped = redact_json_strings(result.unmapped)
    # Header blocks with no score target are named; ``results`` is also kept, for
    # its reducers and scored/unscored denominators.
    result.omitted.extend(
        f"{_HEADER if header is not None else _START}:{k}"
        for k in head
        if k not in ("version", "eval", "results", "status")
    )
    result.omitted = redact_identifiers(result.omitted)
    for meta in sample_meta:
        meta["subject"] = _digest(
            {"task": result.provenance.task, "sample_id": meta["id"], "epoch": meta["epoch"]}
        )
        masked = redact_identifiers(str(meta["id"]))
        if masked != str(meta["id"]):
            # Export writes one member per id, so two masked ids must differ.
            meta["id"] = f"{masked}~{meta['subject'][7:15]}"
        meta["member"] = redact_identifiers(meta["member"])
        meta["uuid"] = redact_json_strings(meta["uuid"])
    for entry in members:
        entry["name"] = redact_identifiers(entry["name"])
    capsule_dir.mkdir(parents=True, exist_ok=True)  # the turn is on the directory
    try:
        with score_turn(capsule_dir):
            # Again: another import may have finished since the first look.
            _refuse_second_import(capsule_dir)
            had_scores = os.path.lexists(capsule_dir / SCORES_FILENAME)
            make_capsule_dir(capsule_dir, "extensions", operation="eval import")
            make_capsule_dir(capsule_dir, _EXT_DIR, operation="eval import")
            for score in result.scores:
                append_score(capsule_dir / SCORES_FILENAME, score)
            if include_content:
                replace_capsule_file(capsule_dir, EVAL_SOURCE_PATH, blob, operation="eval import")
            ledger = {
                "mapping_version": EVAL_ARCHIVE_MAPPING_VERSION,
                "source_sha256": _sha256(blob),
                "source_size": len(blob),
                "status": redact_json_strings(head.get("status")),
                "complete": header is not None,
                "content_preserved": include_content,
                # Scores that were there before the import are not in the source archive.
                "scores_sha256": "mixed" if had_scores else _scores_digest(capsule_dir),
                "provenance": result.provenance.model_dump(),
                "results": redact_json_strings(head.get("results")),
                "unmapped": result.unmapped,
                "omitted": result.omitted,
                "samples": sample_meta,
                "aggregates": result.aggregates,
                "members": members,
            }
            replace_capsule_file(
                capsule_dir,
                EVAL_LEDGER_PATH,
                json.dumps(ledger, indent=2, default=str).encode("utf-8"),
                operation="eval import",
            )
    except ScoreTurnBusyError as exc:
        raise InspectLogError(str(exc)) from exc
    return EvalImportReport(
        result=result,
        source_sha256=ledger["source_sha256"],
        member_count=len(members),
        sample_count=len(sample_meta),
        content_preserved=include_content,
        ledger_path=capsule_dir / EVAL_LEDGER_PATH,
    )


def _refuse_second_import(capsule_dir: Path) -> None:
    if os.path.lexists(capsule_dir / EVAL_LEDGER_PATH):
        raise InspectLogError(f"{capsule_dir} already holds an .eval import")


def _scores_digest(capsule_dir: Path) -> str | None:
    try:
        return _sha256(read_capsule_file(capsule_dir, SCORES_FILENAME))
    except FileNotFoundError:
        return None


def _load_ledger(capsule_dir: Path) -> dict[str, Any]:
    try:
        raw = read_capsule_file(capsule_dir, EVAL_LEDGER_PATH, max_bytes=256 * 1024 * 1024)
    except FileNotFoundError:
        return {}
    ledger = _json(raw, EVAL_LEDGER_PATH)
    if not isinstance(ledger, dict):
        raise InspectLogError(f"{EVAL_LEDGER_PATH} is not a JSON object")
    return ledger


def _holds_only_imported_scores(capsule_dir: Path, digest: object) -> bool:
    """True when the capsule's scores are still the ones its preserved source held."""
    if digest != _scores_digest(capsule_dir):
        return False
    # A sealed capsule takes later scores in the score store, not in its own log.
    path = capsule_dir / SCORES_FILENAME
    return len(capsule_scores(capsule_dir)) == len(read_scores(path, capsule_member=True))


@sealed_export("capsule")
def export_eval_archive(
    capsule: str | Path,
    output: str | Path,
    *,
    skipped: dict[str, int] | None = None,
    notes: list[str] | None = None,
) -> bool:
    """Write *capsule* as a ``.eval`` archive; True when it is the original bytes.

    A capsule that preserved its source and has no score added or changed
    since gets that file back, byte for byte. Otherwise an archive is
    **synthesised from the scores and the import ledger**: every ledger sample
    is written, errored and unscored ones included, with the run status and
    sample totals of the source log. A capsule with no import is written from its
    own run (:func:`~novafabric.eval.inspect_interop.export_inspect_log`). Inputs,
    targets, messages and error text are not in it, and the header says so in its
    metadata. *notes*, when given, receives what a synthesised archive leaves out or
    does not know (empty for the original bytes); *skipped* receives per file how
    many of its lines could not be read.

    Raises:
        FileNotFoundError: *capsule* is not a directory.
        InspectLogError: the preserved source does not match its ledger.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(output)
    capsule_dir, out = Path(capsule), Path(output)
    if not capsule_dir.is_dir():
        raise FileNotFoundError(f"not a capsule directory: {capsule_dir}")
    ledger = _load_ledger(capsule_dir)
    if ledger.get("content_preserved") and _holds_only_imported_scores(
        capsule_dir, ledger.get("scores_sha256")
    ):
        try:
            blob = read_capsule_file(capsule_dir, EVAL_SOURCE_PATH)
        except FileNotFoundError as exc:
            raise InspectLogError(f"{EVAL_SOURCE_PATH} is missing") from exc
        if _sha256(blob) != ledger.get("source_sha256"):
            raise InspectLogError(f"{EVAL_SOURCE_PATH} does not match the import ledger")
        atomic_write_bytes(out, blob)
        return True
    blob, said = _synthesise(capsule_dir, ledger, skipped)
    atomic_write_bytes(out, blob)
    if notes is not None:
        notes.extend(said)
    return False


def _synthesised_samples(
    exported: list[dict[str, Any]], ledger: dict[str, Any]
) -> list[dict[str, Any]]:
    """Every sample the ledger names, then any scored subject it does not know."""
    if not ledger:
        return exported
    by_subject: dict[str, dict[str, Any]] = {}
    for sample in exported:
        first = next(iter(sample["scores"].values()))
        by_subject[first["metadata"]["dev.novafabric.subject"]] = sample

    samples: list[dict[str, Any]] = []
    for meta in ledger.get("samples", []):
        if not (isinstance(meta, dict) and {"subject", "id", "epoch"} <= meta.keys()):
            continue
        found = by_subject.pop(meta["subject"], None)
        entry: dict[str, Any] = {
            "id": meta["id"],
            "epoch": meta["epoch"],
            "input": "",
            "target": "",
            "scores": found["scores"] if found else {},
        }
        if meta.get("errored"):
            entry["error"] = {"message": _ERROR_NOT_COPIED, "traceback": "", "traceback_ansi": ""}
        samples.append(entry)
    return samples + list(by_subject.values())


def _synthesise(
    capsule_dir: Path, ledger: dict[str, Any], skipped: dict[str, int] | None
) -> tuple[bytes, list[str]]:
    """The archive, and what it leaves out or states without knowing."""
    log = export_inspect_log(capsule_dir, skipped=skipped)
    samples = _synthesised_samples(log["samples"], ledger)
    for sample in samples:
        if _unsafe_name(f"samples/{sample['id']}"):
            raise InspectLogError(f"sample id {sample['id']!r} cannot name a member")

    status = ledger.get("status") if ledger else log["status"]
    if status not in _RUN_STATUSES:
        status = "started"

    results = log["results"]
    # The source log's totals: samples it never wrote are not in the ledger.
    original = ledger.get("results")
    original = original if isinstance(original, dict) else {}
    completed = sum(1 for sample in samples if "error" not in sample)
    for key, counted in (("total_samples", len(samples)), ("completed_samples", completed)):
        value = original.get(key)
        results[key] = value if isinstance(value, int) else counted
    provenance = ledger.get("provenance") or {}
    spec = log["eval"]
    for key in ("task", "model"):
        spec[key] = provenance.get(key) or spec[key]
    spec["created"] = provenance.get("created") or spec["created"]
    spec["metadata"]["dev.novafabric.synthesised_from_scores"] = True
    # Here the errored samples are listed, so what is unlisted differs from the JSON log.
    said = [n for n in spec["metadata"][EXPORT_NOTES_KEY] if not n.endswith(_UNLISTED)]
    if (unlisted := results["total_samples"] - len(samples)) > 0:
        said.append(f"{unlisted} {_UNLISTED}")
    if ledger and (errored := sum(1 for sample in samples if "error" in sample)):
        said.append(f"the error text of {errored} errored sample(s) is not copied")
    spec["metadata"][EXPORT_NOTES_KEY] = said
    header = {
        "version": log["version"],
        "status": status,
        "eval": spec,
        "plan": log["plan"],
        "results": results,
        "stats": log["stats"],
        "error": log["error"],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(_HEADER, json.dumps(header))
        # A summary holds the error as a string; the sample holds the object.
        summaries = [
            {**x, "error": x["error"]["message"]} if "error" in x else x for x in samples
        ]
        zf.writestr("summaries.json", json.dumps(summaries))
        for sample in samples:
            name = f"samples/{sample['id']}_epoch_{sample['epoch']}.json"
            zf.writestr(name, json.dumps(sample))
    return buffer.getvalue(), said
