"""A registry directory that is a link which does not resolve is not "no registry".

Every deletion gate reads per-registry state (``holds.jsonl``, ``worm.db``,
``retention-policy.yaml``) from ``<root>/<registry>/``. ``entry_present`` already
counts a dangling *file* link as configured state, but the enumerators skipped a
registry *directory* that is a dangling link (``Path.is_dir`` is False for it, and a
path through it raises ``FileNotFoundError``, read as "absent"). A registry kept on
other storage behind a symlink, with that storage unmounted, therefore hid its legal
holds and WORM locks, and the capsule could be deleted.

Pinned here: a hold root or registry directory that is a link which does not
resolve is state that cannot be read. Holds report a corrupt (active) hold, WORM
enumeration raises ``WormStateUnavailableError``, the per-registry file lookup
raises ``RegistryStateUnreadableError``. A plain file in a root is still not a
registry, and a link that resolves is followed as before.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.retention import holds
from novafabric.retention.worm_state import WormStateUnavailableError, worm_db_paths


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / "registries").mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(h))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)  # the legacy ./.novafabric root stays empty
    return h


def _dangling_registry(home: Path, name: str = "prod") -> Path:
    link = home / "registries" / name
    link.symlink_to(home.parent / "unmounted-volume" / name)
    return link


def test_a_dangling_registry_dir_is_an_active_hold_across_registries(home: Path) -> None:
    _dangling_registry(home)
    active = holds.active_holds()
    assert [h.registry for h in active] == ["prod"]
    assert active[0].hold_id.startswith(holds.CORRUPT_HOLD_PREFIX)
    assert "does not resolve" in active[0].reason


def test_a_dangling_registry_dir_is_an_active_hold_when_named(home: Path) -> None:
    _dangling_registry(home)
    assert holds.active_hold_ids("prod") == [f"{holds.CORRUPT_HOLD_PREFIX}prod"]
    assert holds.active_hold_ids("other") == []


@pytest.mark.usefixtures("home")
def test_a_dangling_hold_root_is_an_active_hold(tmp_path: Path) -> None:
    root = tmp_path / "capsule-base-registries"
    root.symlink_to(tmp_path / "gone")
    assert len(holds.active_holds(extra_roots=[root])) == 1
    assert len(holds.active_holds("prod", extra_roots=[root])) == 1


def test_worm_enumeration_refuses_a_dangling_registry_dir(home: Path) -> None:
    _dangling_registry(home)
    with pytest.raises(WormStateUnavailableError):
        worm_db_paths()
    with pytest.raises(WormStateUnavailableError):
        worm_db_paths("prod")
    assert worm_db_paths("other") == []


def test_policy_lookup_refuses_a_dangling_registry_dir(home: Path) -> None:
    _dangling_registry(home)
    with pytest.raises(holds.RegistryStateUnreadableError):
        holds.retention_policy_paths("prod")


def test_a_link_that_resolves_and_a_plain_file_are_unchanged(home: Path) -> None:
    real = home.parent / "volume" / "prod"
    real.mkdir(parents=True)
    (home / "registries" / "prod").symlink_to(real)
    (home / "registries" / "README").write_text("not a registry\n")
    holds.place_hold("prod", "litigation", actor="test")
    assert [h.registry for h in holds.active_holds()] == ["prod"]
    assert not holds.active_holds()[0].hold_id.startswith(holds.CORRUPT_HOLD_PREFIX)
    assert worm_db_paths() == []
    assert holds.retention_policy_paths("prod") == []


def test_a_broken_link_above_the_root_fails_closed_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """$NOVAFABRIC_HOME itself on an unmounted share: `registries` is absent only
    because a link above it does not resolve (review finding)."""
    home = tmp_path / "home"
    home.symlink_to(tmp_path / "nfs-share-not-mounted")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)
    assert len(holds.active_holds()) == 1
    assert len(holds.active_holds("prod")) == 1
    with pytest.raises(WormStateUnavailableError):
        worm_db_paths()
    with pytest.raises(holds.RegistryStateUnreadableError):
        holds.retention_policy_paths("prod")


@pytest.mark.usefixtures("home")
def test_worm_and_policy_refuse_a_broken_root(tmp_path: Path) -> None:
    root = tmp_path / "capsule-base-registries"
    root.symlink_to(tmp_path / "gone")
    with pytest.raises(WormStateUnavailableError):
        worm_db_paths(extra_roots=[root])
    with pytest.raises(WormStateUnavailableError):
        worm_db_paths("prod", extra_roots=[root])
    with pytest.raises(holds.RegistryStateUnreadableError):
        holds.retention_policy_paths("prod", extra_roots=[root])


@pytest.mark.usefixtures("home")
def test_a_root_that_is_a_link_loop_is_a_hold_not_a_crash(tmp_path: Path) -> None:
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert len(holds.active_holds(extra_roots=[loop])) == 1
    with pytest.raises(WormStateUnavailableError):
        worm_db_paths(extra_roots=[loop])


def test_cli_delete_is_refused_and_the_capsule_kept(home: Path) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    run = "01M5JDD2Y0VKD0XK5YZ4CZNND8"
    cap = home / "capsules" / run
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(f"run_id: {run}\n")
    _dangling_registry(home)
    res = CliRunner().invoke(
        app, ["capsule", "delete", run, "--registry", "prod", "--force"], env={"COLUMNS": "400"}
    )
    assert res.exception is None or isinstance(res.exception, SystemExit), repr(res.exception)
    assert res.exit_code == 1, res.output
    assert "Deleted" not in res.output
    assert cap.is_dir()
    # Holds are checked first, so the refusal is the legal-hold one naming the corrupt hold.
    assert "legal hold" in res.output and "__corrupt__:prod" in res.output
