from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from novafabric import __version__ as NF_VERSION
from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleLinkError,
    CapsuleSpecialFileError,
    check_capsule_root_pins,
    copy_capsule_tree,
    find_capsule_links,
    read_capsule_file,
    refuse_capsule_links,
    resolve_capsule_root,
)
from novafabric._capsule_incomplete import holds_unredacted_streams
from novafabric._decode_error import without_document
from novafabric._hashutil import sha256_file_prefixed, sha256_prefixed
from novafabric._safe_path import (
    UnsafePathSegmentError,
    fsync_dir,
    replacing_file,
    require_path_segment,
)
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.capture._ulid import new_ulid
from novafabric.evidence.admissibility import Custodian, admissibility_block
from novafabric.evidence.intoto import dsse_sign, make_intoto_statement
from novafabric.evidence.merkle import capsule_merkle_root, capsule_root
from novafabric.evidence.selection import (
    SELECTION_FILENAME,
    BundleSelection,
    declare_selection,
    readme_section,
)
from novafabric.evidence.signing import LocalSigner
from novafabric.kg.capsule_ingest import recorded_run_id
from novafabric.policy import (
    PolicyDeniedError,
    PolicyInput,
    PolicyResource,
    PolicySubject,
    deployment_environment_from_capsule,
    get_policy_engine,
)

REQUIRED_CAPSULE_FILES = (
    "capsule.yaml",
    "env.lock",
    "redaction-proof.json",
    "trace.jsonl",
    "model-calls.jsonl",
    "tool-calls.jsonl",
    "assets.jsonl",
)
REQUIRED_CAPSULE_DIRS = ("inputs", "outputs")

PREDICATE_RUN = "https://novafabric.io/runcapsule/v0"
PREDICATE_REDACTION = "https://novafabric.io/redaction-proof/v0"
PREDICATE_LINEAGE = "https://novafabric.io/lineage/v0"
PREDICATE_ENERGY = "https://novafabric.io/energy-receipts/v0"
#: ADR-0011 Amendment 7 (review r8): one statement signing every member's digest.
PREDICATE_BUNDLE_MEMBERS = "https://novafabric.io/evidence-bundle-members/v0"

#: The members statement and its two companion files. They are the only members the
#: statement cannot cover (it cannot sign its own envelope or signature); the
#: verifier finds them at exactly these paths, never via the unsigned manifest.
MEMBERS_ENVELOPE = "attestations/bundle.intoto.json"
MEMBERS_SIGNATURE = "signatures/bundle.sig"
MEMBERS_CERTIFICATE = "signatures/bundle.cert"
MEMBERS_STATEMENT_FILES = frozenset({MEMBERS_ENVELOPE, MEMBERS_SIGNATURE, MEMBERS_CERTIFICATE})

VERIFIER_INSTRUCTIONS = (
    "Verification recipe (no NovaFabric required):\n"
    "  1. Recompute manifest_hash: drop the field, canonicalize the rest as\n"
    "     sorted-key JSON with no whitespace, sha256 it, prefix with 'sha256:'.\n"
    "     Canonical JSON here and in step 6 is ASCII: a character outside ASCII,\n"
    "     and DEL, is written as \\uXXXX with lower-case hex (a surrogate pair above\n"
    "     U+FFFF), as Python's json.dumps does by default and `jq -a` does.\n"
    "  2. For each artifact in `artifacts[]`, recompute sha256 of the file at\n"
    "     `path` inside the bundle and compare to `sha256`.\n"
    "  3. For each DSSE envelope in `attestations[]`, decode its payload, build\n"
    "     PAE = 'DSSEv1 LEN(type) SP type SP LEN(payload) SP payload', verify\n"
    "     using the public key in the matching `signatures[*].certificate_path`.\n"
    "     Those keys come from the bundle. To check who signed, compare EVERY one\n"
    "     with a key you obtained outside the bundle: one matching certificate says\n"
    "     nothing about the other envelopes, which can be re-signed with any key.\n"
    "  4. Check each statement's subject digest. It must equal its attestation's\n"
    "     `subject_hashes`, and the digest of what its predicateType covers:\n"
    "     - runcapsule/v0: `subject.capsule_hash`, which step 5 recomputes;\n"
    "     - redaction-proof/v0: `chain_hash` in run-capsule/redaction-proof.json\n"
    "       (absent when the run statement's `redaction_check` says it was skipped);\n"
    "     - lineage/v0: sha256 of lineage-subgraph/edges.jsonl;\n"
    "     - energy-receipts/v0 (present only when the run recorded energy):\n"
    "       sha256 of run-capsule/energy-receipts.jsonl.\n"
    "     In a capsule-set bundle `subject` is a list, and each run's files sit\n"
    "     under run-capsule/<run_id>/ and lineage-subgraph/<run_id>/.\n"
    "     Files the capsule's seal does not cover are not under run-capsule/; the\n"
    "     run statement lists them under `not_covered_by_seal`. One listed with a\n"
    "     `bundle_path` is carried there, outside the seal: derived/<path>, or\n"
    "     derived/<run_id>/<path> in a set, with the listed sha256. The others are\n"
    "     not in the bundle, and derived/ holds no other file.\n"
    "  5. Recompute the capsule root from the files under `run-capsule/`\n"
    "     (manifest.json is not signed). Order files by path components; leaf = sha256(0x02 ||\n"
    "     len(path) as 4-byte big-endian || path || sha256(content)); node =\n"
    "     sha256(0x01 || left || right), splitting at the largest power of two\n"
    "     below the count (RFC 6962). Bundles exported before v0.106.0 use\n"
    "     leaf = sha256(0x00 || content).\n"
    "  6. attestations/bundle.intoto.json (evidence-bundle-members/v0) signs\n"
    "     `members`: the sha256 of every file except manifest.json and its own\n"
    "     three files (it, signatures/bundle.sig, signatures/bundle.cert). Every\n"
    "     other file must be listed with that digest, and every listed file must\n"
    "     be present. `manifest_core_sha256` is step 1's hash computed after also\n"
    "     removing this statement's entries from artifacts[], attestations[] and\n"
    "     signatures[]. If the run statement's predicate names this statement in\n"
    "     `members_statement`, it must be present. Bundles exported before this\n"
    "     statement existed carry neither: only steps 3-5 cover their files.\n"
    "A successful check shows the files match what those keys signed, not who holds them.\n"
)


#: Post-seal files an opt-in export may carry under ``derived/``, by exact capsule-relative
#: name. Everything else added after sealing stays out and listed, as before.
CARRIED_ALLOWLIST: frozenset[str] = frozenset({
    "c2pa-manifest.json",
    "aibom.json",
    "system-card.intoto.json",
})
#: Why a carried file is listed: it is in the bundle but the seal does not cover it.
CARRIED_REASON = "added after sealing; carried, not covered by the seal"
#: The most a carried file may hold; a larger one cannot be scanned, so it is refused.
_CARRIED_SCAN_LIMIT = 16 * 1024 * 1024
#: How many layers of JSON held in a string (or a DSSE payload) are opened.
_CARRIED_JSON_DEPTH = 4
#: The start of an in-toto digest: a bare 64-hex content address, which the shape-only key
#: rules would read as a key. Written with its algorithm it is not one.
_INTOTO_DIGEST = re.compile(r'("sha256"\s*:\s*")(?=[0-9a-f]{64}")')
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")
#: What may stand before, between and after the JSON documents held in one string.
_BETWEEN_DOCUMENTS = re.compile("[ \t\r\n\ufeff]*")


def seal_notes_of(
    run_predicate: Mapping[str, Any], *, quote_free_text: bool = True
) -> list[str]:
    """What a run statement records its capsule's seal not to cover, one line each.

    *quote_free_text* False is for a caller that returns no text of the statement's
    author: a run id that is not id-shaped and a file name not in the form of a name
    are withheld, and so is any other value NovaFabric does not itself write there.
    """
    from novafabric.trust.novaseal._quoted import shown_id, shown_name  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        PRE_DIGEST_SEAL_NOTE,
        PROOF_NOT_COVERED_REASON,
        SKIPPED_UNSAFE,
    )

    def name(value: object) -> str:
        return str(value) if quote_free_text else shown_name(value)

    def own(value: object, written: str) -> str:
        return str(value) if quote_free_text or value == written else "(withheld)"

    notes: list[str] = []
    run_id = run_predicate.get("run_id")
    run_id = str(run_id) if quote_free_text else shown_id(run_id)
    check = run_predicate.get("redaction_check")
    if isinstance(check, dict):
        notes.append(
            f"run {run_id}: {own(check.get('check'), 'LLM02')} "
            f"{own(check.get('result'), SKIPPED_UNSAFE)}: "
            f"{own(check.get('reason'), PROOF_NOT_COVERED_REASON)}"
        )
    excluded = run_predicate.get("not_covered_by_seal")
    if isinstance(excluded, list) and excluded:
        from novafabric.trust.novaseal.capsule_verify import named_files  # noqa: PLC0415

        items = [item for item in excluded if isinstance(item, dict)]
        carried = [name(i.get("path")) for i in items if "bundle_path" in i]
        left_out = [name(i.get("path")) for i in items if "bundle_path" not in i]
        if carried:
            notes.append(
                f"run {run_id}: carried, not covered by the seal {named_files(carried)}"
            )
        if left_out:
            notes.append(
                f"run {run_id}: not exported, not covered by the seal {named_files(left_out)}"
            )
    unreadable = run_predicate.get("energy_receipts_unreadable_lines")
    if isinstance(unreadable, int) and unreadable:
        notes.append(
            f"run {run_id}: energy-receipts.jsonl: {unreadable} line(s) are not a "
            "readable receipt; carried as they are, not counted"
        )
    coverage = run_predicate.get("seal_coverage")
    if isinstance(coverage, str):
        notes.append(f"run {run_id}: {own(coverage, PRE_DIGEST_SEAL_NOTE)}")
    return notes


