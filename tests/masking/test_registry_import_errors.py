"""A masker module that exists but fails to import names the real cause, fail-closed."""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.masking import MaskerRegistrationError, MaskerSpec, resolve_masker

_GOOD_BODY = (
    "class M:\n"
    "    masker_id = 'm'\n"
    "    masker_version = '1'\n"
    "    pattern_ids = {pattern_ids}\n"
    "    def mask(self, field, value, context):\n"
    "        return value\n"
)


def _module(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> str:
    name = f"nf_masker_{uuid.uuid4().hex}"
    (tmp_path / f"{name}.py").write_text(body, encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.delitem(sys.modules, name, raising=False)
    return name


def test_missing_module_is_still_not_found() -> None:
    with pytest.raises(MaskerRegistrationError, match="not found"):
        resolve_masker(MaskerSpec(id="no_such_pkg_nf.sub:Masker"))


def test_missing_dependency_names_the_dependency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _module(tmp_path, monkeypatch, "import nf_absent_dependency_xyz\n")
    with pytest.raises(MaskerRegistrationError, match="failed to import") as info:
        resolve_masker(MaskerSpec(id=f"{name}:M"))
    assert "nf_absent_dependency_xyz" in str(info.value)
    assert "not found" not in str(info.value)


def test_error_raised_at_import_is_a_registration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _module(tmp_path, monkeypatch, "raise RuntimeError('bad config at import')\n")
    with pytest.raises(MaskerRegistrationError, match="bad config at import"):
        resolve_masker(MaskerSpec(id=f"{name}:M"))


def test_syntax_error_is_a_registration_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _module(tmp_path, monkeypatch, "def broken(:\n")
    with pytest.raises(MaskerRegistrationError, match="failed to import"):
        resolve_masker(MaskerSpec(id=f"{name}:M"))


def test_tuple_pattern_ids_still_registers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = _module(tmp_path, monkeypatch, _GOOD_BODY.format(pattern_ids="('p1',)"))
    assert resolve_masker(MaskerSpec(id=f"{name}:M")).pattern_ids == ("p1",)


@pytest.mark.parametrize(
    "pattern_ids",
    ["'email'", "(p for p in ['email'])", "{'email'}", "('',)", "()"],
)
def test_pattern_ids_must_be_a_non_empty_sequence_of_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern_ids: str
) -> None:
    name = _module(tmp_path, monkeypatch, _GOOD_BODY.format(pattern_ids=pattern_ids))
    with pytest.raises(MaskerRegistrationError, match="pattern_ids"):
        resolve_masker(MaskerSpec(id=f"{name}:M"))


def test_cli_import_failure_exits_2_before_workload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nova-home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    name = _module(tmp_path, monkeypatch, "raise RuntimeError('boom at import')\n")
    marker = tmp_path / "ran.txt"
    result = CliRunner().invoke(
        app,
        [
            "capture",
            "--masker", f"{name}:M",
            "--output-dir", str(tmp_path / "runs"),
            sys.executable, "-c", f"open({str(marker)!r}, 'w').write('ran')",
        ],
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert not marker.exists(), "workload must not run when a masker fails to import"
