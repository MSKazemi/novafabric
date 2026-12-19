"""An Evidence Bundle has one reading: every byte belongs to a listed member or the index.

ZIP lets an archive carry bytes a given reader skips, and states most member facts twice
(the header in front of the data and the central directory). The verifier accepts neither
unaccounted bytes nor two statements that differ.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path

import pytest
import yaml
from _bundle_layout import (
    _ADDED,
    _DISAGREE,
    _LOCAL_FIELDS,
    _OUTSIDE,
    _directory,
    _insert,
    _second_member,
)
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.bundle import EvidenceBundleBuilder
from novafabric.evidence.bundle_verify import verify_bundle_archive
from novafabric.evidence.signing import LocalSigner, generate_keypair


@pytest.fixture(scope="module")
def bundle(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("one-reading")
    capsule = root / "run-one"
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "outputs" / "stdout.txt").write_text("hello\n" * 20)
    (capsule / "env.lock").write_text("python=3.13\n")
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "run-one", "status": "success", "command": ["true"]})
    )
    (capsule / "redaction-proof.json").write_text(json.dumps({
        "findings": [], "unsafe_skips": [], "proof_id": "p1", "chain_hash": "sha256:" + "a" * 64,
        "findings_count": {"total": 0}, "scanner": {"name": "test"},
    }))
    for name in ("trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl", "assets.jsonl"):
        (capsule / name).write_text("")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        private, _ = generate_keypair(root / "keys")
        return EvidenceBundleBuilder(capsule, LocalSigner(private), root / "b.zip").build()
    finally:
        mp.undo()


def _problems(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        outcome = verify_bundle_archive(zf)
    assert outcome.ok is not bool(outcome.container_problems) or outcome.problems()
    return outcome.container_problems


@pytest.mark.parametrize("name", list(_ADDED))
def test_added_bytes_are_refused(bundle: Path, name: str) -> None:
    change, reason = _ADDED[name]

    problems = _problems(change(bundle.read_bytes()))

    assert [p for p in problems if p.startswith(reason)], problems


@pytest.mark.parametrize("field", list(_LOCAL_FIELDS))
def test_a_member_header_that_differs_from_the_directory_is_refused(
    bundle: Path, field: str
) -> None:
    data = bytearray(bundle.read_bytes())
    data[_second_member(bytes(data)) + _LOCAL_FIELDS[field]] ^= 0x01

    problems = _problems(bytes(data))

    assert [p for p in problems if p.startswith(_DISAGREE)], problems


def test_bytes_hidden_inside_a_compressed_stream_are_refused(bundle: Path) -> None:
    data = bundle.read_bytes()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        member = next(i for i in zf.infolist() if i.compress_type == zipfile.ZIP_DEFLATED)
    start = member.header_offset
    lengths = struct.unpack("<HH", data[start + 26 : start + 30])
    after = start + 30 + sum(lengths) + member.compress_size
    grown = bytearray(_insert(data, after, b"other"))
    size = struct.pack("<I", member.compress_size + 5)
    grown[start + 18 : start + 22] = size
    p = _directory(bytes(grown))
    while struct.unpack("<I", grown[p + 42 : p + 46])[0] != start:
        p += 46 + sum(struct.unpack("<HHH", grown[p + 28 : p + 34]))
    grown[p + 20 : p + 24] = size

    problems = _problems(bytes(grown))

    assert [p for p in problems if p.startswith(_OUTSIDE)], problems


def _rewritten(data: bytes, *, stream: bool) -> bytes:
    """The same members written again, as another tool would."""

    class _Unseekable(io.BytesIO):
        def seek(self, *args: int) -> int:
            raise OSError("unseekable")

        def tell(self) -> int:
            raise OSError("unseekable")

    out = _Unseekable() if stream else io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            if not stream:
                info.extra = struct.pack("<HH4s", 0x5455, 4, b"time")
            dst.writestr(info, src.read(info), compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


@pytest.mark.parametrize("stream", [True, False], ids=["data-descriptors", "extra-fields"])
def test_a_bundle_rewritten_by_another_tool_is_told_to_export_again(
    bundle: Path, stream: bool
) -> None:
    problems = _problems(_rewritten(bundle.read_bytes(), stream=stream))

    assert problems and all("export it again" in p for p in problems), problems


def test_a_bundle_as_built_has_one_reading(bundle: Path) -> None:
    """Regression pin: passes without the check; fails if the check refuses a built bundle."""
    with zipfile.ZipFile(bundle) as zf:
        outcome = verify_bundle_archive(zf)

    assert outcome.container_problems == [] and outcome.ok, outcome.problems()


def test_nova_verify_names_the_reason_and_fails(bundle: Path, tmp_path: Path) -> None:
    changed = tmp_path / "changed.zip"
    changed.write_bytes(bundle.read_bytes() + b"other")

    result = CliRunner().invoke(app, ["verify", str(changed)], env={"COLUMNS": "200"})

    assert result.exit_code != 0, result.output
    assert _OUTSIDE in result.output