def _uncovered_proof(capsule_dir: Path) -> UnsafeSkipsError:
    return UnsafeSkipsError(
        f"capsule {capsule_dir.name}: the seal does not cover redaction-proof.json, "
        "so it is not evidence; pass --allow-unsafe-skips to export anyway."
    )


def _read_proof(capsule_dir: Path) -> dict[str, Any]:
    """``redaction-proof.json`` as a mapping whose ``unsafe_skips`` can be counted."""
    try:
        proof = json.loads(_capsule_text(capsule_dir, "redaction-proof.json"))
    except (ValueError, RecursionError):
        raise _unusable_proof(capsule_dir, "it is not readable JSON") from None
    if not isinstance(proof, dict):
        raise _unusable_proof(capsule_dir, "it is not a JSON object")
    if not isinstance(proof.get("unsafe_skips") or [], list):
        raise _unusable_proof(capsule_dir, "unsafe_skips is not a list")
    return proof


def _require_attested_fields(capsule_dir: Path, proof: dict[str, Any]) -> None:
    """Refuse a proof that lacks a value the redaction attestation states."""
    counts, scanner = proof.get("findings_count"), proof.get("scanner")
    checks = {
        "proof_id": proof.get("proof_id"),
        "chain_hash": proof.get("chain_hash"),
        "scanner.name": scanner.get("name") if isinstance(scanner, dict) else None,
    }
    bad = [name for name, value in checks.items() if not (isinstance(value, str) and value)]
    if not (isinstance(counts, dict) and type(counts.get("total")) is int):
        bad.append("findings_count.total")
    if bad:
        raise _unusable_proof(capsule_dir, "missing or invalid " + ", ".join(bad))


def _unusable_proof(capsule_dir: Path, why: str) -> UnusableProofError:
    return UnusableProofError(
        f"capsule {capsule_dir.name}: redaction-proof.json is unusable ({why}); not exported"
    )


def _capsule_text(capsule_dir: Path, name: str) -> str:
    """A top-level capsule file's text, opened without following a link (CapsuleLinkError)."""
    return read_capsule_file(
        capsule_dir, name, operation="the evidence export", error=CapsuleLinkError
    ).decode("utf-8")


class CapsuleValidationError(Exception):
    pass


class UnusableProofError(CapsuleValidationError):
    """``redaction-proof.json`` cannot be read, or lacks what an export attests."""


class CapsuleChangedError(CapsuleValidationError):
    """The capsule copied for the bundle is not the one the caller resolved."""


class UnsafeSkipsError(Exception):
    pass


class CarriedFileRefusedError(CapsuleValidationError):
    """A file the export was asked to carry was not clean, or could not be scanned."""


class CapsuleSymlinkError(CapsuleValidationError, CapsuleLinkError):
    """The capsule holds a symbolic link; an evidence export never follows one.

    Following a link would put its *target* — anything the exporting user can
    read, e.g. ``~/.ssh/id_rsa`` — into the bundle as a capsule file, signed and
    past redaction. NovaFabric never writes links into a capsule, and neither a
    ZIP entry nor the capsule Merkle root can represent one, so any link refuses
    the export. A subclass of :class:`CapsuleValidationError`, so every caller
    that already reports a malformed capsule reports this too, and of the shared
    :class:`novafabric._capsule_fs.CapsuleLinkError` every other capsule exporter
    raises.
    """


_OPERATION = "an evidence export"


def _capsule_symlinks(root: Path) -> list[str]:
    """Describe every symlink under *root*, without following any of them."""
    return find_capsule_links(root)


def _refuse_symlinks(root: Path, capsule_name: str) -> None:
    """Raise :class:`CapsuleSymlinkError` when *root* holds any symlink."""
    refuse_capsule_links(
        root, operation=_OPERATION, capsule_name=capsule_name, error=CapsuleSymlinkError
    )


def _capsule_hash(capsule_dir: Path) -> str:
    """The capsule's Merkle root, its refusals raised as :class:`CapsuleValidationError`.

    ``_validate_capsule`` already refused any link, but a link or FIFO planted
    after that check makes the root computation refuse too (it never follows
    one). Raising it as :class:`CapsuleSymlinkError` / :class:`CapsuleValidationError`
    lets every export surface report it as the malformed capsule it is (CLI
    exit 1, serve 422, server 422), never as a crash.
    """
    try:
        return capsule_merkle_root(capsule_dir)
    except CapsuleSymlinkError:
        raise
    except CapsuleLinkError as exc:
        raise CapsuleSymlinkError(str(exc), links=exc.links) from exc
    except CapsuleSpecialFileError as exc:
        raise CapsuleValidationError(f"capsule {capsule_dir.name}: {exc}") from exc


def _unscannable(name: str, why: str) -> CarriedFileRefusedError:
    return CarriedFileRefusedError(f"{name} {why}, so it cannot be scanned and is not exported")


def _envelope_payloads(obj: list[object], name: str) -> list[str]:
    """The decoded ``payload`` of *obj* (a JSON object's pairs) when it is a DSSE envelope."""
    pairs = [item for item in obj if isinstance(item, tuple)]
    enveloped = name.endswith(".intoto.json") or any(key == "payloadType" for key, _ in pairs)
    try:
        return [
            _INTOTO_DIGEST.sub(r"\1sha256:", base64.b64decode(value, validate=True).decode("utf-8"))
            for key, value in pairs
            if enveloped and key == "payload" and isinstance(value, str)
        ]
    except ValueError as exc:
        raise _unscannable(
            name, "has a payload that is not base64 of UTF-8 text"
        ) from without_document(exc)


def _held_documents(held: str) -> list[object] | None:
    """The JSON documents *held* is made of, end to end, or None when it is anything else.

    The first must be an object, an array or a string; a byte-order mark is passed over.
    """
    decoder = json.JSONDecoder(object_pairs_hook=list)
    documents: list[object] = []
    at = 0
    while True:
        gap = _BETWEEN_DOCUMENTS.match(held, at)
        at = gap.end() if gap else at
        if at == len(held):
            return documents
        if not documents and held[at] not in '{["':
            return None
        try:
            document, at = decoder.raw_decode(held, at)
        except ValueError:
            return None
        documents.append(document)


def _decoded_texts(data: bytes, name: str) -> list[str]:
    """*data* as text, then every key and string value of it, decoded.

    Another encoding, a ``\\uXXXX`` escape, the base64 payload of a DSSE envelope or JSON
    held in a string would hide a secret from a scan of the bytes. So only strict UTF-8
    JSON is scanned, and each of those is opened. A string that names ``payloadType`` or
    holds ``\\u`` escapes must be JSON from end to end, or the file is refused. Objects are
    read as their pairs, so a repeated key hides nothing.
    """
    try:
        text = data.decode("utf-8")
        document = json.loads(text, object_pairs_hook=list)
    except (ValueError, RecursionError) as exc:
        raise _unscannable(name, "is not UTF-8 JSON") from without_document(exc)
    texts = [text]
    pending: list[tuple[object, int]] = [(document, 0)]
    while pending:
        item, depth = pending.pop()
        if isinstance(item, str):
            texts.append(item)
            try:
                held = _held_documents(item)
            except RecursionError as exc:
                raise _unscannable(name, "nests JSON too deeply") from exc
            if held is None:
                # The key name alone is in every envelope and holds nothing.
                if item != "payloadType" and ("payloadType" in item or "\\u" in item):
                    raise _unscannable(name, "holds a string that is only partly JSON")
                continue  # plain text; scanned above as it is
            if not held:
                continue
            if depth >= _CARRIED_JSON_DEPTH:
                raise _unscannable(name, "nests JSON too deeply")
            pending.extend((document, depth + 1) for document in held)
        elif isinstance(item, (list, tuple)):
            # A pair also reads as one assignment, for the rules that need the name.
            if isinstance(item, tuple) and isinstance(item[1], str):
                texts.append(f'"{item[0]}": "{item[1]}"')
            elif isinstance(item, list):
                pending.extend((p, depth) for p in _envelope_payloads(item, name))
            pending.extend((child, depth) for child in item)
    return texts


