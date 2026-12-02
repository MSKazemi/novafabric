"""A failing ``nova doctor`` check points at the troubleshooting page and the
offline support-bundle handoff; a passing run stays quiet about both."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.doctor import TROUBLESHOOTING_DOC
from novafabric.cli.main import app

runner = CliRunner()

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / ".nf"))
    monkeypatch.delenv("NOVAFABRIC_BACKEND", raising=False)
    monkeypatch.delenv("NOVAFABRIC_POSTGRES_DSN", raising=False)


def _flat(text: str) -> str:
    return " ".join(text.split())


def test_the_pointer_names_a_page_that_exists_and_its_sections() -> None:
    page = REPO_ROOT / TROUBLESHOOTING_DOC
    assert page.is_file()
    headings = page.read_text(encoding="utf-8")
    for section in ("Postgres DSN errors", "Missing optional extras", "Support bundles"):
        assert f"## {section}" in headings


def test_a_storage_failure_points_at_the_troubleshooting_page() -> None:
    result = runner.invoke(app, ["doctor", "--check-storage", "--backend", "no-such-backend"])
    assert result.exit_code == 1
    out = _flat(result.output)
    assert f"Troubleshooting: {TROUBLESHOOTING_DOC}" in out
    assert "'Postgres DSN errors'" in out
    assert "nova support-bundle" in out
    assert "nothing is uploaded" in out


def test_the_pointer_repeats_no_check_output() -> None:
    dsn_secret = "pointer-secret-pw-0193"
    result = runner.invoke(
        app,
        [
            "doctor",
            "--check-storage",
            "--backend",
            "postgres",
            "--postgres-dsn",
            f"postgresql://nova:{dsn_secret}@127.0.0.1:1/nova",
        ],
    )
    assert result.exit_code == 1
    pointer = _flat(result.output).split("Troubleshooting:", 1)[1]
    assert dsn_secret not in pointer
    assert "127.0.0.1" not in pointer


def test_a_passing_run_prints_no_pointer(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["doctor", "--check-storage", "--db-path", str(tmp_path / "absent.db")]
    )
    assert result.exit_code == 0, result.output
    assert "Troubleshooting:" not in result.output
    assert "support-bundle" not in result.output


def test_incomplete_extras_point_at_the_extras_section(monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.cli import doctor

    monkeypatch.setattr(doctor, "declared_extras", lambda: ["all", "spkg"])
    monkeypatch.setattr(doctor, "extra_requirements", lambda extra: ["not-a-real-dist-xyz"])
    monkeypatch.setattr(doctor, "missing_requirements", lambda extra: ["not-a-real-dist-xyz"])
    result = runner.invoke(app, ["doctor", "--check-extras"])
    assert result.exit_code == 0, result.output
    assert f"See 'Missing optional extras' in {TROUBLESHOOTING_DOC}." in _flat(result.output)


def test_the_pointer_gives_the_online_copy_from_package_metadata() -> None:
    from novafabric.cli.doctor import troubleshooting_url

    url = troubleshooting_url()
    assert url is not None  # the test env installs novafabric with its Project-URLs
    assert url.startswith("https://")
    assert url.endswith(f"/blob/main/{TROUBLESHOOTING_DOC}")
    result = runner.invoke(app, ["doctor", "--check-storage", "--backend", "no-such-backend"])
    assert url in result.output.replace("\n", "")


def test_no_online_copy_without_package_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    from importlib import metadata as importlib_metadata

    from novafabric.cli import doctor

    def _missing(_name: str) -> None:
        raise importlib_metadata.PackageNotFoundError("novafabric")

    monkeypatch.setattr(importlib_metadata, "metadata", _missing)
    assert doctor.troubleshooting_url() is None
    result = runner.invoke(app, ["doctor", "--check-storage", "--backend", "no-such-backend"])
    assert result.exit_code == 1
    assert "Online copy:" not in result.output
    assert f"Troubleshooting: {TROUBLESHOOTING_DOC}" in _flat(result.output)
