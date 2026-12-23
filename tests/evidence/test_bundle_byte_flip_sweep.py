"""Change ONE byte of a signed Evidence Bundle, at every offset: what still verifies, and why.

A bundle that verifies must be the bytes that were signed. This flips single bytes of a
small bundle and asks the shared verifier (the one behind ``nova verify`` and the
evidence routes) for its verdict. A flip that still verifies is named by the ZIP field it
sits in, and must either be impossible to see through any reader or be written down here
with the reason it cannot matter (``IGNORABLE``). The signatures cover what each member
unpacks to, not its compressed bytes, so a data flip may verify only when every member,
the run and the signers are unchanged.

Coverage: every header, directory and end-record offset with three patterns (all bits,
lowest bit, highest bit); all eight single-bit flips of the directory fields most likely
to be ignored and of the last byte of every member's data; every Nth data byte. Set
``NOVA_BYTE_FLIP_EXHAUSTIVE=1`` to flip every offset of every data byte too (minutes).
"""

from __future__ import annotations

import io
import json
import os
import stat
import struct
import zipfile
from pathlib import Path

import pytest
import yaml

from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.serve.evidence_verify import BundleCheck, verify_bundle_handle

RUN_ID = "01HBYTEFLIPSWEEP0000000000"
EXHAUSTIVE = os.environ.get("NOVA_BYTE_FLIP_EXHAUSTIVE") == "1"
DATA_STRIDE = 1 if EXHAUSTIVE else 7
PATTERNS = (0xFF, 0x01, 0x80)
BITS = tuple(1 << n for n in range(8))

# (field name, byte width) of each ZIP structure, in file order.
LOCAL = [
    ("sig", 4), ("version_needed", 2), ("flags", 2), ("method", 2), ("mod_time", 2),
    ("mod_date", 2), ("crc32", 4), ("compressed_size", 4), ("uncompressed_size", 4),
    ("name_len", 2), ("extra_len", 2),
]
CENTRAL = [
    ("sig", 4), ("version_made_by", 2), ("version_needed", 2), ("flags", 2), ("method", 2),
    ("mod_time", 2), ("mod_date", 2), ("crc32", 4), ("compressed_size", 4),
    ("uncompressed_size", 4), ("name_len", 2), ("extra_len", 2), ("comment_len", 2),
    ("disk_start", 2), ("internal_attrs", 2), ("external_attrs", 4), ("local_header_offset", 4),
]
EOCD = [
    ("sig", 4), ("disk", 2), ("cd_disk", 2), ("entries_this_disk", 2), ("entries_total", 2),
    ("cd_size", 4), ("cd_offset", 4), ("comment_len", 2),
]

SPECIAL_MODE_BITS = stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX

#: Fields whose single-bit changes may still verify, and why that cannot matter.
IGNORABLE = {
    "central.version_made_by": (
        "records which program and OS wrote the entry; no reader uses it to decide what the "
        "member contains (the Unix type and mode are checked in external_attrs itself)"
    ),
    "central.disk_start": (
        "the disk a member starts on; a bundle is one file, no reader follows it, and the "
        "browser verifier's README lists it among the index fields that are accepted"
    ),
    "central.internal_attrs": (
        "a hint that the member 'looks like text'; only a line-ending conversion option of "
        "some extraction tools reads it, never the bytes that were signed"
    ),
    "central.external_attrs": (
        "the DOS attribute bytes and the Unix permission bits rwx (mode 0o777) only change "
        "who may read or run a file an extraction tool writes, not the member's content; "
        "the file type, setuid, setgid and sticky bits are refused"
    ),
    "data": (
        "deflate has many encodings of the same bytes: the unused bits after a stream's last "
        "code, or a back-reference distance that now points at another copy of the same text "
        "(seen in manifest.json, which repeats itself); the member's bytes, CRC and every "
        "signed digest are unchanged"
    ),
}


def _tiny_schemas(self: EvidenceBundleBuilder, staging: Path) -> None:
    directory = staging / "schemas"
    directory.mkdir()
    (directory / "a.schema.json").write_text('{"type": "object"}\n')
    (directory / "b.schema.json").write_text('{"type": "array"}\n')


