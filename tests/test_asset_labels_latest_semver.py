"""The auto-maintained ``latest`` label follows SemVer precedence (ADR-0113).

The spec says ``latest`` MUST point at the highest registered version. For integer
(prompt) versions it did; for SemVer assets registered with ``nova register`` it
pointed at the newest registration, so a ``1.4.1`` hotfix registered after
``2.0.0`` became ``latest`` and anything resolving ``name@latest`` through the label
layer rolled back without anyone moving a label.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.registry.labels import _semver_key, get_label, list_labels
from novafabric.registry.prompts import register_prompt_version
from novafabric.registry.service import register_asset
from novafabric.spec.models import ModelSpec


@pytest.fixture()
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    return tmp_path / "registry.db"


def _register_model(db_path: Path, version: str, name: str = "scorer") -> None:
    spec = ModelSpec(
        novafabric_spec_version="0.1.0",
        name=name,
        version=version,
        spec={"framework": "pytorch", "artifact_path": "model.pt"},
    )
    register_asset(spec, db_path.parent / f"{name}-{version}.yaml", db_path=db_path)


def _latest(db_path: Path, name: str = "scorer") -> str:
    target = get_label(name, "latest", db_path=db_path)["target_version"]
    assert isinstance(target, str)
    return target


def test_hotfix_registered_after_a_major_does_not_become_latest(db_path: Path) -> None:
    _register_model(db_path, "1.4.0")
    _register_model(db_path, "2.0.0")
    _register_model(db_path, "1.4.1")  # newest registration, lower version

    assert _latest(db_path) == "2.0.0"
    records = list_labels("scorer", db_path=db_path)
    assert records[0]["label"] == "latest"
    assert records[0]["target_version"] == "2.0.0"


def test_numeric_not_lexical_ordering(db_path: Path) -> None:
    _register_model(db_path, "1.10.0")
    _register_model(db_path, "1.9.0")  # "1.9.0" > "1.10.0" as a string

    assert _latest(db_path) == "1.10.0"


def test_release_outranks_its_pre_release(db_path: Path) -> None:
    _register_model(db_path, "3.0.0")
    _register_model(db_path, "3.0.0-rc.1")

    assert _latest(db_path) == "3.0.0"


def test_monotonic_registrations_still_track_the_newest(db_path: Path) -> None:
    _register_model(db_path, "0.1.0")
    assert _latest(db_path) == "0.1.0"
    _register_model(db_path, "0.2.0")
    assert _latest(db_path) == "0.2.0"


def test_integer_prompt_versions_unchanged(db_path: Path) -> None:
    for body in ("v1", "v2", "v3"):
        register_prompt_version(prompt_id="triage", template=body, db_path=db_path)

    assert _latest(db_path, "triage") == "3"


@pytest.mark.parametrize(
    ("lower", "higher"),
    [
        ("1.0.0", "1.0.1"),
        ("1.0.1", "1.1.0"),
        ("1.9.9", "2.0.0"),
        ("1.9.0", "1.10.0"),
        # SemVer 2.0.0 section 11's own example chain.
        ("1.0.0-alpha", "1.0.0-alpha.1"),
        ("1.0.0-alpha.1", "1.0.0-alpha.beta"),
        ("1.0.0-alpha.beta", "1.0.0-beta"),
        ("1.0.0-beta", "1.0.0-beta.2"),
        ("1.0.0-beta.2", "1.0.0-beta.11"),
        ("1.0.0-beta.11", "1.0.0-rc.1"),
        ("1.0.0-rc.1", "1.0.0"),
    ],
)
def test_semver_key_precedence(lower: str, higher: str) -> None:
    low, high = _semver_key(lower), _semver_key(higher)
    assert low is not None and high is not None
    assert low < high


@pytest.mark.parametrize(
    ("a", "b"),
    [("1.2", "1.2.0"), ("v1.2.0", "1.2.0"), ("1.2.0+build.1", "1.2.0+build.2")],
)
def test_semver_key_equal_precedence(a: str, b: str) -> None:
    assert _semver_key(a) == _semver_key(b)


@pytest.mark.parametrize("version", ["7", "latest", "1", "1.2.3.4", "1.٢.0", ""])
def test_semver_key_rejects_non_semver(version: str) -> None:
    assert _semver_key(version) is None
