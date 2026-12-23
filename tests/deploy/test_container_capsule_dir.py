"""A container that keeps capsules outside NOVAFABRIC_HOME says so in its environment.

The dashboard stacks serve ``/data/capsules`` (``--capsule-dir``) with the home at
``/data/nova``. ``--capsule-dir`` reaches only ``nova serve``: without
``NOVAFABRIC_CAPSULE_DIR``, a ``nova backup create`` run in the same container looked in
``/data/nova/capsules`` and wrote a set without the capsules.
"""

from __future__ import annotations

import tarfile
from pathlib import Path

import pytest
import yaml

from novafabric.backup.create import create_backup

REPO = Path(__file__).resolve().parents[2]
CHART = REPO / "deploy" / "helm" / "novafabric"
COMPOSE_FILES = [
    REPO / "deploy" / "docker" / "docker-compose.yml",
    REPO / "deploy" / "docker" / "release" / "compose.yaml",
]


def _served_capsule_dir() -> str:
    """The directory the image's dashboard reads capsules from."""
    text = (REPO / "deploy" / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    return text.split("--capsule-dir ", 1)[1].split()[0]


@pytest.mark.parametrize("compose", COMPOSE_FILES, ids=lambda p: p.parent.name)
def test_compose_names_the_capsule_store_the_dashboard_serves(compose: Path) -> None:
    env = yaml.safe_load(compose.read_text(encoding="utf-8"))["services"]["nova"]["environment"]
    assert env["NOVAFABRIC_CAPSULE_DIR"] == _served_capsule_dir()


def test_chart_names_it_in_dashboard_mode_only() -> None:
    """Server mode passes no --capsule-dir and keeps its store under the home."""
    helpers = (CHART / "templates" / "_helpers.tpl").read_text(encoding="utf-8")
    block = (
        '{{- if and (ne .Values.mode "server") (not (has "NOVAFABRIC_CAPSULE_DIR" $given)) }}\n'
        "- name: NOVAFABRIC_CAPSULE_DIR\n"
        f'  value: "{_served_capsule_dir()}"\n'
        "{{- end }}"
    )
    assert block in helpers


@pytest.mark.parametrize("named", [True, False], ids=["variable-set", "variable-unset"])
def test_backup_in_the_container_layout(
    named: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the variable the capsule is in the set; without it, it is silently left out."""
    home, capsules = tmp_path / "nova", tmp_path / "capsules"
    home.mkdir()
    (capsules / "run-1").mkdir(parents=True)
    (capsules / "run-1" / "capsule.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    if named:
        monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsules))
    (home / "registry.db").touch()

    result = create_backup(tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "none")

    with tarfile.open(result.archive_path) as archive:
        found = [n for n in archive.getnames() if n.endswith("run-1/capsule.json")]
    assert bool(found) is named


@pytest.mark.parametrize("named", [True, False], ids=["variable-set", "variable-unset"])
def test_backup_says_when_the_store_beside_the_home_is_left_out(
    named: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The single-host and image layout: ``<root>/capsules`` beside the home."""
    home, capsules = tmp_path / "home", tmp_path / "capsules"
    home.mkdir()
    (capsules / "run-1").mkdir(parents=True)
    (capsules / "run-1" / "capsule.yaml").write_text("{}", encoding="utf-8")
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    if named:
        monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsules))
    (home / "registry.db").touch()

    result = create_backup(tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "none")

    rows = {e.component: e for e in result.manifest.coverage}
    assert ("capsules-beside-home" in rows) is not named
    if not named:
        assert str(capsules) in (rows["capsules-beside-home"].detail or "")


def test_image_dashboard_mode_names_the_store_it_serves() -> None:
    """``docker run`` without Compose; server mode exits before this line."""
    text = (REPO / "deploy" / "docker" / "entrypoint.sh").read_text(encoding="utf-8")
    export = f'export NOVAFABRIC_CAPSULE_DIR="${{NOVAFABRIC_CAPSULE_DIR:-{_served_capsule_dir()}}}"'
    assert text.index("exec nova server start") < text.index(export)
