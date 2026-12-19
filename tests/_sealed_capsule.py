"""Really sealed capsules (local NovaSeal profile) for the sealed-write tests."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from assurance_challenge import corpus
from typer.testing import CliRunner

from novafabric.cli.main import app


def seal_home(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point NOVAFABRIC_HOME at *root* and configure a local sealer there."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    done = CliRunner().invoke(app, ["seal", "init", "--home", str(root)])
    assert done.exit_code == 0, done.output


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
