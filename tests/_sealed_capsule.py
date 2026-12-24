"""Really sealed capsules (local NovaSeal profile) for the sealed-write tests."""

from __future__ import annotations

import json
import os
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import yaml
from assurance_challenge import corpus
from seal._x509_pki import Node, Pki
from typer.testing import CliRunner

from novafabric.cli.main import app


def seal_home(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point NOVAFABRIC_HOME at *root* and configure a local sealer there."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    done = CliRunner().invoke(app, ["seal", "init", "--home", str(root)])
    assert done.exit_code == 0, done.output


def pin_signer_ca(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, signer: Node, trusted: Pki
) -> None:
    """Sign with *signer* from now on, under a profile that pins *trusted*'s CA chain."""
    work = tmp_path / "pki"
    work.mkdir(exist_ok=True)
    (work / "seal.key").write_bytes(signer.key_pem)
    (work / "seal.crt").write_bytes(signer.cert_pem)
    (work / "ca.pem").write_bytes(trusted.intermediate.cert_pem + trusted.root.cert_pem)
    config = work / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {work / 'seal.key'}\ncert_path: {work / 'seal.crt'}\n"
        f"tsa_url:\nmerkle_db: {work / 'merkle.db'}\nca_bundle: {work / 'ca.pem'}\n"
    )
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))


def sealed_capsule(
    capsule: Path, extra: dict[str, str] | None = None, *, digests: bool = True
) -> Path:
    """A sealed capsule whose seal covers the corpus files plus *extra*.

    With ``digests=False`` the seal is the older kind that lists no per-file digests.
    """
    content = {**corpus.files(), **(extra or {})}
    written = corpus.write(capsule, content, corpus.manifest())
    if not digests:
        del written["evidence_digests"]
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(written))
    corpus.seal(capsule, written)
    return capsule


def tree(root: Path) -> dict[str, bytes | None]:
    """Every path under *root*, with file bytes, so a new directory shows too."""
    return {
        str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
        for p in root.rglob("*")
    }


def verifies(capsule: Path) -> bool:
    return CliRunner().invoke(app, ["verify", str(capsule)]).exit_code == 0


def nothing_added(capsule: Path) -> bool:
    """True when ``nova verify --strict`` finds no file the seal does not cover.

    Its exit code is not used: a local test seal always has a self-asserted identity.
    """
    done = CliRunner().invoke(app, ["verify", str(capsule), "--strict", "--json"])
    report = json.loads(done.stdout)
    return bool(report["signature_ok"]) and report["not_covered_by_seal"] == []


#: What stands at ``.seal`` instead of a seal, and what the report says about it.
UNUSABLE_SEALS = {
    "file": ".seal is not a directory",
    "fifo": ".seal is not a directory",
    "socket": ".seal is not a directory",
    "link": "symlink",
    "dangling-link": "symlink",
    "no-access": "Permission denied",
    "list-only": "Permission denied",
    "envelope-no-access": "Permission denied",
    "log-entry-no-access": "Permission denied",
}


@contextmanager
def unusable_seal(capsule: Path, kind: str) -> Iterator[None]:
    """Until the block ends, *capsule* has *kind* at ``.seal``.

    The seal it had is moved next to the directory that holds the capsule."""
    seal = capsule / ".seal"
    denied = {
        "no-access": (seal, 0),
        "list-only": (seal, 0o400),
        "envelope-no-access": (seal / "manifest.dsse", 0),
        "log-entry-no-access": (seal / "log-entry.json", 0),
    }.get(kind)
    if denied is not None:
        if os.geteuid() == 0:
            pytest.skip("root reads any file")
        path, mode = denied
        before = path.stat().st_mode
        path.chmod(mode)
        try:
            yield
        finally:
            path.chmod(before)
        return
    elsewhere = capsule.parent.parent / "moved-seal"
    seal.rename(elsewhere)
    if kind == "file":
        seal.write_text("not a seal")
    elif kind == "fifo":
        os.mkfifo(seal)
    elif kind == "socket":
        here = os.getcwd()
        os.chdir(capsule)  # an absolute path may be too long for a socket
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.bind(".seal")
        finally:
            os.chdir(here)
    else:
        seal.symlink_to(elsewhere if kind == "link" else capsule / "nowhere")
    yield