def _is_ed25519_signature(value: str) -> bool:
    """64 bytes in canonical base64, as the writer of carried DSSE envelopes signs them."""
    try:
        raw = base64.b64decode(value, validate=True)
    except ValueError:
        return False
    return len(raw) == 64 and base64.b64encode(raw).decode() == value


def _fields(item: object, *names: str) -> dict[str, object] | None:
    """*item*, a JSON object read as its pairs, as a dict when it has no repeated key and
    no key outside *names* (any key when none is given), else None.
    """
    if not (isinstance(item, list) and all(isinstance(pair, tuple) for pair in item)):
        return None
    found = dict(item)
    if len(found) != len(item) or (names and not set(found) <= set(names)):
        return None
    return found


def _dsse_signatures(document: object) -> list[str]:
    """``signatures[].sig`` of *document* (JSON objects read as their pairs) when it is a
    DSSE envelope and nothing more, else nothing.
    """
    envelope = _fields(document, "payloadType", "payload", "signatures")
    if envelope is None or not (
        isinstance(envelope.get("payloadType"), str) and isinstance(envelope.get("payload"), str)
    ):
        return []
    entries = envelope.get("signatures")
    if not isinstance(entries, list):
        return []
    signatures: list[str] = []
    for entry in entries:
        signature = (_fields(entry, "keyid", "sig") or {}).get("sig")
        if not (isinstance(signature, str) and _is_ed25519_signature(signature)):
            return []
        signatures.append(signature)
    return signatures


def _cyclonedx_digests(document: object) -> list[str]:
    """``components[].hashes[].content`` and
    ``components[].externalReferences[].hashes[].content`` of *document* (JSON objects read
    as their pairs) when it is a CycloneDX BOM, for each entry that is a SHA-256 hash
    object and nothing more, else nothing.
    """
    bom = _fields(document)
    if bom is None or bom.get("bomFormat") != "CycloneDX":
        return []
    holders: list[object] = []
    components = bom.get("components")
    for component in components if isinstance(components, list) else []:
        holders.append(component)
        references = (_fields(component) or {}).get("externalReferences")
        holders.extend(references if isinstance(references, list) else [])
    digests: list[str] = []
    for holder in holders:
        hashes = (_fields(holder) or {}).get("hashes")
        for entry in hashes if isinstance(hashes, list) else []:
            found = _fields(entry, "alg", "content") or {}
            digest = found.get("content")
            if found.get("alg") == "SHA-256" and isinstance(digest, str):
                if _SHA256_HEX.fullmatch(digest):
                    digests.append(digest)
    return digests


def _without_random_values(data: bytes) -> bytes:
    """*data* as the rules are to read it. A DSSE signature and a CycloneDX digest are
    random text that the shape-only key rules match, so one that only they match is
    replaced by a filler. One that any other rule matches, or that also stands bare
    elsewhere in the file, is left to be read.
    """
    from novafabric.capture.secrets import signature_filler  # noqa: PLC0415

    try:
        text = data.decode("utf-8")
        document = json.loads(text, object_pairs_hook=list)
    except (ValueError, RecursionError):
        return data  # not UTF-8 JSON: the scan refuses it
    values = _dsse_signatures(document) + _cyclonedx_digests(document)
    for value in set(values):
        mark = signature_filler(value)
        # A digest written with its algorithm is read by no rule, so it is not a copy.
        bare = re.compile(f"(?<!sha256:){re.escape(value)}")
        if mark is not None and len(bare.findall(text)) == values.count(value):
            text = bare.sub(mark, text)
    return text.encode("utf-8")


def _carry_bytes(path: Path, name: str) -> bytes:
    """The bytes of a derived file, once the capture rule pack finds nothing in them.

    Refused, not rewritten, when it has a finding, is too large to scan, cannot be read,
    or is not UTF-8 JSON. No flag waives this.
    """
    from novafabric.capture.secrets import scan_text_rule_ids  # noqa: PLC0415

    try:
        if path.stat().st_size > _CARRIED_SCAN_LIMIT:
            raise CarriedFileRefusedError(f"{name} is too large to scan, so it is not exported")
        data = path.read_bytes()
    except OSError as exc:
        raise CarriedFileRefusedError(f"{name} cannot be read, so it is not exported") from exc
    rules = scan_text_rule_ids("\n".join(_decoded_texts(_without_random_values(data), name)))
    if rules:
        raise CarriedFileRefusedError(
            f"{name} has a secret-scan finding ({', '.join(sorted(set(rules)))}); "
            "it is not exported. Remove the secret and export again."
        )
    return data


def _read_regular_file(path: Path) -> bytes:
    """Read *path* only if it is a regular file, refusing to follow a symlink."""
    try:
        return read_capsule_file(
            path.parent, path.name, operation=_OPERATION, error=CapsuleSymlinkError
        )
    except CapsuleSpecialFileError as exc:
        raise CapsuleValidationError(f"{path.name} is not a regular file") from exc


class PolicyAuditUnavailableError(Exception):
    """The export-policy decision could not be appended to the audit log.

    Raised before anything is written: an evidence export whose policy decision
    is not on the hash-chained audit log is refused, not performed unaudited.
    """


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return sha256_prefixed(data)


def _sha256_file(path: Path) -> str:
    return sha256_file_prefixed(path)


def _media_type_for(name: str) -> str:
    if name.endswith(".yaml") or name.endswith(".yml"):
        return "application/yaml"
    if name.endswith(".json") or name.endswith(".intoto.json"):
        return "application/json"
    if name.endswith(".jsonl"):
        return "application/jsonl"
    if name.endswith(".lock"):
        return "text/plain"
    if name.endswith(".pem") or name.endswith(".cert"):
        return "application/x-pem-file"
    if name.endswith(".sig"):
        return "application/octet-stream"
    if name.endswith(".md"):
        return "text/markdown"
    return "application/octet-stream"


def _canonical_manifest_hash(manifest: dict[str, Any]) -> str:
    work = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    canonical = json.dumps(work, sort_keys=True, separators=(",", ":"))
    return _sha256_bytes(canonical.encode())


# ---------------------------------------------------------------------------
# ADR-0011 Amendment 7 — the members statement (review r8, hole 3)
# ---------------------------------------------------------------------------


class BundleResealError(Exception):
    """A bundle's members statement was not re-signed: its signed content does not verify."""


def manifest_core(manifest: dict[str, Any]) -> dict[str, Any]:
    """*manifest* without ``manifest_hash`` and without the members statement's entries.

    What the members statement's ``manifest_core_sha256`` signs: every manifest field
    (``verifier_instructions``, ``subject``, ``schemas``, ...) except the entries the
    statement adds about itself, which it cannot sign.
    """
    core = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    for key, field_name in (
        ("artifacts", "path"),
        ("attestations", "path"),
        ("signatures", "envelope_path"),
    ):
        value = core.get(key)
        if isinstance(value, list):
            core[key] = [
                e
                for e in value
                # A forged list or object here is unhashable: never look it up as it is.
                if not (
                    isinstance(e, dict)
                    and isinstance(e.get(field_name), str)
                    and e[field_name] in MEMBERS_STATEMENT_FILES
                )
            ]
    return core


def members_digest(members: dict[str, str]) -> str:
    """``sha256:`` of the canonical JSON of a ``{path: sha256}`` members map."""
    return _sha256_bytes(json.dumps(members, sort_keys=True, separators=(",", ":")).encode())


