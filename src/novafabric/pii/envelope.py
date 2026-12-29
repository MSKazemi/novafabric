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
"""Per-subject PII envelope: AES-256-GCM under the subject's DEK (ADR-0314, experimental).

This is the write-time encryption step ADR-0069 §2 designed and never had: a PII span
retained in a capsule is replaced by an inline, versioned **envelope token** whose
ciphertext only the data subject's DEK (``$NOVAFABRIC_HOME/dek.db``) can open. Once
``nova pii erase <subject>`` destroys that DEK, the token can never be opened again and
readers render it as ``[erased]``.

Token grammar (``schemas/pii-envelope.schema.json``)::

    [NFPII:v1:<entity>:sha256:<subject-hmac>:<nonce>:<ciphertext>]

* ``entity`` — detection rule(s), ``[A-Z0-9_+]+`` (e.g. ``EMAIL``, ``EMAIL+PERSON``);
* ``sha256:<subject-hmac>`` — HMAC-SHA256(``NOVA_PII_PEPPER``, subject id), the same
  pseudonymous reference the redaction manifest and ``nova pii status`` use. The raw
  subject id is never written to a capsule;
* ``nonce`` — 12 random bytes, 24 lowercase hex characters, fresh per token;
* ``ciphertext`` — AES-256-GCM ciphertext with its 16-byte tag, lowercase hex in
  ``.``-separated groups of 16. The grouping is deliberate: the ADR-0009 secret
  scanner redacts bare 32/40-character alphanumeric runs and bare 64-character hex
  runs as API keys, and a residual pass rewriting part of a ciphertext would destroy
  it. A 16-character group can match none of those rules.

Associated data binds each token to where it was written — ``run_id``, ``field_path``
(the capsule-relative locator, e.g. ``model-calls.jsonl#L3 request.messages[0].content``),
the token's position among the envelopes in that value, the entity, and the raw subject
id — so a token copied to another field, run, position or subject fails to open
(:class:`EnvelopeIntegrityError`), exactly like a flipped ciphertext bit.

Never logs plaintext, keys or raw subject ids.
"""

from __future__ import annotations

import codecs
import hashlib
import hmac
import io
import json
import os
import re
from collections.abc import Callable, Collection, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field

from novafabric._capsule_fs import CapsuleFileTooLargeError, open_capsule_file
from novafabric._capsule_fs import read_capsule_file as _read_member
from novafabric._lines import MAX_JSONL_LINE_BYTES, split_lines
from novafabric._stored_record import StoredRecordError
from novafabric.pii.dek.store import DataSubjectDEK, DEKStore

ENVELOPE_VERSION = 1
ENVELOPE_ALG = "AES-256-GCM"
_AAD_DOMAIN = b"novafabric/pii-envelope/v1\n"
_NONCE_BYTES = 12
_GROUP = 16

#: Placeholders a reader renders instead of plaintext (see :func:`render_value`).
ERASED = "[erased]"
TAMPERED = "[tampered]"
LOCKED = "[encrypted]"

TOKEN_RE = re.compile(
    r"\[NFPII:v1:(?P<entity>[A-Z0-9_+]{1,64}):(?P<subject_ref>sha256:[0-9a-f]{64}):"
    r"(?P<nonce>[0-9a-f]{24}):(?P<ct>[0-9a-f]{1,16}(?:\.[0-9a-f]{1,16})*)\]"
)


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class PIIEnvelopeError(Exception):
    """Base error for PII envelope operations."""


class EnvelopeFormatError(PIIEnvelopeError):
    """The text is not a well-formed v1 envelope token."""


class EnvelopeIntegrityError(PIIEnvelopeError):
    """AES-GCM authentication failed: ciphertext, tag, nonce or associated data changed."""


class SubjectKeyErasedError(PIIEnvelopeError):
    """No DEK exists for the envelope's subject: it was erased (``nova pii erase``)."""


class SubjectKeyUnavailableError(PIIEnvelopeError):
    """The reader cannot resolve subjects: no DEK store, no ``NOVA_PII_PEPPER``, a damaged key."""


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


def subject_ref(pepper: bytes, subject_id: str) -> str:
    """``sha256:<hex>`` HMAC of *subject_id* — same form as the redaction manifest."""
    mac = hmac.new(pepper, subject_id.encode("utf-8"), hashlib.sha256)
    return "sha256:" + mac.hexdigest()


