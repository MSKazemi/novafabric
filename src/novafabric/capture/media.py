"""Multi-modal capture — content-addressed media on model calls (ADR-0125).

When a model call's messages carry inline media (base64 image/audio/video/
document blocks), the capture layer replaces the inline bytes with a
content-addressed **MediaPart** reference block (``the private design/spec/
multimodal-capture-v0.md``): the part records ``media_type``, a
``sha256:<hex>`` ``content_hash`` over the raw decoded bytes, ``byte_size``,
``redacted``, and an optional ``blob_ref`` into the capsule's existing
``outputs/`` content-addressed blob store.

Contract (ADR-0125 D1–D4):

- **Never inlined bytes on the record.** A recognized inline-base64 media part
  is always rewritten to a reference; the base64 payload never lands in
  ``model-calls.jsonl``.
- **Byte capture is opt-in** (ADR-0021 §4 privacy-by-default). By default only
  reference metadata is recorded (``blob_ref: null``); the bytes are hashed at
  the boundary and discarded. ``nova capture --capture-media`` (env
  ``NOVAFABRIC_CAPTURE_MEDIA=1``) enables byte storage.
- **Bounded.** A per-part size cap (default 10 MiB; ``NOVAFABRIC_MEDIA_MAX_BYTES``
  override) degrades an oversized part to reference-only — base64 above the cap
  is never inlined and never stored.
- **Dedup by hash.** Identical bytes across parts/messages/calls share one blob
  under ``outputs/<hex>.<ext>``.
- **Fail-open.** Any error in the media path leaves the part untouched and
  never blocks the captured workload.

An AWS Bedrock Converse block has no ``type`` (``{"image": {"format": …,
"source": {"bytes": …}}}``). It is rewritten to the same part, wherever Converse
puts one: in a message, in ``toolResult.content``, or as ``guardContent.image``.
What the block says beside its bytes (a document's ``name`` and ``context``) is
kept on the part.

Parts that reference media by URL (no inline bytes at the boundary) are left
untouched — NovaFabric never fetches content just to hash it (spec §Edge cases).

A stored blob is scanned for secrets like any other capsule file, so its reference
follows what the scan did (:func:`reconcile_masked_media`).
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Iterator, Mapping

from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleRequiredFileError,
    make_capsule_dir,
    read_required_capsule_file,
    read_required_capsule_member,
    remove_capsule_file,
    replace_capsule_file,
    sha256_required_capsule_file,
)
from novafabric._lines import parse_jsonl_text, split_lines

#: Opt-in gate for byte capture (ADR-0125 D2). Set by the orchestrator when
#: ``nova capture --capture-media`` is passed; read in the workload subprocess
#: where the hooks (and therefore the CapsuleWriter funnel) run.
MEDIA_CAPTURE_ENV = "NOVAFABRIC_CAPTURE_MEDIA"

#: Per-part size cap override (bytes). Bounded capture per ADR-0125 D4.
_log = logging.getLogger(__name__)
MEDIA_MAX_BYTES_ENV = "NOVAFABRIC_MEDIA_MAX_BYTES"

#: Default per-part cap: 10 MiB. Content above the cap is recorded
#: reference-only (hash + size, no bytes) — an allowed D4 outcome.
DEFAULT_MEDIA_MAX_BYTES = 10 * 1024 * 1024

#: Canonical MediaPart type domain (model-call-v1 ContentPart media kinds).
MEDIA_TYPES: tuple[str, ...] = ("image", "audio", "video", "document")

_ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}\Z")
_CONTENT_HASH_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")
#: A blob as :func:`_store_blob` names it: the hex digest of its bytes, and an extension.
_BLOB_REF_RE = re.compile(r"^outputs/([0-9a-f]{64})\.([a-z0-9]+)\Z")
_DATA_URL_RE = re.compile(r"^data:([a-z]+/[A-Za-z0-9.+-]+);base64,(.*)$", re.DOTALL)

#: media_type → blob filename extension (fallback: ``bin``).
_EXT_BY_MEDIA_TYPE: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/ogg": "ogg",
    "audio/flac": "flac",
    "video/mp4": "mp4",
    "video/webm": "webm",
    "application/pdf": "pdf",
}

#: OpenAI ``input_audio.format`` → IANA media type.
_AUDIO_FORMAT_MEDIA_TYPE: dict[str, str] = {
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "flac": "audio/flac",
    "ogg": "audio/ogg",
    "pcm16": "audio/L16",
}

#: Bedrock Converse block ``format`` → IANA media type, per block kind. A format
#: not listed here is still externalised, as ``application/octet-stream``.
_CONVERSE_MEDIA_TYPES: dict[str, dict[str, str]] = {
    "image": {
        "png": "image/png", "jpeg": "image/jpeg", "gif": "image/gif", "webp": "image/webp",
    },
    "document": {
        "pdf": "application/pdf", "csv": "text/csv", "html": "text/html",
        "txt": "text/plain", "md": "text/markdown", "doc": "application/msword",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "xls": "application/vnd.ms-excel",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    },
    "video": {
        "mkv": "video/x-matroska", "mov": "video/quicktime", "mp4": "video/mp4",
        "webm": "video/webm", "flv": "video/x-flv", "mpeg": "video/mpeg",
        "mpg": "video/mpeg", "wmv": "video/x-ms-wmv", "three_gp": "video/3gpp",
    },
    "audio": {
        "mp3": "audio/mpeg", "mpeg": "audio/mpeg", "mpga": "audio/mpeg", "opus": "audio/opus",
        "wav": "audio/wav", "aac": "audio/aac", "x-aac": "audio/aac", "flac": "audio/flac",
        "mp4": "audio/mp4", "m4a": "audio/mp4", "ogg": "audio/ogg", "webm": "audio/webm",
        "mkv": "audio/x-matroska", "mka": "audio/x-matroska", "pcm": "audio/L16",
    },
}

_MEDIA_TYPE_RE = re.compile(r"^[a-z]+/[A-Za-z0-9.+-]+\Z")


def media_capture_enabled() -> bool:
    """True when byte capture is opted in via ``NOVAFABRIC_CAPTURE_MEDIA=1``, as the
    variable read when the run started."""
    from novafabric.capture.run_settings import run_settings

    return run_settings().media


def media_max_bytes() -> int:
    """Per-part size cap in bytes (bounded capture, ADR-0125 D4)."""
    raw = os.environ.get(MEDIA_MAX_BYTES_ENV)
    if raw is not None:
        try:
            value = int(raw)
            if value >= 0:
                return value
        except ValueError:
            pass
        _log.warning(
            "capture: %s is not a whole number of bytes; the default cap of %d bytes "
            "applies, which may keep larger media than intended",
            MEDIA_MAX_BYTES_ENV,
            DEFAULT_MEDIA_MAX_BYTES,
        )
    return DEFAULT_MEDIA_MAX_BYTES


def blob_ext_for(media_type: str) -> str:
    """Blob filename extension for an IANA media type (fallback ``bin``)."""
    return _EXT_BY_MEDIA_TYPE.get(media_type, "bin")


def _b64decode(data: str) -> bytes | None:
    """Strictly decode base64; ``None`` when the payload is not valid base64."""
    try:
        return base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        return None


def _extract_inline_media(part: dict[str, Any]) -> tuple[str, str, bytes] | None:
    """Return ``(type, media_type, raw_bytes)`` for a recognized inline part.

    Recognized shapes (all carry the bytes inline as base64):

    - Anthropic / canonical model-call-v1: ``{"type": "image|audio|video|
      document", "source": {"type"|"kind": "base64"|"inline", "media_type": …,
      "data": …}}``
    - OpenAI vision: ``{"type": "image_url", "image_url": {"url": "data:…"}}``
      (or ``"image_url"`` as a bare data-URL string), and the Responses API
      ``{"type": "input_image", "image_url": "data:…"}``
    - OpenAI audio-in: ``{"type": "input_audio", "input_audio":
      {"data": …, "format": "wav"|"mp3"|…}}``

    URL-referenced parts (no inline bytes) return ``None`` — never fetched.
    """
    ptype = part.get("type")

    if ptype in MEDIA_TYPES:
        source = part.get("source")
        if isinstance(source, dict) and isinstance(source.get("data"), str):
            kind = source.get("type") or source.get("kind")
            media_type = source.get("media_type")
            if kind in ("base64", "inline") and isinstance(media_type, str):
                if _MEDIA_TYPE_RE.match(media_type):
                    raw = _b64decode(source["data"])
                    if raw is not None:
                        return str(ptype), media_type, raw
        return None

    if ptype in ("image_url", "input_image"):  # input_image: Responses API
        image_url = part.get("image_url")
        url = image_url.get("url") if isinstance(image_url, dict) else image_url
        if isinstance(url, str):
            match = _DATA_URL_RE.match(url)
            if match is not None:
                raw = _b64decode(match.group(2))
                if raw is not None:
                    return "image", match.group(1), raw
        return None

    if ptype == "input_audio":
        input_audio = part.get("input_audio")
        if isinstance(input_audio, dict) and isinstance(input_audio.get("data"), str):
            media_type = _AUDIO_FORMAT_MEDIA_TYPE.get(str(input_audio.get("format")))
            if media_type is not None:
                raw = _b64decode(input_audio["data"])
                if raw is not None:
                    return "audio", media_type, raw
        return None

    return None


def _extract_converse_media(
    part: dict[str, Any],
) -> tuple[str, str, bytes, dict[str, Any]] | None:
    """``(kind, media_type, raw_bytes, beside)`` for an inline Converse media block.

    A Converse block has exactly one member, named by the kind. *beside* is what
    that member holds other than ``format`` and ``source``. ``None`` for a source
    that is not inline ``bytes`` (``s3Location``, a document's ``text``).
    """
    if len(part) != 1:
        return None
    ((kind, block),) = part.items()
    if kind not in MEDIA_TYPES or not isinstance(block, dict):
        return None
    source = block.get("source")
    data = source.get("bytes") if isinstance(source, dict) else None
    if isinstance(data, str):
        raw = _b64decode(data)
    else:
        raw = bytes(data) if isinstance(data, (bytes, bytearray)) else None
    if raw is None:
        return None
    media_type = _CONVERSE_MEDIA_TYPES[kind].get(
        str(block.get("format")), "application/octet-stream"
    )
    beside = {k: v for k, v in block.items() if k not in ("format", "source")}
    return kind, media_type, raw, beside


def _store_blob(
    capsule_dir: Path, hex_digest: str, raw: bytes, media_type: str
) -> str | None:
    """Write *raw* content-addressed under ``outputs/`` (dedup; atomic, durable).

    Written through :func:`~novafabric._capsule_fs.replace_capsule_file`: no link
    in the capsule is followed, and the blob is fsynced and its directory too.
    Returns the ``outputs/<hex>.<ext>`` blob ref, or ``None`` when storage
    fails, including a linked ``outputs/`` (the part degrades to reference-only
    — capture never blocks).
    """
    rel = f"outputs/{hex_digest}.{blob_ext_for(media_type)}"
    try:
        make_capsule_dir(capsule_dir, "outputs", operation="media capture")
        if (capsule_dir / rel).is_file():
            return rel  # dedup: identical bytes already stored once
        replace_capsule_file(capsule_dir, rel, raw, operation="media capture")
        return rel
    except (OSError, CapsuleEntryError):
        return None


def _media_reference_part(
    kind: str,
    media_type: str,
    raw: bytes,
    capsule_dir: Path,
    capture_bytes: bool,
) -> dict[str, Any]:
    """Build the normalized ContentPart carrying a MediaPart reference block."""
    hex_digest = hashlib.sha256(raw).hexdigest()
    blob_ref: str | None = None
    if capture_bytes and len(raw) <= media_max_bytes():
        blob_ref = _store_blob(capsule_dir, hex_digest, raw, media_type)
    return {
        "type": kind,
        "media": {
            "type": kind,
            "media_type": media_type,
            "content_hash": f"sha256:{hex_digest}",
            "byte_size": len(raw),
            "redacted": False,
            "blob_ref": blob_ref,
            "source_hint": {"kind": "inline"},
        },
    }


def _rewrite_part(
    part: dict[str, Any], capsule_dir: Path, capture_bytes: bool
) -> dict[str, Any] | None:
    """*part* with its inline media as references; ``None`` when it holds none."""
    found = _extract_inline_media(part)
    if found is not None:
        return _media_reference_part(*found, capsule_dir, capture_bytes)
    converse = _extract_converse_media(part)
    if converse is not None:
        kind, media_type, raw, beside = converse
        reference = _media_reference_part(kind, media_type, raw, capsule_dir, capture_bytes)
        return {**beside, **reference}
    result = part.get("toolResult")
    if isinstance(result, dict):
        content = _process_content(result.get("content"), capsule_dir, capture_bytes)
        if content is None:
            return None
        return {**part, "toolResult": {**result, "content": content}}
    guard = part.get("guardContent")
    if isinstance(guard, dict) and isinstance(guard.get("image"), dict):
        image = _rewrite_part({"image": guard["image"]}, capsule_dir, capture_bytes)
        return None if image is None else {**part, "guardContent": image}
    return None


def _process_content(
    content: Any, capsule_dir: Path, capture_bytes: bool
) -> list[Any] | None:
    """Rewrite inline media parts in a message content list.

    Returns a new list when at least one part was rewritten; ``None`` when
    nothing changed (so absent media leaves the record byte-identical).
    Never mutates the input (parts may be caller-owned SDK kwargs).
    """
    if not isinstance(content, list):
        return None
    changed = False
    out: list[Any] = []
    for part in content:
        if isinstance(part, dict):
            try:
                rewritten = _rewrite_part(part, capsule_dir, capture_bytes)
            except Exception:  # noqa: BLE001 — fail-open: leave the part untouched
                rewritten = None
            if rewritten is not None:
                part = rewritten
                changed = True
        out.append(part)
    return out if changed else None


def _process_messages(
    messages: Any, capsule_dir: Path, capture_bytes: bool
) -> list[Any] | None:
    """Rewrite inline media across a message list; ``None`` when unchanged."""
    if not isinstance(messages, list):
        return None
    changed = False
    out: list[Any] = []
    for message in messages:
        if isinstance(message, dict):
            new_content = _process_content(
                message.get("content"), capsule_dir, capture_bytes
            )
            if new_content is not None:
                message = {**message, "content": new_content}
                changed = True
        out.append(message)
    return out if changed else None


def annotate_model_call_media(
    record: dict[str, Any],
    capsule_dir: Path,
    capture_bytes: bool | None = None,
) -> None:
    """Rewrite inline media in a model-call record to MediaPart references.

    Walks ``gen_ai.request.messages`` and ``gen_ai.response.choices[].message``.
    *capture_bytes* defaults to the ``NOVAFABRIC_CAPTURE_MEDIA`` opt-in.
    A record with no inline media is left **byte-identical**. Never raises
    into the workload (per-part fail-open; the caller additionally guards).
    """
    if capture_bytes is None:
        capture_bytes = media_capture_enabled()

    new_messages = _process_messages(
        record.get("gen_ai.request.messages"), capsule_dir, capture_bytes
    )
    if new_messages is not None:
        record["gen_ai.request.messages"] = new_messages

    choices = record.get("gen_ai.response.choices")
    if isinstance(choices, list):
        for i, choice in enumerate(choices):
            if not isinstance(choice, dict):
                continue
            message = choice.get("message")
            if not isinstance(message, dict):
                continue
            new_content = _process_content(
                message.get("content"), capsule_dir, capture_bytes
            )
            if new_content is not None:
                choices[i] = {
                    **choice,
                    "message": {**message, "content": new_content},
                }


def _iter_content_media(content: Any) -> Iterator[dict[str, Any]]:
    """Yield the MediaPart blocks of one message content, in order, including those
    under a Converse ``toolResult.content`` or ``guardContent``."""
    pending = list(reversed(content)) if isinstance(content, list) else []
    while pending:  # a stack, not recursion: a capsule's nesting is untrusted
        part = pending.pop()
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("media"), dict):
            yield part["media"]
            continue
        result = part.get("toolResult")
        nested = result.get("content") if isinstance(result, dict) else None
        if isinstance(nested, list):
            pending.extend(reversed(nested))
        pending.append(part.get("guardContent"))


def iter_message_media(messages: Any) -> Iterator[dict[str, Any]]:
    """Yield the MediaPart blocks of a message list."""
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict):
                yield from _iter_content_media(message.get("content"))


def _iter_record_media(record: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield every MediaPart block embedded in one model-call record."""
    yield from iter_message_media(record.get("gen_ai.request.messages"))
    choices = record.get("gen_ai.response.choices")
    if isinstance(choices, list):
        for choice in choices:
            if isinstance(choice, dict):
                yield from iter_message_media([choice.get("message")])


def converse_comparison_form(messages: Any) -> Any:
    """Bedrock Converse *messages* as they are compared: media by its content.

    Inline bytes (a request just sent, or a capture made before Converse media was
    externalised) become the reference capture records, and ``blob_ref`` -- which
    says only whether the bytes were stored -- is cleared. Nothing is written, and
    *messages* is not modified.
    """
    rewritten = _process_messages(messages, Path(), False)  # no bytes, so no directory
    messages = messages if rewritten is None else rewritten
    if next(iter_message_media(messages), None) is None:
        return messages
    out = copy.deepcopy(messages)
    for media in iter_message_media(out):
        media["blob_ref"] = None
    return out


def compared_request_messages(record: dict[str, Any]) -> Any:
    """``gen_ai.request.messages`` of *record* as ``nova diff`` compares them."""
    messages = record.get("gen_ai.request.messages")
    if record.get("gen_ai.system") == "aws.bedrock":
        return converse_comparison_form(messages)
    return messages


def iter_media_parts(capsule_dir: Path) -> Iterator[tuple[str | None, dict[str, Any]]]:
    """Yield ``(model_call_id, media_block)`` for every MediaPart in a capsule.

    Read surface over ``model-calls.jsonl``; tolerant of malformed lines
    (skipped — this is a reader, not a validator). The stream is never read
    through a link and never blocks on a FIFO: one that is present but
    unusable raises :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`.
    """
    text = read_required_capsule_member(
        capsule_dir / "model-calls.jsonl", operation="reading media parts"
    )
    if text is None:
        return
    for _, record in parse_jsonl_text(text)[0]:
        call_id = record.get("model_call_id")
        call_id = call_id if isinstance(call_id, str) else None
        for media in _iter_record_media(record):
            yield call_id, media


def _recorded_size(media: dict[str, Any]) -> int:
    """``byte_size`` of a stored media block; ``0`` for one that is no size (a capsule
    is untrusted input, and ``nova validate`` reports the block)."""
    size = media.get("byte_size")
    return size if type(size) is int and size >= 0 else 0


def collect_media_artifacts(capsule_dir: Path) -> list[dict[str, Any]]:
    """Manifest ``Artifact`` entries for every stored media blob (deduped).

    Listing the blob's ``content_hash`` in the sealed capsule manifest makes
    the blob part of the NovaSeal signing scope: post-hoc blob tampering is
    detectable against the sealed hash (``nova validate`` recomputes it).
    """
    artifacts: list[dict[str, Any]] = []
    seen: set[str] = set()
    for call_id, media in iter_media_parts(capsule_dir):
        blob_ref = media.get("blob_ref")
        content_hash = media.get("content_hash")
        if not isinstance(blob_ref, str) or not isinstance(content_hash, str):
            continue
        if not _CONTENT_HASH_RE.match(content_hash) or content_hash in seen:
            continue
        seen.add(content_hash)
        artifacts.append({
            "name": f"{media.get('type', 'media')}-{content_hash[7:19]}",
            "path": blob_ref,
            "content_hash": content_hash,
            "size_bytes": _recorded_size(media),
            "media_type": str(media.get("media_type", "application/octet-stream")),
            "produced_by_call": (
                call_id if call_id and _ULID_RE.match(call_id) else None
            ),
        })
    return artifacts


def verify_media_blobs(capsule_dir: Path) -> list[str]:
    """Integrity-check every MediaPart in a capsule (used by ``nova validate``).

    Checks, per media block: schema validity against the graduated
    ``media-part.schema.json``; blob existence when ``blob_ref`` is set; and a
    recomputed sha256 of the stored bytes against the recorded
    ``content_hash`` — a mismatch is an integrity error (same rule as any
    Artifact; spec §Edge cases "Corrupt or truncated capture").
    """
    errors: list[str] = []
    validator = _media_part_validator()
    for call_id, media in iter_media_parts(capsule_dir):
        where = f"model-calls.jsonl (model_call_id={call_id or '?'})"
        for err in validator.iter_errors(media):
            errors.append(f"{where}: media: {err.message}")
        blob_ref = media.get("blob_ref")
        if not isinstance(blob_ref, str):
            continue
        # blob_ref comes from the capsule: opened inside it only, never through
        # a link and never a FIFO (a present-but-unusable blob is an error).
        try:
            # Hashed in pieces: the size of a received capsule's blob is not ours to trust.
            digest = sha256_required_capsule_file(
                capsule_dir, blob_ref, operation="media integrity check"
            )
        except CapsuleRequiredFileError as exc:
            errors.append(f"{where}: unusable media blob: {blob_ref} ({exc.reason})")
            continue
        if digest is None:
            errors.append(f"{where}: missing media blob: {blob_ref}")
            continue
        recorded = media.get("content_hash")
        actual = "sha256:" + digest
        if recorded != actual:
            errors.append(
                f"{where}: media blob integrity error: {blob_ref} "
                f"recorded {recorded} != stored {actual}"
            )
    return errors


def _masked_blobs(
    capsule_dir: Path, records: list[dict[str, Any]], proof: Mapping[str, Any]
) -> dict[str, bytes | None]:
    """``blob_ref`` -> what is left of each stored blob masking changed (``None``: nothing).

    Only a blob the scan read exactly as recorded, per the redaction proof's
    ``hash_before_redaction``: one that differed already is not repaired, so it
    stays an integrity error.
    """
    read_as = {
        str(t.get("ref")): t.get("hash_before_redaction")
        for t in proof.get("targets", [])
        if isinstance(t, dict)
    }
    changed: dict[str, bytes | None] = {}
    for record in records:
        for media in _iter_record_media(record):
            ref, recorded = media.get("blob_ref"), media.get("content_hash")
            if not isinstance(ref, str):
                continue
            named = _BLOB_REF_RE.match(ref)
            if named is None or recorded != f"sha256:{named[1]}" or read_as.get(ref) != recorded:
                continue
            try:
                data = read_required_capsule_file(
                    capsule_dir, ref, operation="media masking"
                )
            except CapsuleRequiredFileError:
                continue  # left as recorded: ``nova validate`` reports it
            if data is None or hashlib.sha256(data).hexdigest() != named[1]:
                changed[ref] = data
    return changed


def _model_call_lines(capsule_dir: Path) -> list[tuple[str, dict[str, Any] | None]]:
    """``(line, record)`` for every line of ``model-calls.jsonl``, endings kept."""
    text = read_required_capsule_member(
        capsule_dir / "model-calls.jsonl", operation="media masking",
        errors="surrogateescape",
    )
    lines: list[tuple[str, dict[str, Any] | None]] = []
    for line in split_lines(text or "", keepends=True):
        parsed = parse_jsonl_text(line)[0]
        lines.append((line, parsed[0][1] if parsed else None))
    return lines


def masked_media_refs(capsule_dir: Path, proof: Mapping[str, Any]) -> list[str]:
    """The stored blobs that masking rewrote and that are still in the capsule."""
    records = [r for _, r in _model_call_lines(capsule_dir) if r is not None]
    changed = _masked_blobs(capsule_dir, records, proof)
    return [ref for ref, data in changed.items() if data is not None]


def reconcile_masked_media(capsule_dir: Path, proof: Mapping[str, Any]) -> list[str]:
    """Make each media reference agree with the blob masking left; return the old refs.

    A rewritten blob is moved to the name of its new bytes, and every part that
    referenced it takes the new ``content_hash``, ``byte_size`` and ``blob_ref``.
    A dropped blob leaves a reference without bytes (``blob_ref: null``) that
    keeps the hash and size of what the model saw. Both are ``redacted: true``.
    Call it after the secret scan and the maskers, before the manifest lists the
    blobs (:func:`collect_media_artifacts`).
    """
    lines = _model_call_lines(capsule_dir)
    records = [r for _, r in lines if r is not None]
    changed = _masked_blobs(capsule_dir, records, proof)
    if not changed:
        return []

    moved: dict[str, str] = {}
    for ref, data in changed.items():
        if data is not None:
            moved[ref] = f"outputs/{hashlib.sha256(data).hexdigest()}{Path(ref).suffix}"
            # The new name first: a stop here leaves the old reference reportable.
            replace_capsule_file(capsule_dir, moved[ref], data, operation="media masking")

    out: list[str] = []
    for line, record in lines:
        parts = [] if record is None else [
            m
            for m in _iter_record_media(record)
            if isinstance(m.get("blob_ref"), str) and m["blob_ref"] in changed
        ]
        if not parts:
            out.append(line)
            continue
        for media in parts:
            old = media["blob_ref"]
            data = changed[old]
            media["redacted"] = True
            media["blob_ref"] = moved.get(old)
            if data is not None:
                media["content_hash"] = f"sha256:{hashlib.sha256(data).hexdigest()}"
                media["byte_size"] = len(data)
        out.append(json.dumps(record) + line[len(line.rstrip("\r\n")):])
    replace_capsule_file(
        capsule_dir, "model-calls.jsonl",
        "".join(out).encode("utf-8", errors="surrogateescape"),
        operation="media masking",
    )

    for ref, data in changed.items():
        if data is not None and ref not in moved.values():
            remove_capsule_file(capsule_dir, ref, operation="media masking")
    return list(changed)


def _media_part_validator() -> Any:
    """Draft 2020-12 validator over the packaged ``media-part.schema.json``.

    Offline like every validator in the package: no ``$ref`` is ever retrieved.
    """
    import jsonschema  # type: ignore[import-untyped]

    from novafabric._jsonschema_offline import offline_validator

    schema_path = (
        Path(__file__).parents[1] / "schemas" / "media-part.schema.json"
    )
    schema = json.loads(schema_path.read_text())
    return offline_validator(schema, format_checker=jsonschema.FormatChecker())