def sign_members_statement(
    manifest: dict[str, Any], member_digests: dict[str, str], signer: LocalSigner
) -> dict[str, bytes]:
    """Sign the members statement into *manifest*; return its three files' bytes.

    *member_digests* maps every bundle member except ``manifest.json`` and
    :data:`MEMBERS_STATEMENT_FILES` to its ``sha256:`` digest. Any earlier members
    statement entries are dropped first, so this also re-signs a post-processed
    bundle. *manifest* (changed in place) gains the three files' ``artifacts[]``
    entries (kept sorted by path), an ``attestations[]`` and a ``signatures[]``
    entry, and a fresh ``manifest_hash``.
    """
    members = {k: member_digests[k] for k in sorted(member_digests)}
    stale = set(members) & (MEMBERS_STATEMENT_FILES | {"manifest.json"})
    if stale:
        raise ValueError(f"the members map may not list {sorted(stale)}")
    core = manifest_core(manifest)
    for key in ("artifacts", "attestations", "signatures"):
        if key in core:
            manifest[key] = core[key]
    predicate = {
        "bundle_id": manifest.get("bundle_id"),
        "members": members,
        "manifest_core_sha256": _canonical_manifest_hash(core),
    }
    statement = make_intoto_statement(
        predicate_type=PREDICATE_BUNDLE_MEMBERS,
        subject_name="evidence-bundle-members",
        subject_sha256=members_digest(members),
        predicate=predicate,
    )
    envelope = dsse_sign(statement, signer)
    files = {
        MEMBERS_ENVELOPE: json.dumps(envelope, indent=2, sort_keys=True).encode(),
        MEMBERS_SIGNATURE: base64.b64decode(envelope["signatures"][0]["sig"]),
        MEMBERS_CERTIFICATE: signer.public_pem,
    }
    artifacts: list[dict[str, Any]] = manifest.setdefault("artifacts", [])
    for rel, data in files.items():
        artifacts.append({
            "path": rel,
            "size_bytes": len(data),
            "media_type": _media_type_for(rel),
            "sha256": _sha256_bytes(data),
        })
    artifacts.sort(key=lambda a: str(a.get("path", "")))
    manifest.setdefault("attestations", []).append({
        "path": MEMBERS_ENVELOPE,
        "predicate_type": PREDICATE_BUNDLE_MEMBERS,
        "subject_count": 1,
        "subject_hashes": [members_digest(members)],
        "envelope_format": "DSSE",
        "sha256": _sha256_bytes(files[MEMBERS_ENVELOPE]),
        "signature_refs": [MEMBERS_SIGNATURE],
    })
    manifest.setdefault("signatures", []).append({
        "envelope_path": MEMBERS_ENVELOPE,
        "signature_path": MEMBERS_SIGNATURE,
        "certificate_path": MEMBERS_CERTIFICATE,
        "signer_identity": "local-key",
        "signature_algorithm": "ed25519",
        "signed_at": _now_iso(),
    })
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    return files