def subject_hash_prefix(subject_id: str) -> str:
    """First 12 hex chars of SHA-256(subject_id): the only subject form allowed in logs."""
    return hashlib.sha256(subject_id.encode("utf-8")).hexdigest()[:12]


class PIIEnvelope(BaseModel):
    """A typed, versioned per-subject ciphertext envelope (parsed form of a token)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1] = Field(default=1, description="Envelope format version")
    alg: Literal["AES-256-GCM"] = Field(default="AES-256-GCM", description="AEAD algorithm")
    entity_type: str = Field(..., pattern=r"^[A-Z0-9_+]{1,64}$")
    subject_ref: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")
    nonce: str = Field(..., pattern=r"^[0-9a-f]{24}$")
    ciphertext: str = Field(
        ..., pattern=r"^[0-9a-f]+$", description="Ciphertext || 16-byte tag, lowercase hex"
    )

    def to_token(self) -> str:
        """Serialise to the inline ``[NFPII:v1:...]`` token."""
        groups = [self.ciphertext[i : i + _GROUP] for i in range(0, len(self.ciphertext), _GROUP)]
        return (
            f"[NFPII:v1:{self.entity_type}:{self.subject_ref}:{self.nonce}:"
            f"{'.'.join(groups)}]"
        )

    @classmethod
    def from_token(cls, token: str) -> PIIEnvelope:
        """Parse one token; raise :class:`EnvelopeFormatError` if it is not one."""
        m = TOKEN_RE.fullmatch(token)
        if m is None:
            raise EnvelopeFormatError("not a v1 PII envelope token")
        return cls(
            entity_type=m["entity"],
            subject_ref=m["subject_ref"],
            nonce=m["nonce"],
            ciphertext=m["ct"].replace(".", ""),
        )


def build_aad(
    *, run_id: str, field_path: str, span_index: int, entity_type: str, subject_id: str
) -> bytes:
    """Canonical associated data binding an envelope to its place and subject."""
    body = json.dumps(
        {
            "entity_type": entity_type,
            "field_path": field_path,
            "run_id": run_id,
            "span_index": span_index,
            "subject_id": subject_id,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return _AAD_DOMAIN + body.encode("utf-8")


def _key(dek: DataSubjectDEK) -> bytes:
    key = bytes.fromhex(dek.dek_hex)
    if len(key) != 32:
        raise PIIEnvelopeError("DEK is not 32 bytes")
    return key


def seal_value(
    plaintext: str,
    *,
    dek: DataSubjectDEK,
    subject_ref_value: str,
    run_id: str,
    field_path: str,
    span_index: int,
    entity_type: str,
) -> PIIEnvelope:
    """Encrypt *plaintext* under the subject's DEK with a fresh random nonce."""
    nonce = os.urandom(_NONCE_BYTES)
    aad = build_aad(
        run_id=run_id,
        field_path=field_path,
        span_index=span_index,
        entity_type=entity_type,
        subject_id=dek.subject_id,
    )
    ct = AESGCM(_key(dek)).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return PIIEnvelope(
        entity_type=entity_type,
        subject_ref=subject_ref_value,
        nonce=nonce.hex(),
        ciphertext=ct.hex(),
    )


def open_value(
    envelope: PIIEnvelope,
    *,
    dek: DataSubjectDEK,
    run_id: str,
    field_path: str,
    span_index: int,
) -> str:
    """Decrypt *envelope*; raise :class:`EnvelopeIntegrityError` on any tampering."""
    aad = build_aad(
        run_id=run_id,
        field_path=field_path,
        span_index=span_index,
        entity_type=envelope.entity_type,
        subject_id=dek.subject_id,
    )
    try:
        pt = AESGCM(_key(dek)).decrypt(
            bytes.fromhex(envelope.nonce), bytes.fromhex(envelope.ciphertext), aad
        )
    except (InvalidTag, ValueError) as exc:
        raise EnvelopeIntegrityError("envelope failed authentication") from exc
    return pt.decode("utf-8")


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------


