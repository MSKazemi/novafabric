"""``nova seal init --force [--new-ca]`` when ``novaseal.yaml`` is missing.

Both flags replace what they name in first setup too; the old files are archived,
never deleted. Plain ``nova seal init`` still reuses what was left in place.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.trust.novaseal.local_identity import LocalIdentityPaths, init_local_identity

runner = CliRunner()


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "nova-home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)
    return root


@pytest.fixture()
def leftovers(home: Path) -> tuple[LocalIdentityPaths, dict[str, bytes]]:
    """A full identity whose config was then deleted (key, leaf and CA left in place)."""
    init_local_identity(home)
    paths = LocalIdentityPaths(home)
    old = {
        "signing.key.pem": paths.signing_key.read_bytes(),
        "signing.crt.pem": paths.signing_cert.read_bytes(),
        "ca.key.pem": paths.ca_key.read_bytes(),
        "ca.crt.pem": paths.ca_cert.read_bytes(),
    }
    paths.config.unlink()
    return paths, old


def test_force_without_config_replaces_the_left_signing_key(
    home: Path, leftovers: tuple[LocalIdentityPaths, dict[str, bytes]]
) -> None:
    paths, old = leftovers
    result = init_local_identity(home, force=True)
    assert result.status == "created"
    assert result.signing_key_reused is False
    assert paths.signing_key.read_bytes() != old["signing.key.pem"]
    assert result.ca_reused is True  # --force alone keeps the CA, as in a rotation
    assert paths.ca_cert.read_bytes() == old["ca.crt.pem"]
    assert result.archive_dir is not None
    assert (result.archive_dir / "signing.key.pem").read_bytes() == old["signing.key.pem"]
    assert (result.archive_dir / "signing.crt.pem").read_bytes() == old["signing.crt.pem"]


def test_force_new_ca_without_config_replaces_key_and_ca_in_one_archive(
    home: Path, leftovers: tuple[LocalIdentityPaths, dict[str, bytes]]
) -> None:
    paths, old = leftovers
    result = init_local_identity(home, force=True, new_ca=True)
    assert result.status == "created"
    assert result.ca_reused is False
    assert result.signing_key_reused is False
    assert paths.ca_key.read_bytes() != old["ca.key.pem"]
    assert paths.signing_key.read_bytes() != old["signing.key.pem"]
    assert result.archive_dir is not None
    assert sorted(p.name for p in paths.archive_root.iterdir()) == [result.archive_dir.name]
    for name, data in old.items():
        assert (result.archive_dir / name).read_bytes() == data


def test_cli_force_new_ca_without_config_does_not_reuse_the_old_ca(
    home: Path, leftovers: tuple[LocalIdentityPaths, dict[str, bytes]]
) -> None:
    paths, old = leftovers
    result = runner.invoke(
        app, ["seal", "init", "--home", str(home), "--force", "--new-ca"]
    )
    assert result.exit_code == 0, result.output
    assert paths.ca_cert.read_bytes() != old["ca.crt.pem"]
    assert "reused the existing signing key" not in result.output


def test_plain_init_without_config_still_reuses_what_was_left(
    home: Path, leftovers: tuple[LocalIdentityPaths, dict[str, bytes]]
) -> None:
    paths, old = leftovers
    result = init_local_identity(home)
    assert result.ca_reused and result.signing_key_reused
    assert result.archive_dir is None
    assert paths.signing_key.read_bytes() == old["signing.key.pem"]