def reseal_bundle_members(bundle_path: Path, signer: LocalSigner) -> None:
    """Re-sign the members statement of a bundle a post-processor just changed.

    For ``nova export-evidence --timestamp``, which adds ``manifest.dsse.tsr`` and a
    README section after the builder signed. The bundle's other attestations must
    verify under *signer*'s key with every recipe step except the members check
    passing, or :class:`BundleResealError` is raised and nothing is written. Every
    other member is re-vouched for as it now is, so call this only on a bundle you
    built. The archive is rewritten through a temporary file and renamed into place.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(bundle_path)
    from novafabric.evidence.bundle_verify import verify_bundle_archive  # noqa: PLC0415

    with zipfile.ZipFile(bundle_path) as zf:
        outcome = verify_bundle_archive(zf, trusted_public_pems=[signer.public_pem])
        if not outcome.signed_content_ok:
            raise BundleResealError(
                "refusing to re-sign the members statement: "
                + "; ".join(outcome.problems()[:5])
            )
        data = {n: zf.read(n) for n in zf.namelist() if not n.endswith("/")}
    manifest = json.loads(data.pop("manifest.json"))
    for name in MEMBERS_STATEMENT_FILES:
        data.pop(name, None)
    files = sign_members_statement(
        manifest, {n: _sha256_bytes(b) for n, b in data.items()}, signer
    )
    data.update(files)
    with (
        replacing_file(bundle_path) as out,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout,
    ):
        zout.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        for name in sorted(data):
            zout.writestr(name, data[name])


class EvidenceBundleBuilder:
    """Assembles an Evidence Bundle ZIP per ADR-0011 (local-key mode)."""

    #: Sign the members statement (ADR-0011 Amendment 7). Only tests turn this off,
    #: to produce a bundle as builders before the statement existed wrote it.
    _SIGN_MEMBERS: bool = True

    def __init__(
        self,
        capsule_dir: Path,
        signer: LocalSigner,
        output_path: Path,
        allow_unsafe_skips: bool = False,
        actor: str = "cli",
        with_custody: bool = False,
        custodian: Custodian | None = None,
        audit_log_path: Path | None = None,
        require_seal: bool = False,
        include_derived: bool = False,
        workspace: Path | None = None,
    ) -> None:
        self._capsule_dir = capsule_dir
        #: Where the capsule copy is staged (:func:`~novafabric.evidence.workspace.
        #: export_workspace`); the system's temporary folder when ``None``.
        self._workspace = workspace
        #: Resolved capsule directory -> the Merkle root its copy must have.
        self._expected_roots: Mapping[Path, str] | None = None
        #: Carry the allowlisted post-seal files under ``derived/``. Off by default.
        self._include_derived = include_derived
        #: Refuse a capsule that carries no ``.seal`` (default: it exports, visibly unsealed).
        self._require_seal = require_seal
        self._signer = signer
        self._output_path = output_path
        self._allow_unsafe_skips = allow_unsafe_skips
        self._unsafe_skip_count = 0
        #: What the exported capsules' seals do not cover, one line each, for the caller
        #: to print. The same facts are signed into each run statement's predicate.
        self.seal_notes: list[str] = []
        #: The predicates those notes were written from, for a caller that may not be
        #: told every file name in them.
        self.run_predicates: list[dict[str, Any]] = []
        #: Staged capsule copy -> the files left out of it as not covered by the seal.
        self._excluded: dict[Path, list[dict[str, str]]] = {}
        #: Resolved capsules that carried a valid seal when validated.
        self._sealed: set[Path] = set()
        self._actor = actor
        self._with_custody = with_custody
        self._custodian = custodian
        self._audit_log_path = audit_log_path or resolve_audit_log_path()

    def _validate_capsule(self, capsule_dir: Path | None = None) -> None:
        """Structural + redaction validation for one capsule.

        Takes the directory explicitly so a capsule-set export can validate
        **every** capsule before anything is written. Defaults to this builder's
        own capsule, so the single-capsule path is unchanged.
        """
        capsule_dir = capsule_dir or self._capsule_dir
        # First: nothing below may read through a link the capsule holds.
        _refuse_symlinks(capsule_dir, capsule_dir.name)
        # Before the required files: a killed capture lacks them, and the cause is what helps.
        from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
            CapsuleUnredactedError,
        )

        if holds_unredacted_streams(capsule_dir):
            raise CapsuleUnredactedError(capsule_dir)
        missing: list[str] = []
        for name in REQUIRED_CAPSULE_FILES:
            if not (capsule_dir / name).exists():
                missing.append(name)
        for dname in REQUIRED_CAPSULE_DIRS:
            # Absent means empty (git and zip drop empty directories), as in nova validate;
            # a file or a link at that name is still refused.
            path = capsule_dir / dname
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                missing.append(f"{dname}/")
        if missing:
            raise CapsuleValidationError(
                f"capsule {capsule_dir.name} is missing required files: "
                + ", ".join(missing)
            )

        # A seal that is present and fails means the capsule is not what was sealed.
        # `nova verify` on a bundle checks the bundle's own signatures, not the seal
        # inside each copy, so such a capsule is stopped here. Unsealed is allowed.
        from novafabric.compliance.export._seal_guard import seal_is_valid_or_refuse
        from novafabric.trust.novaseal.capsule_verify import redaction_proof_not_covered

        if seal_is_valid_or_refuse(capsule_dir, require=self._require_seal):
            self._sealed.add(resolve_capsule_root(capsule_dir, operation=_OPERATION))

        proof_data = _read_proof(capsule_dir)
        if redaction_proof_not_covered(capsule_dir):
            if not self._allow_unsafe_skips:
                raise _uncovered_proof(capsule_dir)
            # Waived, and still a skipped check: a policy that refuses skips sees it.
            self._unsafe_skip_count += 1
        else:
            _require_attested_fields(capsule_dir, proof_data)
        skips = proof_data.get("unsafe_skips") or []
        self._unsafe_skip_count += len(skips)
        if skips and not self._allow_unsafe_skips:
            raise UnsafeSkipsError(
                f"capsule {capsule_dir.name} has {len(skips)} unsafe_skips entries; "
                "pass --allow-unsafe-skips to export anyway."
            )

    def build(self) -> Path:
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(self._output_path)
        self._validate_capsule()
        self._run_policy_gate()

        with tempfile.TemporaryDirectory(dir=self._workspace) as raw_tmp:
            staging = Path(raw_tmp) / "bundle"
            staging.mkdir()
            copy = self._stage_capsule_copy(staging)
            self._stage_lineage_subgraph(staging, copy)
            self._stage_schemas(staging)
            self._stage_readme(staging)
            attestations, signatures = self._stage_attestations_and_signatures(staging, copy)
            manifest = self._build_manifest(staging, attestations, signatures)
            self._seal_members(staging, manifest)
            (staging / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True)
            )
            self._zip_staging(staging)
        return self._output_path

    def _seal_members(self, staging: Path, manifest: dict[str, Any]) -> None:
        """Sign every staged member's digest into the members statement (Amendment 7).

        Runs after the manifest is built, whose ``artifacts[]`` lists every staged
        file with its digest, and writes the statement's three files into *staging*.
        """
        if not self._SIGN_MEMBERS:
            return
        digests = {str(a["path"]): str(a["sha256"]) for a in manifest["artifacts"]}
        files = sign_members_statement(manifest, digests, self._signer)
        for rel, data in files.items():
            (staging / rel).write_bytes(data)

    def _run_policy_gate(self, capsule_dirs: Sequence[Path] = ()) -> None:
        """Evaluate the ADR-0019 export policy and record the decision.

        Extracted from :meth:`build` so a capsule-set export runs the *same*
        gate rather than a second copy of it. One export is one decision: the
        decision is recorded once for the whole bundle, keyed to the primary
        capsule, because the artifact a policy would refuse is the bundle.
        Every distinct deployment environment among *capsule_dirs* is put to
        the engine; the first refusal is the bundle's decision.
        """
        # Checked after structural validation so that the resource_id we pass
        # is always a meaningful capsule identifier.
        capsule_ref = self._capsule_dir.name
        engine = get_policy_engine()
        environments = list(
            dict.fromkeys(
                deployment_environment_from_capsule(d)
                for d in (capsule_dirs or (self._capsule_dir,))
            )
        )
        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            redaction_proof_not_covered,
        )

        # A waiver lets such a capsule out; it does not make its proof count.
        uncovered = any(
            redaction_proof_not_covered(d) for d in (capsule_dirs or (self._capsule_dir,))
        )
        inp = PolicyInput(
            action="evidence_export",
            subject=PolicySubject(user=self._actor),
            resource=PolicyResource(
                kind="capsule",
                ref=capsule_ref,
                redaction_proof_present=(
                    not uncovered and (self._capsule_dir / "redaction-proof.json").exists()
                ),
                redaction_proof_uncovered=uncovered,
                # The real count, plus whether --allow-unsafe-skips waived it.
                # The built-in gate honours the waiver; a custom one need not.
                unsafe_skips=self._unsafe_skip_count,
                unsafe_skips_waived=self._allow_unsafe_skips,
                # ADR-0126 P3: lets a gate condition on the recorded environment
                # (e.g. production-only requirements); None when not recorded.
                deployment_environment=environments[0],
            ),
        )
        decision = engine.evaluate(inp)
        for environment in environments[1:]:
            if not decision.allow:
                break
            resource = inp.resource.model_copy(update={"deployment_environment": environment})
            decision = engine.evaluate(inp.model_copy(update={"resource": resource}))
        # The caller's audit log (resolved at construction when none was given).
        # This used to call resolve_audit_log_path() again, so a caller that passed
        # its own path had the bundle's audit section read one log while the policy
        # decision was appended to another — the global one (review r6).
        audit_path = self._audit_log_path
        # The entry is filed under the folder name; this says which run it is about.
        run_id = recorded_run_id(self._capsule_dir)
        try:
            AuditLog(audit_path).append(
                event_type=(
                    AuditEventType.POLICY_ALLOW if decision.allow else AuditEventType.POLICY_DENY
                ),
                actor=self._actor,
                resource_id=capsule_ref,
                details={
                    "decision_id": decision.decision_id,
                    "reason": decision.reason,
                    "action": "evidence_export",
                    **({"run_id": run_id} if run_id is not None else {}),
                },
            )
        except OSError as exc:
            raise PolicyAuditUnavailableError(
                f"cannot record the export-policy decision in the audit log at "
                f"{audit_path}: {exc}"
            ) from exc
        if not decision.allow:
            raise PolicyDeniedError(decision.reason, decision.decision_id)

    def _stage_capsule_copy(
        self, staging: Path, capsule_dir: Path | None = None, dest_rel: str = "run-capsule"
    ) -> Path:
        """Copy one capsule into *staging* and return the copy.

        Everything staged or signed after this is read from the copy, so what the
        bundle attests is what was checked here.
        """
        dest = staging / dest_rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        source = resolve_capsule_root(capsule_dir or self._capsule_dir, operation=_OPERATION)
        # Never shutil.copytree: even with symlinks=True it re-resolves each path
        # between its link check and the copy, so a file swapped for a link in
        # that window was copied *through* the link. copy_capsule_tree opens every
        # file with O_NOFOLLOW on each path component and re-checks the copy, so
        # a link that appeared after _validate_capsule is refused, never followed.
        listing = copy_capsule_tree(
            source, dest, operation=_OPERATION, error=CapsuleSymlinkError
        )
        # The copy skips a FIFO, socket or device, and everything after this reads
        # the copy. NovaFabric writes none, so refuse rather than bundle the rest.
        if listing.skipped:
            raise CapsuleValidationError(
                f"capsule {source.name}: {listing.skipped[0]} is not a regular file"
            )

        # Check the seal again on the copy, which is what goes into the bundle: an
        # edit made after _validate_capsule would otherwise be bundled and signed.
        from novafabric.compliance.export._seal_guard import (
            CapsuleSealInvalidError,
            CapsuleSealRequiredError,
            seal_is_valid_or_refuse,
        )

        try:
            sealed = seal_is_valid_or_refuse(dest, require=self._require_seal)
        except CapsuleSealRequiredError as exc:
            raise CapsuleSealRequiredError(capsule_dir or self._capsule_dir) from exc
        except CapsuleSealInvalidError as exc:
            # Name the capsule the caller asked for, not the staging directory.
            raise CapsuleSealInvalidError(
                capsule_dir or self._capsule_dir, exc.reason, exc.detail
            ) from exc
        if source in self._sealed and not sealed:
            # The seal was removed after validation: not the same as never sealed.
            raise CapsuleSealInvalidError(capsule_dir or self._capsule_dir)
        if self._expected_roots is not None:
            expected = self._expected_roots.get(source)
            if expected is None:
                raise CapsuleChangedError(
                    f"capsule {source.name} has no digest from when it was resolved; "
                    "nothing was signed"
                )
            if _capsule_hash(dest) != expected:
                raise CapsuleChangedError(
                    f"capsule {source.name} changed after it was resolved; nothing was signed"
                )
        # A set bundle stages each capsule at run-capsule/<run_id>: its carried files go
        # under derived/<run_id>/. A single capsule stages at run-capsule: under derived/.
        suffix = dest_rel.removeprefix("run-capsule").strip("/")
        prefix = f"derived/{suffix}/" if suffix else "derived/"
        self._exclude_uncovered(
            dest,
            run=source.name,
            carry_root=staging / prefix if self._include_derived else None,
            bundle_prefix=prefix,
        )
        if self._include_derived:
            # A derived file still in the copy ships too (an unsealed capsule, a seal
            # without file digests, or a file the seal covers): scan it as well.
            for name in sorted(CARRIED_ALLOWLIST):
                if (dest / name).exists():
                    _carry_bytes(dest / name, name)
        return dest

    def _exclude_uncovered(
        self,
        copy: Path,
        *,
        run: str,
        carry_root: Path | None = None,
        bundle_prefix: str = "derived/",
    ) -> None:
        """Drop from the capsule copy what the seal does not cover, and remember it.

        The run statement signs the capsule copy, so these files are not in the
        bundle at all; it lists each with its digest instead. With *carry_root*,
        an allowlisted file is scanned and written there instead, and its entry names
        the ``bundle_path`` it is carried at.
        """
        from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
            files_outside_seal,
            note_seal_limits,
        )

        excluded = files_outside_seal(copy)
        records: list[dict[str, str]] = []
        carried: list[tuple[Path, bytes]] = []
        left_out = []
        for item in excluded:
            if carry_root is None or item.path not in CARRIED_ALLOWLIST:
                records.append(item.as_record())
                left_out.append(item)
                continue
            data = _carry_bytes(copy / item.path, item.path)
            carried.append((carry_root / item.path, data))
            records.append({
                "path": item.path,
                "sha256": item.sha256,
                "reason": CARRIED_REASON,
                "bundle_path": bundle_prefix + item.path,
            })
        note_seal_limits(copy, left_out, run=run)
        for target, data in carried:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        for item in excluded:
            (copy / item.path).unlink()
        self._excluded[copy] = records

    def _stage_lineage_subgraph(
        self,
        staging: Path,
        capsule_dir: Path | None = None,
        dest_rel: str = "lineage-subgraph",
    ) -> None:
        dest = staging / dest_rel
        dest.mkdir(parents=True, exist_ok=True)
        src = (capsule_dir or self._capsule_dir) / "lineage.jsonl"
        edges = _read_regular_file(src) if src.exists() or src.is_symlink() else b""
        (dest / "edges.jsonl").write_bytes(edges)

    def _stage_schemas(self, staging: Path) -> None:
        schemas_dir = staging / "schemas"
        schemas_dir.mkdir()
        package_schemas = Path(__file__).parent.parent / "schemas"
        for source in sorted(package_schemas.glob("*.schema.json")):
            (schemas_dir / source.name).write_bytes(source.read_bytes())

    def _stage_readme(self, staging: Path) -> None:
        (staging / "README.md").write_text(VERIFIER_INSTRUCTIONS)

    def _stage_attestations_and_signatures(
        self,
        staging: Path,
        capsule_dir: Path | None = None,
        lineage_rel: str = "lineage-subgraph",
        name_prefix: str = "",
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Sign one capsule's attestations into *staging*.

        ``name_prefix`` namespaces the envelope filenames so a capsule-set
        bundle does not collide four attestations per capsule onto the same four
        paths. Empty for the single-capsule path, which keeps
        ``attestations/run.intoto.json`` exactly where every existing bundle and
        the ADR-0011 layout put it.
        """
        capsule_dir = capsule_dir or self._capsule_dir
        capsule_hash = _capsule_hash(capsule_dir)

        manifest_yaml = _bounded_yaml.safe_load(_capsule_text(capsule_dir, "capsule.yaml"))
        run_id = manifest_yaml["run_id"]

        from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
            PRE_DIGEST_SEAL_NOTE,
            PROOF_NOT_COVERED_REASON,
            SKIPPED_UNSAFE,
            redaction_proof_not_covered,
            seal_predates_file_digests,
        )

        excluded = self._excluded.get(capsule_dir, [])
        uncovered_proof = any(
            item["path"] == "redaction-proof.json" for item in excluded
        ) or redaction_proof_not_covered(capsule_dir)
        if uncovered_proof and not self._allow_unsafe_skips:
            raise _uncovered_proof(capsule_dir)

        lineage_src = staging / lineage_rel / "edges.jsonl"
        lineage_hash = _sha256_bytes(lineage_src.read_bytes())

        run_predicate: dict[str, Any] = {
            "run_id": run_id,
            "capsule_hash": capsule_hash,
            "captured_by": {"name": "novafabric", "version": NF_VERSION},
        }
        if self._SIGN_MEMBERS:
            # Signed pointer: a verifier that finds it fails a bundle whose members
            # statement was stripped, rather than treating it as a legacy bundle.
            run_predicate["members_statement"] = MEMBERS_ENVELOPE
        if uncovered_proof:
            run_predicate["redaction_check"] = {
                "check": "LLM02",
                "result": SKIPPED_UNSAFE,
                "reason": PROOF_NOT_COVERED_REASON,
            }
        if excluded:
            run_predicate["not_covered_by_seal"] = excluded
        if seal_predates_file_digests(capsule_dir):
            run_predicate["seal_coverage"] = PRE_DIGEST_SEAL_NOTE
        # Energy receipts are read here so the run statement can name a bad line.
        energy_src = capsule_dir / "energy-receipts.jsonl"
        energy: tuple[str, list[dict[str, Any]]] | None = None
        if energy_src.exists() or energy_src.is_symlink():
            energy_bytes = _read_regular_file(energy_src)
            receipts, unreadable_lines = _read_receipt_lines(energy_bytes)
            energy = (_sha256_bytes(energy_bytes), receipts)
            if unreadable_lines:
                run_predicate["energy_receipts_unreadable_lines"] = unreadable_lines
        self.seal_notes.extend(seal_notes_of(run_predicate))
        self.run_predicates.append(run_predicate)
        lineage_predicate = {
            "run_id": run_id,
            "lineage_subgraph_hash": lineage_hash,
            "edge_count": _count_lines(lineage_src),
        }

        attestations: list[dict[str, Any]] = []
        signatures: list[dict[str, Any]] = []
        signed_at = _now_iso()

        att_dir = staging / "attestations"
        sig_dir = staging / "signatures"
        if name_prefix:
            att_dir = att_dir / name_prefix
            sig_dir = sig_dir / name_prefix
        att_dir.mkdir(parents=True, exist_ok=True)
        sig_dir.mkdir(parents=True, exist_ok=True)

        spec_table = [
            ("run", PREDICATE_RUN, run_predicate, capsule_hash, run_id),
            (
                "lineage",
                PREDICATE_LINEAGE,
                lineage_predicate,
                lineage_hash,
                f"{run_id}/lineage-subgraph",
            ),
        ]

        # A proof the seal does not cover is attested by nothing, waived or not.
        if not uncovered_proof:
            proof = json.loads(_capsule_text(capsule_dir, "redaction-proof.json"))
            redaction_predicate = {
                "proof_id": proof["proof_id"],
                "chain_hash": proof["chain_hash"],
                "findings_count": proof["findings_count"]["total"],
                "scanner": proof["scanner"]["name"],
            }
            spec_table.insert(1, (
                "redaction",
                PREDICATE_REDACTION,
                redaction_predicate,
                proof["chain_hash"],
                f"{run_id}/redaction-proof.json",
            ))

        # Energy-Anchored Receipts attestation (ADR-0093) — only when the
        # capsule carries energy receipts; additive, absent otherwise.
        if energy is not None:
            energy_hash, receipts = energy
            sources = sorted(
                {str(r.get("measurement_source")) for r in receipts if r}
            )
            energy_predicate = {
                "run_id": run_id,
                "energy_receipts_hash": energy_hash,
                "receipts_total": len(receipts),
                "measurement_sources": sources,
            }
            spec_table.append((
                "energy",
                PREDICATE_ENERGY,
                energy_predicate,
                energy_hash,
                f"{run_id}/energy-receipts.jsonl",
            ))

        for short_name, predicate_type, predicate, subject_digest, subject_name in (
            spec_table
        ):
            statement = make_intoto_statement(
                predicate_type=predicate_type,
                subject_name=subject_name,
                subject_sha256=subject_digest,
                predicate=predicate,
            )
            envelope = dsse_sign(statement, self._signer)

            scoped = f"{name_prefix}/" if name_prefix else ""
            envelope_rel = f"attestations/{scoped}{short_name}.intoto.json"
            envelope_path = staging / envelope_rel
            envelope_path.write_text(json.dumps(envelope, indent=2, sort_keys=True))

            sig_rel = f"signatures/{scoped}{short_name}.sig"
            cert_rel = f"signatures/{scoped}{short_name}.cert"
            (staging / sig_rel).write_bytes(
                base64.b64decode(envelope["signatures"][0]["sig"])
            )
            (staging / cert_rel).write_bytes(self._signer.public_pem)

            attestations.append({
                "path": envelope_rel,
                "predicate_type": predicate_type,
                "subject_count": 1,
                "subject_hashes": [subject_digest],
                "envelope_format": "DSSE",
                "sha256": _sha256_file(envelope_path),
                "signature_refs": [sig_rel],
            })
            signatures.append({
                "envelope_path": envelope_rel,
                "signature_path": sig_rel,
                "certificate_path": cert_rel,
                "signer_identity": "local-key",
                "signature_algorithm": "ed25519",
                "signed_at": signed_at,
            })

        return attestations, signatures

    def _build_manifest(
        self,
        staging: Path,
        attestations: list[dict[str, Any]],
        signatures: list[dict[str, Any]],
    ) -> dict[str, Any]:
        copy = staging / "run-capsule"
        manifest_yaml = _bounded_yaml.safe_load(_capsule_text(copy, "capsule.yaml"))
        run_id = manifest_yaml["run_id"]
        capsule_hash = _capsule_hash(copy)

        artifacts: list[dict[str, Any]] = []
        attested = {a["path"] for a in attestations}
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(staging).as_posix()
            if rel == "manifest.json":
                continue
            covered_by: list[str] = []
            if rel.startswith("run-capsule/"):
                covered_by.append("attestations/run.intoto.json")
            if (
                rel == "run-capsule/redaction-proof.json"
                and "attestations/redaction.intoto.json" in attested
            ):
                covered_by.append("attestations/redaction.intoto.json")
            if rel.startswith("lineage-subgraph/"):
                covered_by.append("attestations/lineage.intoto.json")
            entry: dict[str, Any] = {
                "path": rel,
                "size_bytes": path.stat().st_size,
                "media_type": _media_type_for(rel),
                "sha256": _sha256_file(path),
            }
            if covered_by:
                entry["covered_by"] = covered_by
            artifacts.append(entry)

        schemas_meta: list[dict[str, Any]] = []
        for path in sorted((staging / "schemas").iterdir()):
            schemas_meta.append({
                "name": path.name,
                "version": "0.1.0",
                "sha256": _sha256_file(path),
            })

        manifest: dict[str, Any] = {
            "schema_version": "0.1.0",
            "bundle_id": new_ulid(),
            "created_at": _now_iso(),
            "created_by": {"name": "novafabric", "version": NF_VERSION},
            "subject": {
                "kind": "run-capsule",
                "run_id": run_id,
                "capsule_hash": capsule_hash,
                "capsule_path_in_bundle": "run-capsule/",
            },
            "bundle_format": "zip",
            "artifacts": artifacts,
            "attestations": attestations,
            "signatures": signatures,
            "schemas": schemas_meta,
            "verifier_instructions": VERIFIER_INSTRUCTIONS,
        }

        # Court-admissibility binding (ADR-0095) — additive; embedded before the
        # manifest hash so the chain of custody is covered by manifest_hash.
        if self._with_custody:
            manifest.update(
                admissibility_block(
                    copy,
                    audit_log_path=self._audit_log_path,
                    run_id=run_id,
                    folder=self._capsule_dir.name,
                    custodian=self._custodian,
                    signer=self._signer,
                    timestamp_ok=False,
                )
            )

        manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
        return manifest

    def _zip_staging(self, staging: Path) -> None:
        """Zip *staging* to the output path: a fresh file renamed into place.

        The archive is written to a new ``O_EXCL | O_NOFOLLOW`` temporary file
        beside the output and renamed over it, so a link or hard link already at
        the output name is replaced, never written through. When the output's folder
        holds the workspace, the temporary file goes there, where a killed export's is swept.
        """
        out = self._output_path
        out.parent.mkdir(parents=True, exist_ok=True)
        work = self._workspace
        beside = work if work is not None and out.parent in work.parents else out.parent
        with tempfile.NamedTemporaryFile(
            dir=beside, prefix=f".{out.name}.", suffix=".tmp", delete=False
        ) as handle:
            tmp = Path(handle.name)
            try:
                with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as zf:
                    for path in sorted(staging.rglob("*")):
                        if path.is_file():
                            # The capsule copy keeps the source's mode, and verification
                            # refuses a member with setuid, setgid or sticky.
                            path.chmod(path.stat().st_mode & 0o777)
                            zf.write(path, path.relative_to(staging).as_posix())
                handle.flush()
                os.fsync(handle.fileno())
                os.fchmod(handle.fileno(), 0o644)
            except BaseException:
                handle.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            # A capsule that changed while it was read gets no bundle under this name.
            check_capsule_root_pins(operation=_OPERATION)
            os.replace(tmp, out)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        fsync_dir(out.parent)