@dataclass
class EnvelopeKeyring:
    """Resolves an envelope's ``subject_ref`` to the subject's live DEK.

    An authorised reader holds both the DEK store and ``NOVA_PII_PEPPER``. Without
    either, every envelope stays sealed (:class:`SubjectKeyUnavailableError`). A
    subject absent from a present store has been erased (:class:`SubjectKeyErasedError`),
    unless the store holds a key that cannot be read: it may be that subject's.
    """

    dek_store: DEKStore | None
    pepper: bytes | None
    #: None is the key of a subject that has one, which cannot be read.
    _by_ref: dict[str, DataSubjectDEK | None] | None = field(default=None, repr=False)
    _damaged: int = field(default=0, repr=False)

    @classmethod
    def from_home(cls, home: Path, pepper: bytes | None = None) -> EnvelopeKeyring:
        """Keyring over ``<home>/dek.db``; never creates the store.

        *pepper* defaults to ``NOVA_PII_PEPPER``.
        """
        if pepper is None:
            raw = os.environ.get("NOVA_PII_PEPPER", "")
            pepper = raw.encode("utf-8") if raw else None
        db = home / "dek.db"
        store = DEKStore(db) if db.is_file() else None
        return cls(dek_store=store, pepper=pepper)

    def dek_for(self, ref: str) -> DataSubjectDEK:
        if self.pepper is None:
            raise SubjectKeyUnavailableError("NOVA_PII_PEPPER is not available")
        if self.dek_store is None:
            # ADR-0069: a lost dek.db leaves the same guarantee as an erased DEK.
            raise SubjectKeyErasedError("no DEK store: subject keys are gone")
        if self._by_ref is None:
            by_ref: dict[str, DataSubjectDEK | None] = {}
            subjects, self._damaged = self.dek_store.read_subjects()
            for record in subjects:
                own = subject_ref(self.pepper, record.subject_id)
                try:
                    found = self.dek_store.get_dek(record.subject_id)
                except StoredRecordError:
                    by_ref[own] = None
                    continue
                if found is not None:
                    by_ref[own] = found
            self._by_ref = by_ref
        dek = self._by_ref.get(ref)
        if dek is None:
            if ref in self._by_ref or self._damaged:
                # Not "erased": the key may be the one that cannot be read.
                raise SubjectKeyUnavailableError("a subject key in the DEK store cannot be read")
            raise SubjectKeyErasedError("no DEK for this subject: erased")
        return dek

    def open(
        self, env: PIIEnvelope, *, run_id: str, field_path: str, span_index: int
    ) -> str:
        """The text of *env*, with the key of its subject."""
        return open_value(
            env, dek=self.dek_for(env.subject_ref),
            run_id=run_id, field_path=field_path, span_index=span_index,
        )

    def forget(self) -> None:
        """Drop cached keys (e.g. after an erasure in the same process)."""
        self._by_ref = None

    def close(self) -> None:
        self.forget()
        if self.dek_store is not None:
            self.dek_store.close()


def render_value(
    text: str, *, keyring: EnvelopeKeyring | None, run_id: str, field_path: str
) -> str:
    """Replace every envelope token in *text* with its plaintext or a placeholder.

    ``[erased]`` (subject's DEK gone), ``[tampered]`` (authentication failed) or
    ``[encrypted]`` (this reader holds no key access). A malformed or tampered
    token never raises; it renders ``[tampered]``.

    Raises:
        sqlite3.Error: the keyring's DEK store could not be read (the key
            database locked past its timeout, or corrupt). Not caught here, so
            a key store that fails to open is never shown as ``[erased]``.
    """
    if "[NFPII:" not in text:
        return text
    index = 0

    def _one(m: re.Match[str]) -> str:
        nonlocal index
        span_index = index
        index += 1
        if keyring is None:
            return LOCKED
        try:
            env = PIIEnvelope.from_token(m.group(0))
            return keyring.open(
                env, run_id=run_id, field_path=field_path, span_index=span_index
            )
        except SubjectKeyErasedError:
            return ERASED
        except SubjectKeyUnavailableError:
            return LOCKED
        except (PIIEnvelopeError, ValueError):
            return TAMPERED

    return TOKEN_RE.sub(_one, text)


