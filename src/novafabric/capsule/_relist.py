"""Keep ``evidence_digests`` true when a command of ours rewrites a file it lists.

An unsealed capsule's ``capsule.yaml`` lists each evidence file's digest, and
maker-checker verification reads the files against it. A command that rewrites one
lists it again, but only when the file matched its entry before the write: a file
changed by anything else stays one that verification reports. The one exception is
:func:`explained_by_redaction`, which takes the word of an unsigned redaction proof,
so its callers name what they accepted. A sealed capsule is never changed here; its
writers refuse it, or unseal it, which takes the list out.

The new ``capsule.yaml`` is not the one an earlier proposal signed, so the capsule
has to be proposed again.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import yaml

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._capsule_manifest import parse_manifest_bytes
from novafabric._decode_error import without_document
from novafabric._oneline import visible

from ._dir_lock import directory_key, held_directories
from ._manifest_write import (
    MANIFEST_NAME,
    ManifestWriteError,
    capsule_containing,
    is_sealed,
    write_capsule_manifest,
)

_log = logging.getLogger(__name__)

_KEY = "evidence_digests"
_PROOF = "redaction-proof.json"
_EMPTY = "sha256:" + hashlib.sha256(b"").hexdigest()
#: Longest wait for another of our writers of the same capsule; then the write goes on.
_LOCK_WAIT_S = 10.0
#: The name of a stored media blob: the digest of its bytes.
_BLOB_REF = re.compile(r"outputs/([0-9a-f]{64})\.[a-z0-9]{1,16}")
#: Most ``unsafe_skips`` of one proof put into output.
MAX_SHOWN_SKIPS = 100


class RelistError(Exception):
    """The files were written and ``evidence_digests`` could not be updated."""


@contextmanager
def relist_lock(capsule_dir: Path) -> Iterator[None]:
    """One of our writers at a time checks, rewrites and lists a capsule's files again.

    Without it, one writer checks a file between another's append and its new entry,
    and neither lists the file that results. The lock is on the capsule directory, so
    no file is added to it. It is the same lock as
    :func:`~novafabric.eval.score_store.score_turn`, and a thread that has either takes
    this one without waiting. Where the directory cannot be locked (Windows, some
    filesystems), or another holds it past the wait, the block runs unlocked.
    """
    try:
        import fcntl  # noqa: PLC0415 - not on Windows

        fd = os.open(capsule_dir, os.O_RDONLY)
    except (ImportError, OSError):
        yield
        return
    try:
        key = directory_key(fd)
        held = held_directories()
        if key in held:  # flock on a second descriptor would wait for this thread
            yield
            return
        deadline = time.monotonic() + _LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.add(key)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    _log.warning(
                        "%s: another writer held it for over %g s; writing unlocked",
                        visible(str(capsule_dir)),
                        _LOCK_WAIT_S,
                    )
                    break
                time.sleep(0.01)
            except OSError:  # no directory locks on this filesystem
                break
        try:
            yield
        finally:
            held.discard(key)  # not there on entry, so only what was added here
    finally:
        os.close(fd)


def listed_digests(capsule_dir: Path) -> dict[str, str]:
    """``{file: sha256}`` of the unsealed capsule's ``evidence_digests``; else empty.

    Empty too for a ``capsule.yaml`` that cannot be read as a manifest: nothing is
    listed again from one that verification refuses.
    """
    if is_sealed(capsule_dir):
        return {}
    entries = _entries(capsule_dir)[1]
    return {
        rel: entry["sha256"]
        for rel, entry in entries.items()
        if isinstance(entry, dict) and isinstance(entry.get("sha256"), str)
    }


def _entries(capsule_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """``(manifest, its evidence_digests)``; both empty when there is no usable list."""
    try:
        data = read_capsule_file(
            capsule_dir, MANIFEST_NAME, operation="evidence digests", max_bytes=16 * 1024 * 1024
        )
        manifest = parse_manifest_bytes(MANIFEST_NAME, data, unique_keys=True)
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError):
        return {}, {}
    if not isinstance(manifest, dict):
        return {}, {}
    entries = manifest.get(_KEY)
    if not isinstance(entries, dict) or not all(isinstance(rel, str) for rel in entries):
        return {}, {}
    return manifest, entries


def _differences(capsule_dir: Path, listed: Mapping[str, str]) -> tuple[set[str], set[str]]:
    """``(changed, missing)`` among the files of *listed*."""
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        evidence_file_differences,
    )

    changed, missing = evidence_file_differences(
        capsule_dir, {rel: {"sha256": digest} for rel, digest in listed.items()}
    )
    return set(changed), set(missing)


def matching_entries(capsule_dir: Path, rels: Iterable[str] | None = None) -> dict[str, str]:
    """The listed files among *rels* (all, when None) that are as listed now.

    Call before the write, and give the result to :func:`relist` after it.
    """
    listed = listed_digests(capsule_dir)
    if rels is not None:
        wanted = set(rels)
        listed = {rel: digest for rel, digest in listed.items() if rel in wanted}
    changed, missing = _differences(capsule_dir, listed)
    return {rel: d for rel, d in listed.items() if rel not in changed and rel not in missing}


def stale_entries(capsule_dir: Path) -> tuple[str, ...]:
    """The listed files of an unsealed capsule that are not as listed."""
    changed, missing = _differences(capsule_dir, listed_digests(capsule_dir))
    return tuple(sorted(changed | missing))


def explained_by_redaction(capsule_dir: Path, proof: Mapping[str, Any]) -> dict[str, str]:
    """Listed files that differ only as *proof*, an earlier redaction's, records.

    Releases that did not list a rewritten file again left its old entry behind. Such
    an entry is accounted for when *proof* says it redacted exactly the listed bytes
    into exactly the bytes on disk (or removed them). The proof file itself is
    accounted for only when every other listed file is, and either nothing but
    ``unsafe_skips`` was added to the listed proof, or *proof* is one that
    ``nova redact`` wrote (it has no ``residual_check``) from the listed bytes.

    A proof records the last redaction only, so a file redacted by one run and then
    scanned by another is not accounted for. The proof is not signed, and marks added
    to it by hand cannot be told from those of ``nova redact``: a caller names every
    file returned and shows :func:`shown_skips` of the proof.
    """
    listed = listed_digests(capsule_dir)
    changed, missing = _differences(capsule_dir, listed)
    if not changed and not missing:
        return {}
    recorded = proof.get("targets")
    targets = [
        t
        for t in (recorded if isinstance(recorded, list) else [])
        if isinstance(t, dict) and t.get("skipped") is False and isinstance(t.get("ref"), str)
    ]
    by_ref = {t["ref"]: t for t in targets}
    explained: dict[str, str] = {}
    for rel in changed - {_PROOF}:
        target = by_ref.get(rel)
        if (
            target is not None
            and target.get("hash_before_redaction") == listed[rel]
            and target.get("hash_after_redaction") == _sha256_of(capsule_dir, rel)
        ):
            explained[rel] = listed[rel]
    for rel in missing - {_PROOF}:
        # By digest: the name of a removed file may itself be what was redacted.
        if any(
            t.get("hash_before_redaction") == listed[rel]
            and t.get("hash_after_redaction") == _EMPTY
            for t in targets
        ):
            explained[rel] = listed[rel]
    if _PROOF not in changed or (changed | missing) - set(explained) - {_PROOF}:
        return explained
    named = [t for t in targets if t["ref"] in listed and t["ref"] != _PROOF]
    if _only_skips_added(proof, listed[_PROOF]) or (
        "residual_check" not in proof
        and named
        and all(t.get("hash_before_redaction") == listed[t["ref"]] for t in named)
    ):
        explained[_PROOF] = listed[_PROOF]
    return explained


def moved_by_redaction(capsule_dir: Path, proof: Mapping[str, Any]) -> tuple[str, ...]:
    """Unlisted media blobs that *proof* records as made from a listed file now gone.

    A redaction moves a rewritten blob to the name of its new bytes. When it could not
    write the list, the new name is in no entry. It is taken only if the file holds
    the bytes its name and *proof* say, and *proof* made them from the listed digest
    of a file that is missing. The proof is not signed: a caller names these files.
    """
    listed = listed_digests(capsule_dir)
    missing = _differences(capsule_dir, listed)[1]
    gone = {listed[rel] for rel in missing}
    recorded = proof.get("targets")
    moved: set[str] = set()
    for target in recorded if gone and isinstance(recorded, list) else []:
        if not isinstance(target, dict) or target.get("skipped") is not False:
            continue
        ref, before = target.get("ref"), target.get("hash_before_redaction")
        match = _BLOB_REF.fullmatch(ref) if isinstance(ref, str) else None
        if match is None or ref in listed or not isinstance(before, str) or before not in gone:
            continue
        current = _sha256_of(capsule_dir, match[0])
        if current == f"sha256:{match[1]}" == target.get("hash_after_redaction"):
            moved.add(match[0])
    return tuple(sorted(moved))


def carried_forward(
    proof: Mapping[str, Any], earlier: Mapping[str, Any], accounted: Mapping[str, str]
) -> dict[str, Any]:
    """*proof* with what *earlier* recorded of the files it accounts for.

    A proof holds one redaction. Until those files are listed again, the earlier one
    is all that ties a listed digest to the bytes on disk, so the proof that replaces
    it keeps their digest from before redaction. *accounted* is what
    :func:`explained_by_redaction` returned, and each name from
    :func:`moved_by_redaction` with ``""``. A blob that this redaction moved again
    keeps the digest from before the first move, as no entry lists the one in between.
    Only the digests, flags and known kinds of a target are taken over: *earlier* is
    not signed.
    """
    from novafabric.capture.secrets import (  # noqa: PLC0415
        ARTIFACT_SCAN_TARGETS,
        SCAN_TARGETS,
        recompute_chain_hash,
    )

    kinds = {kind for _, kind in (*SCAN_TARGETS, *ARTIFACT_SCAN_TARGETS)}
    kinds |= {"input-artifact", "output-artifact", "capsule-file"}

    recorded = earlier.get("targets")
    old = [
        t
        for t in (recorded if isinstance(recorded, list) else [])
        if isinstance(t, dict)
        and t.get("skipped") is False
        and isinstance(t.get("ref"), str)
        and isinstance(t.get("hash_before_redaction"), str)
    ]
    old_by_ref = {t["ref"]: t for t in old}
    removed = {
        t["hash_before_redaction"]: t for t in old if t.get("hash_after_redaction") == _EMPTY
    }
    targets = [dict(t) for t in proof.get("targets", [])]
    by_ref = {t["ref"]: t for t in targets}
    #: Digest a blob had when this redaction read it -> the one before the earlier.
    first: dict[str, str] = {}
    for rel, listed in accounted.items():
        target = by_ref.get(rel)
        # By digest too: the name of a removed file may itself be what was redacted.
        before = old_by_ref.get(rel) or (None if target else removed.get(listed))
        if before is None:
            continue
        if target is not None:
            if _BLOB_REF.fullmatch(rel):
                first[target["hash_before_redaction"]] = before["hash_before_redaction"]
            target["hash_before_redaction"] = before["hash_before_redaction"]
        elif before.get("hash_after_redaction") == _EMPTY:
            kind = before.get("kind")
            targets.append({
                "kind": kind if isinstance(kind, str) and kind in kinds else "capsule-file",
                "ref": before["ref"],
                "bytes_scanned": 0,
                "findings_count": 0,
                "skipped": False,
                "binary": before.get("binary") is True,
                "hash_before_redaction": before["hash_before_redaction"],
                "hash_after_redaction": _EMPTY,
            })
    for target in targets:
        ref = target["ref"]
        if ref not in old_by_ref and ref not in accounted and _BLOB_REF.fullmatch(ref):
            read = target["hash_before_redaction"]
            target["hash_before_redaction"] = first.get(read, read)
    return recompute_chain_hash({**proof, "targets": targets})


def _only_skips_added(proof: Mapping[str, Any], listed: str) -> bool:
    """Whether *proof* without ``unsafe_skips`` is, byte for byte, the listed proof."""
    from novafabric.capture.secrets import recompute_chain_hash  # noqa: PLC0415

    if "unsafe_skips" not in proof:
        return False
    try:
        before = recompute_chain_hash({k: v for k, v in proof.items() if k != "unsafe_skips"})
        data = json.dumps(before, indent=2).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return False
    return "sha256:" + hashlib.sha256(data).hexdigest() == listed


def _sha256_of(capsule_dir: Path, rel: str) -> str | None:
    entry = _entry_of(capsule_dir, rel)
    return None if entry is None else str(entry["sha256"])


def _entry_of(capsule_dir: Path, rel: str) -> dict[str, Any] | None:
    """The entry finalize would write for *rel* now; None when it is not a regular file."""
    from novafabric.capture.finalize import _digest_entry  # noqa: PLC0415

    if not os.path.lexists(capsule_dir / rel):
        return None
    try:
        return _digest_entry(capsule_dir, rel)
    except (OSError, ValueError):
        return None


def relist(
    capsule_dir: Path, before: Mapping[str, str], *, created: Iterable[str] = ()
) -> tuple[str, ...]:
    """List the files of *before* again as they are now; return those whose entry changed.

    *before* is from :func:`matching_entries` or :func:`explained_by_redaction`. A file
    that is gone loses its entry. *created* names files the caller has just made, to
    be listed. Nothing is added to a capsule that lists no ``evidence_digests``.

    Raises:
        RelistError: the files are written and ``capsule.yaml`` is as it was.
    """
    if is_sealed(capsule_dir):
        return ()
    manifest, old = _entries(capsule_dir)
    if not manifest or _KEY not in manifest:
        return ()
    new = dict(old)
    for rel, digest in before.items():
        key: str | None = rel
        if rel not in new:
            # A secret in the file's name was masked in capsule.yaml with the rest.
            key = next(
                (
                    name
                    for name, entry in new.items()
                    if name not in before
                    and isinstance(entry, dict)
                    and entry.get("sha256") == digest
                    and not os.path.lexists(capsule_dir / name)
                ),
                None,
            )
        if key is None:
            continue
        current = _entry_of(capsule_dir, key)
        if current is not None:
            new[key] = current
        elif not os.path.lexists(capsule_dir / key):
            del new[key]
        # else: something that is no regular file is there now; the old entry stays.
    for rel in created:
        current = _entry_of(capsule_dir, rel)
        if current is not None:
            new[rel] = current
    changed = tuple(sorted(rel for rel in {*old, *new} if old.get(rel) != new.get(rel)))
    if changed:
        _write(capsule_dir, {**manifest, _KEY: new})
    return changed


def _write(capsule_dir: Path, manifest: dict[str, Any]) -> None:
    """Replace the digest block of ``capsule.yaml``, leaving every other byte."""
    from ._unseal import UnsealError, _cut_digests  # noqa: PLC0415

    try:
        cut = _cut_digests(capsule_dir)
        if cut is None:
            raise RelistError(f"{MANIFEST_NAME} cannot be read")
        rest, _, offset = cut
        data = rest.encode("utf-8")
        block = yaml.dump({_KEY: manifest[_KEY]}, allow_unicode=True).encode("utf-8")
        text = (data[:offset] + block + data[offset:]).decode("utf-8")
        if parse_manifest_bytes(MANIFEST_NAME, text.encode("utf-8"), unique_keys=True) != manifest:
            raise RelistError(f"{_KEY} cannot be replaced without changing the rest")
        write_capsule_manifest(capsule_dir, text)
    except (UnsealError, ManifestWriteError, OSError, ValueError, yaml.YAMLError) as exc:
        raise RelistError(str(exc)) from without_document(exc)


def shown_names(files: Iterable[str]) -> list[str]:
    """Every name of *files*, fit for output: a secret in a name is masked."""
    from novafabric.capture.secrets import redact_identifiers  # noqa: PLC0415

    return sorted(visible(str(redact_identifiers(name))) for name in files)


def shown_skips(proof: Mapping[str, Any]) -> list[dict[str, str]]:
    """The ``unsafe_skips`` of *proof*, fit for output: masked, then cut."""
    from novafabric.capture.secrets import (  # noqa: PLC0415
        redact_identifiers,
        redact_secrets_in_text,
    )

    skips = proof.get("unsafe_skips")
    result = []
    for skip in (skips if isinstance(skips, list) else [])[:MAX_SHOWN_SKIPS]:
        entry = skip if isinstance(skip, dict) else {}
        fields = {
            name: str(redact_identifiers(str(entry.get(name, ""))))
            for name in ("finding_id", "rule_id", "decided_by", "decided_at")
        }
        fields["rationale"] = redact_secrets_in_text(str(entry.get("rationale", "")))
        result.append({name: visible(value)[:200] for name, value in fields.items()})
    return result


def shown(files: Iterable[str], limit: int = 10) -> str:
    """*files* for one line of output."""
    names = list(files)
    more = f" (+{len(names) - limit} more)" if len(names) > limit else ""
    return f"{', '.join(map(visible, names[:limit]))}{more}"


@contextmanager
def relisted(path: Path) -> Iterator[None]:
    """Around a write of *path*: list it again if its capsule listed it and it matched.

    Writers of a listed file take turns (:func:`relist_lock`). The write is never
    failed for it: what cannot be listed again is logged, and verification then
    reports the file.
    """
    capsule_dir = capsule_containing(path.parent)
    rel = ""
    if capsule_dir is not None:
        rel = (Path(os.path.realpath(path.parent)) / path.name).relative_to(
            capsule_dir
        ).as_posix()
    # A file that is not listed, as during a capture, takes no lock.
    if capsule_dir is None or rel not in listed_digests(capsule_dir):
        yield
        return
    with relist_lock(capsule_dir):
        before = matching_entries(capsule_dir, [rel])
        yield
        if before:
            _relist_and_log(capsule_dir, before, path)


def _relist_and_log(capsule_dir: Path, before: Mapping[str, str], path: Path) -> None:
    try:
        if relist(capsule_dir, before):
            _log.warning(
                "%s was rewritten and capsule.yaml's evidence_digests lists it again: "
                "an earlier proposal or approval no longer covers this capsule",
                visible(str(path)),
            )
    except RelistError as exc:
        _log.warning("evidence_digests of %s not updated: %s", visible(str(path)), exc)