def _set_member_run_ids(capsule_dirs: Sequence[Path]) -> list[str]:
    """Each capsule's ``run_id``, refused unless it is one safe, unique path segment.

    A capsule-set bundle stages every member under ``run-capsule/<run_id>/``,
    ``lineage-subgraph/<run_id>/`` and ``attestations/<run_id>/``. The
    ``run_id`` comes from the capsule's own ``capsule.yaml``, which the workload
    wrote, so a ``../`` value once wrote capsule files and signatures outside
    the staging directory (review trust-evidence-02). Two members with one
    ``run_id`` would also overwrite each other.

    Raises:
        CapsuleValidationError: a ``run_id`` is missing, unsafe or repeated.
    """
    run_ids: list[str] = []
    for capsule_dir in capsule_dirs:
        run_ids.append(_set_member_run_id(capsule_dir, run_ids))
    return run_ids


def _set_member_run_id(capsule_dir: Path, taken: Sequence[str]) -> str:
    """One capsule's ``run_id``, by the rules of :func:`_set_member_run_ids`."""
    manifest = _bounded_yaml.safe_load(_capsule_text(capsule_dir, "capsule.yaml"))
    raw = manifest.get("run_id") if isinstance(manifest, dict) else None
    try:
        run_id = require_path_segment(str(raw) if raw is not None else "", "run_id")
    except UnsafePathSegmentError as exc:
        raise CapsuleValidationError(f"capsule {capsule_dir.name}: {exc}") from exc
    if run_id in taken:
        raise CapsuleValidationError(
            f"capsule {capsule_dir.name}: run_id {run_id!r} appears twice in the capsule set"
        )
    return run_id