def _render_obj(obj: Any, path: str, ref: str, keyring: EnvelopeKeyring | None,
                run_id: str) -> Any:
    if isinstance(obj, str):
        locator = ref + (f" {path}" if path else "")
        return render_value(obj, keyring=keyring, run_id=run_id, field_path=locator)
    if isinstance(obj, dict):
        return {
            k: _render_obj(v, f"{path}.{k}" if path else str(k), ref, keyring, run_id)
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [_render_obj(v, f"{path}[{i}]", ref, keyring, run_id) for i, v in enumerate(obj)]
    return obj


_UTF16_SAMPLE_BYTES = 4096


def utf16_encoding(head: bytes, errors: str = "strict") -> str | None:
    """``utf-16-le``/``utf-16-be`` when *head*, a file's start, reads as UTF-16 text.

    Decided by a byte order mark, else by NULs in the high byte of most characters.
    The sample must also decode to printable text, so that arrays of small integers
    stay binary. The byte order is named, so a mark stays in the text and a rewrite
    keeps it. *errors* is for the sample's decoding; ``surrogatepass`` reads half a
    surrogate pair as one unprintable character.
    """
    sample = head[: _UTF16_SAMPLE_BYTES]
    half = len(sample) // 2
    if not half:
        return None
    if sample.startswith(codecs.BOM_UTF16_LE):
        encoding = "utf-16-le"
    elif sample.startswith(codecs.BOM_UTF16_BE):
        encoding = "utf-16-be"
    else:
        even, odd = sample[0 : 2 * half : 2].count(0), sample[1 : 2 * half : 2].count(0)
        if odd >= 0.7 * half and even <= 0.1 * half:
            encoding = "utf-16-le"
        elif even >= 0.7 * half and odd <= 0.1 * half:
            encoding = "utf-16-be"
        else:
            return None
    try:
        # Incremental: the sample may end inside a surrogate pair.
        text = codecs.getincrementaldecoder(encoding)(errors).decode(sample)
    except UnicodeDecodeError:
        return None
    printable = sum(c.isprintable() or c in "\t\r\n\ufeff" for c in text)
    return encoding if printable >= 0.95 * len(text) else None


def decode_text(data: bytes) -> tuple[str, str] | None:
    """``(text, encoding)`` for a text artifact, or ``None`` for a binary one.

    UTF-16 (see :func:`utf16_encoding`), then UTF-8; a file with no NUL byte that
    is not valid UTF-8 is read as
    Latin-1, which maps every byte to one character and back, so rewriting it
    keeps every byte outside a protected span. Such files were read as binary and
    skipped, leaving the subject in plaintext (review compliance-privacy-17).
    """
    utf16 = utf16_encoding(data)
    if utf16 is not None:
        try:
            # Not final: a stray trailing byte (or half a pair) does not make the
            # file binary. It is left out of the text; see ``utf16_tail``.
            return codecs.getincrementaldecoder(utf16)().decode(data), utf16
        except UnicodeDecodeError:
            pass  # not UTF-16 past the sample
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return data.decode("latin-1"), "latin-1"


def utf16_tail(data: bytes, text: str, encoding: str) -> bytes:
    """The bytes of *data* after *text* that a UTF-16 rewrite must keep."""
    return data[len(text.encode(encoding)) :] if encoding.startswith("utf-16") else b""


def read_capsule_file(
    capsule_dir: Path, rel: str, *, keyring: EnvelopeKeyring | None, run_id: str
) -> Any:
    """Return capsule file *rel* with every envelope rendered (see :func:`render_value`).

    JSONL → list of records, YAML → the parsed document, anything else → text. Uses
    the same walk and locators as the capture stage, so field paths line up.

    Raises:
        OSError: the file cannot be read.
        CapsuleEntryError: the file is a link or is not a regular file.
        UnicodeDecodeError: a JSONL or YAML file, or a file holding NUL bytes, is
            not valid UTF-8.
        yaml.YAMLError: a YAML file does not parse.
        sqlite3.Error: as for :func:`render_value`.
    """


    from novafabric import _bounded_yaml  # noqa: PLC0415
    from novafabric.masking._pipeline import _walk_mode

    data = _read_member(capsule_dir, rel, operation="rendering pseudonymised values")
    mode = _walk_mode(rel)
    if mode == "jsonl":
        records: list[Any] = []
        for lineno, line in enumerate(split_lines(data.decode("utf-8")), start=1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                records.append(
                    render_value(line, keyring=keyring, run_id=run_id,
                                 field_path=f"{rel}#L{lineno}")
                )
                continue
            records.append(_render_obj(obj, "", f"{rel}#L{lineno}", keyring, run_id))
        return records
    if mode == "yaml":
        return _render_obj(
            _bounded_yaml.safe_load(data.decode("utf-8")), "", rel, keyring, run_id
        )
    decoded = decode_text(data)
    text = decoded[0] if decoded is not None else data.decode("utf-8")
    out: list[str] = []
    for lineno, line in enumerate(split_lines(text, keepends=True), start=1):
        body = line.rstrip("\r\n")
        out.append(
            render_value(body, keyring=keyring, run_id=run_id, field_path=f"{rel}#L{lineno}")
            + line[len(body):]
        )
    return "".join(out)


# ---------------------------------------------------------------------------
# Whose text is it?
# ---------------------------------------------------------------------------


class CapsuleTextUnreadableError(PIIEnvelopeError):
    """A file of a capsule cannot be read, so it is not known whose text it holds."""

    def __init__(self, rel: str, why: str, *, over_limit: bool = False) -> None:
        super().__init__(f"{rel}: {why}")
        self.rel = rel
        self.why = why
        #: The file is longer than the probe holds (:data:`PROBE_MAX_BYTES`).
        self.over_limit = over_limit


#: The most of one file the probe holds: a line of a JSONL or text file, or a whole
#: YAML document. A longer one counts as unreadable.
PROBE_MAX_BYTES = MAX_JSONL_LINE_BYTES

#: Tokens of one reference in one file that no key opens, after which only the keys of the
#: subjects due for a shred are tried on the rest. It bounds the cost of an erased subject:
#: every key on every one of its tokens.
_TRIES = 16

class ProbeStopped(BaseException):
    """The ``check`` of :func:`subjects_opened` raised: ``error`` is what it raised.

    Not an ``Exception``, so that no handler takes it for a file that cannot be read.
    """

    def __init__(self, error: Exception) -> None:
        super().__init__(error)
        self.error = error


#: Enough of a file to tell a binary one.
_HEAD_BYTES = 64 * 1024


class _Probe(EnvelopeKeyring):
    """A keyring that tries every key on a token and notes whose key opens it.

    The pepper is no part of the associated data, so this also holds for a token whose
    ``subject_ref`` was made with another pepper. It renders nothing.
    """

    def __init__(
        self,
        keys: Sequence[DataSubjectDEK],
        due: Collection[str],
        check: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(dek_store=None, pepper=None)
        self.keys = keys
        self.check = check
        #: The keys of the due subjects not found yet: tried on every token.
        self.sought = [dek for dek in keys if dek.subject_id in due]
        self.opened: set[str] = set()
        #: References whose key is known: one reference names one subject.
        self.known: set[str] = set()
        #: Reference -> its tokens of the current file that no key opened.
        self.failed: dict[str, int] = {}

    def tick(self) -> None:
        """Let the caller stop the reading; asked at every line and every token."""
        if self.check is None:
            return
        try:
            self.check()
        except Exception as exc:
            raise ProbeStopped(exc) from exc

    def open(
        self, env: PIIEnvelope, *, run_id: str, field_path: str, span_index: int
    ) -> str:
        self.tick()
        ref = env.subject_ref
        if ref in self.known:
            return ""
        for dek in self.sought if self.failed.get(ref, 0) >= _TRIES else self.keys:
            try:
                open_value(
                    env, dek=dek, run_id=run_id, field_path=field_path, span_index=span_index
                )
            except (PIIEnvelopeError, ValueError):
                continue
            self.opened.add(dek.subject_id)
            self.known.add(ref)
            self.sought = [d for d in self.sought if d.subject_id != dek.subject_id]
            return ""
        self.failed[ref] = self.failed.get(ref, 0) + 1
        return ""


@contextmanager
def _naming(rel: str) -> Iterator[None]:
    """Say which file it was. The text of an error can quote the file, so it is left out."""
    try:
        yield
    except CapsuleTextUnreadableError:
        raise
    except CapsuleFileTooLargeError as exc:
        raise CapsuleTextUnreadableError(rel, "too large", over_limit=True) from exc
    except Exception as exc:
        raise CapsuleTextUnreadableError(rel, type(exc).__name__) from exc


def _protected_files(capsule_dir: Path) -> list[str]:
    """The files of *capsule_dir* that the capture stage walks and that are there.

    Raises:
        CapsuleTextUnreadableError: a folder of them cannot be listed, or is a link.
    """
    from novafabric.capture import secrets  # noqa: PLC0415

    fixed = [name for name, _ in (*secrets.SCAN_TARGETS, *secrets.ARTIFACT_SCAN_TARGETS)]
    found = [name for name in fixed if os.path.lexists(capsule_dir / name)]
    refused: list[Path] = []
    for targets in (secrets.iter_artifact_targets, secrets.iter_other_targets):
        for _path, ref, _kind in targets(capsule_dir, refused.append):
            if ref not in fixed:
                found.append(ref)
    refused += [
        capsule_dir / name
        for name, _ in secrets.ARTIFACT_SCAN_DIRS
        if os.path.islink(capsule_dir / name)
    ]
    if refused:
        raise CapsuleTextUnreadableError(refused[0].name, "a folder that cannot be listed")
    return found


def _manifest_run_id(capsule_dir: Path) -> str:
    """The ``run_id`` of the manifest; the folder name when no manifest gives one."""
    from novafabric import _bounded_yaml  # noqa: PLC0415

    for name in ("capsule.yaml", "capsule.json"):
        if os.path.lexists(capsule_dir / name):
            with _naming(name):
                data = _read_member(capsule_dir, name, operation=_PROBING)
                manifest = _bounded_yaml.safe_load(data.decode("utf-8"))
            if isinstance(manifest, dict) and isinstance(manifest.get("run_id"), str):
                return str(manifest["run_id"])
    return capsule_dir.name


_PROBING = "reading whose text a capsule holds"


def _probe_file(capsule_dir: Path, rel: str, probe: _Probe, run_id: str) -> None:
    """Try the keys on the values of one file, holding one line of it at a time."""
    from novafabric import _bounded_yaml  # noqa: PLC0415
    from novafabric.masking._pipeline import _walk_mode  # noqa: PLC0415

    mode = _walk_mode(rel)
    if mode == "yaml":
        data = _read_member(
            capsule_dir, rel, max_bytes=PROBE_MAX_BYTES, operation=_PROBING
        )
        parsed = _bounded_yaml.safe_load(data.decode("utf-8"))
        if not isinstance(parsed, str):  # one bare string is protected, and so read, as text
            _render_obj(parsed, "", rel, probe, run_id)
            return
    lineno = 0
    for line in _probe_lines(capsule_dir, rel, jsonl=mode == "jsonl"):
        probe.tick()
        lineno += 1
        locator = f"{rel}#L{lineno}"
        if mode == "jsonl" and line.strip():
            try:
                record = json.loads(line.strip())
            except json.JSONDecodeError:
                pass  # protected, and so read, as one text value
            else:
                _render_obj(record, "", locator, probe, run_id)
                continue
        render_value(line, keyring=probe, run_id=run_id, field_path=locator)


def _probe_lines(capsule_dir: Path, rel: str, *, jsonl: bool) -> Iterator[str]:
    """The lines of *rel* as the capture stage numbers them, without their ends.

    A binary text artifact has none: the stage wrote no token into it.

    Raises:
        CapsuleFileTooLargeError: a line is longer than :data:`PROBE_MAX_BYTES`.
    """
    with open_capsule_file(capsule_dir, rel, operation=_PROBING) as handle:
        utf16 = None if jsonl else utf16_encoding(handle.read(_HEAD_BYTES))
        handle.seek(0)
        # A token is ASCII, so any one-byte decoding finds it and counts lines alike.
        encoding = "utf-8" if jsonl else utf16 or "latin-1"
        text = io.TextIOWrapper(
            handle, encoding=encoding, errors="replace" if utf16 else "strict", newline="\n"
        )
        while chunk := text.readline(PROBE_MAX_BYTES + 1):
            if not jsonl and utf16 is None and "\x00" in chunk:
                return
            if len(chunk) - chunk.endswith("\n") > PROBE_MAX_BYTES:
                raise CapsuleFileTooLargeError(f"{rel} has a line over the read limit")
            # A lone "\r" ends a line too, and "\r\n" is never cut in two.
            yield from split_lines(chunk)


def subjects_opened(
    capsule_dir: Path,
    keys: Sequence[DataSubjectDEK],
    *,
    due: Collection[str],
    check: Callable[[], None] | None = None,
) -> set[str]:
    """The subjects of *keys* whose key opens a token in a file of *capsule_dir*.

    Walks the files and locators of the capture stage, a line at a time. Every token is
    tried with the keys of *due*; the other keys stop after ``_TRIES`` tokens of a
    reference in a file that none of them opens. *check* is called as the reading goes on,
    and stops it by raising.

    Raises:
        CapsuleTextUnreadableError: a file cannot be read, or is too large to, so it is
            not known whose text it holds.
        ProbeStopped: *check* raised, so nothing is known about the capsule.
    """
    probe = _Probe(keys, due, check)
    run_id = _manifest_run_id(capsule_dir)
    for rel in _protected_files(capsule_dir):
        probe.failed.clear()
        with _naming(rel):
            _probe_file(capsule_dir, rel, probe, run_id)
    return probe.opened