def _capsule(root: Path) -> Path:
    capsule = root / RUN_ID
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "inputs").mkdir()
    (capsule / "outputs" / "stdout.txt").write_text("hello\n")
    (capsule / "env.lock").write_text("python=3.13\n")
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN_ID, "status": "success", "command": ["true"]})
    )
    (capsule / "redaction-proof.json").write_text(
        json.dumps({
            "findings": [], "unsafe_skips": [], "proof_id": "p1",
            "chain_hash": "sha256:" + "a" * 64, "findings_count": {"total": 0},
            "scanner": {"name": "test"},
        })
    )
    for name in ("trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (capsule / name).write_text("")
    return capsule


Label = tuple[str, int]  # (where, index within the field)


def label_offsets(raw: bytes) -> list[Label]:
    """``(<member or eocd>:<structure>.<field>, index)`` for every byte of the archive."""
    labels: list[Label] = [("?", 0)] * len(raw)

    def mark(start: int, width: int, label: str) -> int:
        for i in range(start, min(start + width, len(raw))):
            labels[i] = (label, i - start)
        return start + width

    eocd = raw.rfind(b"PK\x05\x06")
    pos = eocd
    for field, width in EOCD:
        pos = mark(pos, width, f"eocd.{field}")
    (comment_len,) = struct.unpack_from("<H", raw, eocd + 20)
    mark(pos, comment_len, "eocd.comment")
    cd_size, cd_offset = struct.unpack_from("<II", raw, eocd + 12)

    pos = cd_offset
    while pos < cd_offset + cd_size:
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", raw, pos + 28)
        (lho,) = struct.unpack_from("<I", raw, pos + 42)
        (csize,) = struct.unpack_from("<I", raw, pos + 20)  # the central size is authoritative
        name = raw[pos + 46 : pos + 46 + name_len].decode()
        for field, width in CENTRAL:
            pos = mark(pos, width, f"{name}|central.{field}")
        pos = mark(pos, name_len, f"{name}|central.name")
        pos = mark(pos, extra_len, f"{name}|central.extra")
        pos = mark(pos, comment_len, f"{name}|central.comment")
        lname, lextra = struct.unpack_from("<HH", raw, lho + 26)
        at = lho
        for field, width in LOCAL:
            at = mark(at, width, f"{name}|local.{field}")
        at = mark(at, lname, f"{name}|local.name")
        at = mark(at, lextra, f"{name}|local.extra")
        mark(at, csize, f"{name}|data")
    return labels


def _check(raw: bytes, pem: bytes) -> BundleCheck | None:
    try:
        return verify_bundle_handle(
            io.BytesIO(raw), trusted_public_pems=[pem], tsa_chain_check=lambda *_args: None
        )
    except Exception:  # noqa: BLE001 — any refusal to read the archive is a rejection
        return None


def _verifies(raw: bytes, pem: bytes) -> bool:
    check = _check(raw, pem)
    return check is not None and check.ok


def _members(raw: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


class Sweep:
    def __init__(self, raw: bytes, pem: bytes) -> None:
        self.raw, self.pem = raw, pem
        self.labels = label_offsets(raw)
        self.members = _members(raw)
        original = _check(raw, pem)
        assert original is not None
        self.run_ids = original.run_ids
        self.signers = original.outcome.signatures.signer_fingerprints

    def survivors(self, offsets: list[int], patterns: tuple[int, ...]) -> list[tuple[int, int]]:
        found = []
        for offset in offsets:
            for pattern in patterns:
                flipped = bytearray(self.raw)
                flipped[offset] ^= pattern
                if _verifies(bytes(flipped), self.pem):
                    found.append((offset, pattern))
        return found

    def same_meaning(self, offset: int, pattern: int) -> bool:
        """The flipped archive reads as the same members, run and signers."""
        flipped = bytearray(self.raw)
        flipped[offset] ^= pattern
        check = _check(bytes(flipped), self.pem)
        return (
            check is not None
            and _members(bytes(flipped)) == self.members
            and check.run_ids == self.run_ids
            and check.outcome.signatures.signer_fingerprints == self.signers
        )

    def member_names(self) -> list[str]:
        return sorted(self.members)


@pytest.fixture(scope="module")
def sweep(tmp_path_factory: pytest.TempPathFactory) -> Sweep:
    tmp = tmp_path_factory.mktemp("sweep")
    patcher = pytest.MonkeyPatch()
    patcher.setattr(EvidenceBundleBuilder, "_stage_schemas", _tiny_schemas)
    try:
        priv, pub = generate_keypair(tmp / "keys")
        out = EvidenceBundleBuilder(
            _capsule(tmp / "src"), LocalSigner(priv), tmp / "bundle.zip",
            audit_log_path=tmp / "audit.jsonl",
        ).build()
    finally:
        patcher.undo()
    return Sweep(out.read_bytes(), pub.read_bytes())


def _field(label: str) -> str:
    return label.split("|", 1)[1] if "|" in label else label


def _summary(sweep: Sweep, unexplained: list[tuple[str, int, int]]) -> set[tuple[str, int, int]]:
    """(field, byte index in the field, pattern) of each unexplained survivor, members merged."""
    return {
        (_field(label), sweep.labels[offset][1], pattern) for label, offset, pattern in unexplained
    }


def _plain_file_mode(sweep: Sweep, offset: int, pattern: int) -> bool:
    """After the flip every member is a regular file (or records no type), with no special bit."""
    flipped = bytearray(sweep.raw)
    flipped[offset] ^= pattern
    with zipfile.ZipFile(io.BytesIO(bytes(flipped))) as zf:
        modes = [i.external_attr >> 16 for i in zf.infolist()]
    return all(
        stat.S_IFMT(m) in (0, stat.S_IFREG) and not m & SPECIAL_MODE_BITS for m in modes
    )


def test_the_unmodified_bundle_verifies_and_every_byte_is_labelled(sweep: Sweep) -> None:
    assert _verifies(sweep.raw, sweep.pem) is True
    assert ("?", 0) not in sweep.labels
    assert len(sweep.raw) < 40_000  # small enough to sweep


def test_a_changed_header_directory_or_end_record_byte_never_verifies_unless_ignorable(
    sweep: Sweep,
) -> None:
    structural = [
        i for i, (label, _) in enumerate(sweep.labels) if not label.endswith("|data")
    ]
    survivors = sweep.survivors(structural, PATTERNS)
    # the fields that may survive are swept again with every single bit
    candidates = [
        i for i in structural
        if _field(sweep.labels[i][0]) in IGNORABLE
    ]
    survivors += [s for s in sweep.survivors(candidates, BITS) if s not in survivors]

    unexplained = []
    for offset, pattern in survivors:
        label, index = sweep.labels[offset]
        field = _field(label)
        if field not in IGNORABLE:
            unexplained.append((label, offset, pattern))
        elif field == "central.external_attrs" and not _plain_file_mode(sweep, offset, pattern):
            unexplained.append((label, offset, pattern))
        elif not sweep.same_meaning(offset, pattern):
            unexplained.append((label + " (meaning changed)", offset, pattern))
    summary = _summary(sweep, unexplained)
    assert not summary, "\n".join(sorted(map(str, summary)))


def test_a_changed_data_byte_never_verifies_unless_every_member_is_unchanged(sweep: Sweep) -> None:
    data = [i for i, (label, _) in enumerate(sweep.labels) if label.endswith("|data")]
    # each member's last byte (the only one holding padding bits) with every single bit,
    # and every Nth byte of the rest. Which bytes have a second encoding depends on the
    # bytes of each build (keys, times), so a survivor is judged by what it unpacks to,
    # never by its offset.
    last = {max(i for i in data if sweep.labels[i][0] == name) for name in
            {label for label, _ in sweep.labels if label.endswith("|data")}}
    probes = sorted(set(data[::DATA_STRIDE]) | last)
    survivors = sweep.survivors([i for i in probes if i not in last], (0xFF,))
    survivors += sweep.survivors(sorted(last), BITS)

    unexplained = []
    for offset, pattern in survivors:
        label, _ = sweep.labels[offset]
        if not sweep.same_meaning(offset, pattern):
            unexplained.append((label, offset, pattern))
    summary = _summary(sweep, unexplained)
    assert not summary, "\n".join(sorted(map(str, summary)))


def test_a_capsule_file_with_special_mode_bits_is_bundled_without_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(EvidenceBundleBuilder, "_stage_schemas", _tiny_schemas)
    priv, pub = generate_keypair(tmp_path / "keys")
    capsule = _capsule(tmp_path / "src")
    # Writing a file's bytes clears some of these bits, so the copy alone drops them only
    # there; an empty file, a sticky file and a setgid file nobody in the group can run keep them.
    marked = {"tool.sh": 0o6755, "empty-setuid": 0o4755, "setgid-data": 0o2644, "sticky": 0o1755}
    for name, mode in marked.items():
        path = capsule / "outputs" / name
        path.write_text("" if name.startswith("empty") else "#!/bin/sh\n")
        path.chmod(mode)
        assert stat.S_IMODE(path.stat().st_mode) == mode
    out = EvidenceBundleBuilder(
        capsule, LocalSigner(priv), tmp_path / "b.zip", audit_log_path=tmp_path / "audit.jsonl"
    ).build()

    raw = out.read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        modes = {i.filename: i.external_attr >> 16 for i in zf.infolist()}
    for name, mode in marked.items():
        (member,) = [n for n in modes if n.endswith(f"outputs/{name}")]
        assert stat.S_IMODE(modes[member]) == mode & 0o777
    assert all(m & SPECIAL_MODE_BITS == 0 for m in modes.values())
    assert _verifies(raw, pub.read_bytes())