def _read_receipt_lines(data: bytes) -> tuple[list[dict[str, Any]], int]:
    """``(receipts, unreadable)``: the lines that are a JSON object, and how many
    others there are (a torn write, disk damage). The signed hash covers them all."""
    receipts: list[dict[str, Any]] = []
    unreadable = 0
    for line in data.splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            record = None
        if isinstance(record, dict):
            receipts.append(record)
        else:
            unreadable += 1
    return receipts, unreadable


def _count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for _ in path.read_bytes().splitlines() if _)


# ---------------------------------------------------------------------------
# ADR-0011 Amendment 1 — a bundle may carry a capsule SET
# ---------------------------------------------------------------------------

#: The curation record ADR-0239 D5 requires, written as a bundle file rather
#: than a manifest key. Its digest lands in ``artifacts[]`` and is therefore
#: covered by ``manifest_hash``, so it cannot be stripped without breaking
#: verification — which is what D5 actually asks for. A manifest key would have
#: meant editing three live copies of a schema that is
#: ``additionalProperties: false`` at the root, to gain a property an artifact
#: entry already makes tamper-evident. A file is also visible to a human who
#: opens the ZIP, which a manifest key is not.
CURATION_FILENAME = "curation.json"


@dataclass(frozen=True)
class CapsulePlan:
    """What an export signs for one capsule, worked out without signing anything."""

    run_id: str
    #: The digest the run statement signs: the capsule without *left_out*.
    capsule_hash: str
    #: The predicate type of each statement signed for this capsule.
    statements: tuple[str, ...]
    #: Files the seal does not cover, which the bundle names and does not carry.
    left_out: tuple[str, ...]


class _SignsNothing(LocalSigner):
    """The signer of a builder that only plans: it holds no key, so nothing is read or made."""

    def __init__(self) -> None:
        pass

    def sign(self, data: bytes) -> bytes:
        raise RuntimeError("a plan signs nothing")


def plan_capsule_set(
    capsule_dirs: Sequence[Path], *, require_seal: bool = False
) -> dict[Path, CapsulePlan | Exception]:
    """What :class:`CapsuleSetBundleBuilder` would sign for each capsule, or why it refuses it.

    Runs the builder's own checks and writes nothing. The export policy is **not** evaluated:
    its decision is recorded in the audit log, so it belongs to an export. Keyed by the
    resolved directory.
    """
    builder = CapsuleSetBundleBuilder(
        capsule_dirs, _SignsNothing(), Path(os.devnull), require_seal=require_seal
    )
    return builder.plan()


class CapsuleSetBundleBuilder(EvidenceBundleBuilder):
    """One Evidence Bundle over **several** capsules (ADR-0011 Amendment 1).

    The bundle format already permitted this before any code did:
    ``evidence-bundle.schema.json`` defines ``subject`` as
    ``oneOf[Subject, array<Subject> minItems:2]``. So this is an implementation
    of the shipped format, not a change to it, and the shipped ``nova verify``
    reads such a bundle unmodified — it works off ``artifacts[]`` and
    ``manifest_hash`` and never consults ``subject`` at all.

    **Why one bundle rather than N.** A cart of twelve items exported as twelve
    bundles hands the recipient twelve things to verify and cross-check, bound
    by a thirteenth artifact describing the set — and *"a third top-level format
    beyond Run Capsule and Evidence Bundle"* is an explicit anti-pattern in this
    project. One signed artifact with N subjects is what in-toto Statement v1
    already models, and what a recipient can check in one step.

    A **one-capsule** set is not a set: the schema's array form starts at two,
    and a single-capsule export *is* an ordinary bundle. Constructing this with
    one capsule therefore produces byte-identical output to
    :class:`EvidenceBundleBuilder`.
    """

    def __init__(
        self,
        capsule_dirs: Sequence[Path],
        signer: LocalSigner,
        output_path: Path,
        allow_unsafe_skips: bool = False,
        actor: str = "cli",
        curation: dict[str, Any] | None = None,
        require_seal: bool = False,
        expected_roots: Mapping[Path, str] | None = None,
        workspace: Path | None = None,
        population: Sequence[str] | None = None,
        exported_by: str | None = None,
        authority: str | None = None,
    ) -> None:
        """*expected_roots*: the Merkle root each capsule had when the caller resolved it.

        A copy with another root, or a capsule that has no root here, raises
        :class:`CapsuleChangedError` before anything is signed, so a digest in *curation*
        always names what the bundle carries.

        *population*: every run ID in scope. The bundle then carries ``selection.json``,
        which names the runs it holds and the ones it leaves out
        (:mod:`novafabric.evidence.selection`). :meth:`build` raises
        :class:`~novafabric.evidence.selection.SelectionError` before anything is signed
        when a capsule is not in it. *exported_by* and *authority* are recorded there as
        the exporter's unchecked words. Experimental.
        """
        ordered = self._normalize(capsule_dirs)
        super().__init__(
            capsule_dir=ordered[0],
            signer=signer,
            output_path=output_path,
            allow_unsafe_skips=allow_unsafe_skips,
            actor=actor,
            require_seal=require_seal,
            workspace=workspace,
        )
        self._capsule_dirs = ordered
        self._curation = curation
        self._population = None if population is None else tuple(population)
        self._stated = {"exported_by": exported_by, "authority": authority}
        #: What ``selection.json`` says, once built. ``None`` without a *population*.
        self.selection: BundleSelection | None = None
        if expected_roots is not None:
            self._expected_roots = {
                resolve_capsule_root(Path(d), operation=_OPERATION): root
                for d, root in expected_roots.items()
            }

    @staticmethod
    def _normalize(capsule_dirs: Sequence[Path]) -> tuple[Path, ...]:
        """Resolve, reject an empty set, and reject duplicates.

        An empty set is refused because a bundle of nothing that verifies is a
        trap: it carries a valid signature over no evidence, and reads as an
        export that succeeded.

        Duplicates are refused rather than de-duplicated. The same capsule under
        two paths would appear twice in ``subject`` with one digest, and a
        recipient counting subjects would over-count the evidence. Silently
        collapsing them would instead hide that the caller's selection was
        wrong.
        """
        resolved = [resolve_capsule_root(Path(d), operation=_OPERATION) for d in capsule_dirs]
        if not resolved:
            raise CapsuleValidationError(
                "an evidence bundle needs at least one capsule; a bundle of nothing "
                "still carries a valid signature and reads as a successful export"
            )
        seen: dict[Path, int] = {}
        for index, path in enumerate(resolved):
            if path in seen:
                raise CapsuleValidationError(
                    f"capsule {path.name} appears twice in the set (positions "
                    f"{seen[path]} and {index}); a repeated subject over-counts the "
                    "evidence a recipient thinks they have"
                )
            seen[path] = index
        return tuple(resolved)

    def build(self) -> Path:
        # One capsule is not a set — the schema's array form begins at two, and
        # an ordinary bundle is the correct artifact for a single capsule.
        extras = (self._curation, self._population)
        if len(self._capsule_dirs) == 1 and extras == (None, None):
            return super().build()

        # Validate EVERY capsule before writing anything. A half-written
        # evidence bundle is worse than none: it is a signed artifact whose
        # contents do not match what the operator asked to export.
        for capsule_dir in self._capsule_dirs:
            self._validate_capsule(capsule_dir)
        run_ids = _set_member_run_ids(self._capsule_dirs)
        if self._population is not None:
            self.selection = declare_selection(self._population, run_ids, **self._stated)

        self._run_policy_gate(self._capsule_dirs)

        with tempfile.TemporaryDirectory(dir=self._workspace) as raw_tmp:
            staging = Path(raw_tmp) / "bundle"
            staging.mkdir()

            attestations: list[dict[str, Any]] = []
            signatures: list[dict[str, Any]] = []
            subjects: list[dict[str, Any]] = []

            for capsule_dir, run_id in zip(self._capsule_dirs, run_ids, strict=True):
                capsule_rel = f"run-capsule/{run_id}"
                lineage_rel = f"lineage-subgraph/{run_id}"
                copy = self._stage_capsule_copy(staging, capsule_dir, capsule_rel)
                self._stage_lineage_subgraph(staging, copy, lineage_rel)
                att, sig = self._stage_attestations_and_signatures(
                    staging, copy, lineage_rel, name_prefix=run_id
                )
                attestations.extend(att)
                signatures.extend(sig)
                subjects.append({
                    "kind": "run-capsule",
                    "run_id": run_id,
                    "capsule_hash": _capsule_hash(copy),
                    "capsule_path_in_bundle": f"{capsule_rel}/",
                })

            self._stage_schemas(staging)
            self._stage_readme(staging)
            if self._curation is not None:
                (staging / CURATION_FILENAME).write_text(
                    json.dumps(self._curation, indent=2, sort_keys=True)
                )
            if self.selection is not None:
                (staging / SELECTION_FILENAME).write_text(
                    self.selection.to_json(), encoding="utf-8"
                )
                (staging / "README.md").write_text(
                    readme_section(self.selection) + VERIFIER_INSTRUCTIONS
                )

            manifest = self._build_set_manifest(staging, subjects, attestations, signatures)
            self._seal_members(staging, manifest)
            (staging / "manifest.json").write_text(
                json.dumps(manifest, indent=2, sort_keys=True)
            )
            self._zip_staging(staging)
        return self._output_path

    def plan(self) -> dict[Path, CapsulePlan | Exception]:
        """See :func:`plan_capsule_set`."""
        from novafabric.compliance.export._seal_guard import (  # noqa: PLC0415
            CapsuleSealInvalidError,
        )

        plans: dict[Path, CapsulePlan | Exception] = {}
        run_ids: list[str] = []
        for capsule_dir in self._capsule_dirs:
            try:
                self._validate_capsule(capsule_dir)
                run_id = _set_member_run_id(capsule_dir, run_ids)
                plans[capsule_dir] = _plan_capsule(capsule_dir, run_id)
            except (
                CapsuleEntryError,
                CapsuleSealInvalidError,
                CapsuleValidationError,
                UnsafeSkipsError,
                yaml.YAMLError,
            ) as exc:
                plans[capsule_dir] = exc
                continue
            run_ids.append(run_id)
        return plans

    def _build_set_manifest(
        self,
        staging: Path,
        subjects: list[dict[str, Any]],
        attestations: list[dict[str, Any]],
        signatures: list[dict[str, Any]],
    ) -> dict[str, Any]:
        artifacts: list[dict[str, Any]] = []
        attested = {a["path"] for a in attestations}
        for path in sorted(staging.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(staging).as_posix()
            if rel == "manifest.json":
                continue
            entry: dict[str, Any] = {
                "path": rel,
                "size_bytes": path.stat().st_size,
                "media_type": _media_type_for(rel),
                "sha256": _sha256_file(path),
            }
            covered_by = [p for p in _covered_by_for(rel, subjects) if p in attested]
            if covered_by:
                entry["covered_by"] = covered_by
            artifacts.append(entry)

        schemas_meta = [
            {"name": p.name, "version": "0.1.0", "sha256": _sha256_file(p)}
            for p in sorted((staging / "schemas").iterdir())
        ]

        manifest: dict[str, Any] = {
            "schema_version": "0.1.0",
            "bundle_id": new_ulid(),
            "created_at": _now_iso(),
            "created_by": {"name": "novafabric", "version": NF_VERSION},
            # `subject` is oneOf[Subject, array minItems:2]: two or more take the
            # array form; a curated ONE-capsule bundle (the curation record makes
            # it reach here) takes the single-object form. A 1-element array
            # matches neither arm of the schema.
            "subject": subjects if len(subjects) >= 2 else subjects[0],
            "bundle_format": "zip",
            "artifacts": artifacts,
            "attestations": attestations,
            "signatures": signatures,
            "schemas": schemas_meta,
            "verifier_instructions": VERIFIER_INSTRUCTIONS,
        }
        manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
        return manifest


def _plan_capsule(capsule_dir: Path, run_id: str) -> CapsulePlan:
    """The plan for a capsule that passed ``_validate_capsule``, whose proof the seal covers."""
    from novafabric.compliance.export._seal_guard import files_outside_seal  # noqa: PLC0415

    left_out = tuple(item.path for item in files_outside_seal(capsule_dir))
    # The same statements, in the same order, as _stage_attestations_and_signatures.
    statements = [PREDICATE_RUN, PREDICATE_REDACTION, PREDICATE_LINEAGE]
    energy = "energy-receipts.jsonl"
    if energy not in left_out and (capsule_dir / energy).exists():
        statements.append(PREDICATE_ENERGY)
    return CapsulePlan(
        run_id=run_id,
        capsule_hash=capsule_root(
            capsule_dir, exclude=lambda p: p.relative_to(capsule_dir).as_posix() in left_out
        ),
        statements=tuple(statements),
        left_out=left_out,
    )


def _covered_by_for(rel: str, subjects: list[dict[str, Any]]) -> list[str]:
    """Which attestation envelopes cover *rel*, for a capsule-set bundle.

    Per-capsule, because in a set the answer depends on *which* capsule the file
    belongs to. Getting this wrong would tell a verifier that a file is attested
    by an envelope over a different capsule — a worse failure than omitting the
    hint, so the mapping is derived from the staged path rather than guessed.
    """
    for subject in subjects:
        run_id = subject["run_id"]
        if rel == f"run-capsule/{run_id}/redaction-proof.json":
            return [
                f"attestations/{run_id}/run.intoto.json",
                f"attestations/{run_id}/redaction.intoto.json",
            ]
        if rel.startswith(f"run-capsule/{run_id}/"):
            return [f"attestations/{run_id}/run.intoto.json"]
        if rel.startswith(f"lineage-subgraph/{run_id}/"):
            return [f"attestations/{run_id}/lineage.intoto.json"]
    return []
