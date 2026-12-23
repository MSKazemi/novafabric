# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""An install hint must still name the extra after Rich renders it.

``pip install 'novafabric[serve]'`` printed through a Rich console rendered as
``pip install 'novafabric'``: Rich reads ``[serve]`` as a markup tag and drops it.
The instruction lost the only token that made it do anything, silently, in five
call sites — and it fired precisely when a user was stuck on a missing extra.

The failure is invisible to a normal test, because the source string is correct.
Only rendering it catches this, so that is what these do.
"""

from __future__ import annotations

import io
import json
import re
import sys
from pathlib import Path

import pytest
from rich.console import Console

from novafabric.cli._extras import (
    declared_extras,
    extra_requirements,
    install_command,
    missing_requirements,
    rich_install_command,
)

_SRC = Path(__file__).resolve().parents[2] / "src" / "novafabric"

#: A Rich render call whose statement contains an install hint.
_RICH_CALL = re.compile(r"(console\.print|Panel|rich_print)\s*\(")


def _render(markup: str) -> str:
    buf = io.StringIO()
    Console(file=buf, width=200, no_color=True, markup=True).print(markup)
    return buf.getvalue().strip()


def test_rich_install_command_survives_rendering() -> None:
    rendered = _render(rich_install_command("serve"))

    assert "novafabric[serve]" in rendered, (
        f"the extra name was stripped by Rich: {rendered!r}"
    )


def test_the_unescaped_form_is_the_bug_this_guards() -> None:
    """Red-green anchor: without escaping, the extra name disappears.

    If Rich ever stops treating ``[serve]`` as markup this fails, which is the
    signal to simplify rather than a defect.
    """
    rendered = _render(install_command("serve"))

    assert "novafabric[serve]" not in rendered
    assert "pip install 'novafabric'" in rendered


def test_install_command_is_shell_quoted() -> None:
    """Unquoted brackets are glob characters; zsh fails on them outright."""
    assert install_command("serve") == "pip install 'novafabric[serve]'"


@pytest.mark.parametrize("extra", ["serve", "spkg", "server", "query"])
def test_every_extra_renders_intact(extra: str) -> None:
    assert extra in _render(rich_install_command(extra))


def test_no_source_file_prints_an_unescaped_install_hint_through_rich() -> None:
    """The guard proper: catches a new call site written the broken way.

    Scans for an install hint inside a Rich render call that is neither escaped
    nor produced by ``rich_install_command``.
    """
    offenders: list[str] = []
    for path in _SRC.rglob("*.py"):
        if path.name == "_extras.py":
            continue
        lines = path.read_text(encoding="utf-8").split("\n")
        for i, line in enumerate(lines):
            if "novafabric[" not in line:
                continue
            if "rich_install_command" in line or r"novafabric\[" in line:
                continue
            statement = "\n".join(lines[max(0, i - 6) : i + 1])
            if _RICH_CALL.search(statement):
                offenders.append(f"{path.relative_to(_SRC)}:{i + 1}: {line.strip()[:80]}")

    assert not offenders, (
        "these print an install hint through Rich without escaping, so the extra "
        "name will be stripped from the rendered output — use "
        "rich_install_command():\n  " + "\n  ".join(offenders)
    )


def test_declared_extras_come_from_distribution_metadata() -> None:
    """Not hardcoded: the set moves when pyproject moves."""
    extras = declared_extras()

    assert extras, "no extras found — distribution metadata not readable"
    assert "serve" in extras
    assert extras == sorted(extras)


def test_extra_requirements_parses_the_single_quoted_marker() -> None:
    """``extra == 'serve'`` is single-quoted here; matching only \" finds nothing."""
    reqs = extra_requirements("serve")

    assert reqs, "no requirements parsed for the serve extra"
    assert any(r.startswith("fastapi") for r in reqs), reqs


def test_missing_requirements_is_empty_for_an_installed_extra() -> None:
    """The dev environment installs all extras, so serve must report complete."""
    assert missing_requirements("serve") == []


def test_missing_requirements_of_an_unknown_extra_is_empty_not_an_error() -> None:
    assert missing_requirements("no-such-extra") == []


def test_extras_status_reports_missing_and_skips_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """The data form of `nova doctor --check-extras`, served by /api/doctor (#283)."""
    import novafabric.cli._extras as mod

    monkeypatch.setattr(mod, "declared_extras", lambda: ["all", "empty", "serve", "sigstore"])
    reqs = {"serve": ["fastapi"], "sigstore": ["sigstore"], "empty": []}
    monkeypatch.setattr(mod, "extra_requirements", lambda e: reqs.get(e, []))
    monkeypatch.setattr(
        mod, "missing_requirements", lambda e: ["sigstore"] if e == "sigstore" else []
    )

    rows = {r["name"]: r for r in mod.extras_status()}

    assert set(rows) == {"serve", "sigstore"}
    assert rows["serve"]["installed"] is True
    assert rows["sigstore"]["installed"] is False
    assert rows["sigstore"]["missing"] == ["sigstore"]
    assert rows["sigstore"]["install"] == "pip install 'novafabric[sigstore]'"


def test_extras_status_is_empty_without_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    """A source checkout declares nothing: an empty report, read as 'unknown'."""
    import novafabric.cli._extras as mod

    monkeypatch.setattr(mod, "declared_extras", lambda: [])
    assert mod.extras_status() == []


# A `uv tool` or pipx install lives in its own environment, which `pip install`
# does not reach (and on a distribution-managed Python it refuses outright).


def _environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marker: str, content: str, name: str = "novafabric"
) -> Path:
    prefix = tmp_path / name
    prefix.mkdir()
    (prefix / marker).write_text(content, encoding="utf-8")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(sys, "executable", str(prefix / "bin" / "python"))
    return prefix


def _uv_tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, receipt: str) -> Path:
    return _environment(monkeypatch, tmp_path, "uv-receipt.toml", receipt)


def test_uv_tool_install_is_told_to_use_uv_tool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _uv_tool(monkeypatch, tmp_path, '[tool]\nrequirements = [{ name = "novafabric" }]\n')

    assert install_command("serve") == "uv tool install 'novafabric[serve]'"


def test_uv_tool_command_keeps_what_is_already_installed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """``uv tool install`` replaces the requirement set: anything left out is removed."""
    _uv_tool(
        monkeypatch,
        tmp_path,
        "[tool]\n"
        "requirements = [\n"
        '    { name = "novafabric", extras = ["query"], specifier = "==0.120.0" },\n'
        '    { name = "openai", specifier = ">=1,<3" },\n'
        "]\n"
        'python = "3.12"\n'
        "entrypoints = []\n",
    )

    assert install_command("serve") == (
        "uv tool install --python 3.12 'novafabric[query,serve]==0.120.0' --with 'openai>=1,<3'"
    )


@pytest.mark.parametrize(
    "receipt",
    [
        # a source this command could not reproduce, carrying a credential
        '[tool]\nrequirements = [{ name = "novafabric", git = "https://u:s3cret@example.org/n.git" }]\n',
        '[tool]\nrequirements = [{ name = "novafabric" }, { name = "x", path = "/srv/s3cret.whl" }]\n',
        # index settings would be lost by a reinstall
        '[tool]\nrequirements = [{ name = "novafabric" }]\n'
        '[tool.options]\nindex-url = "https://u:s3cret@example.org/simple"\n',
        '[tool]\nrequirements = [{ name = "novafabric" }]\nconstraints = [{ name = "x" }]\n',
        "not toml [",
    ],
    ids=["git-source", "with-path", "index-options", "constraints", "corrupt"],
)
def test_uv_tool_command_adds_in_place_when_a_reinstall_would_lose_something(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, receipt: str
) -> None:
    prefix = _uv_tool(monkeypatch, tmp_path, receipt)

    command = install_command("serve")

    assert command == f"uv pip install --python {prefix / 'bin' / 'python'} 'novafabric[serve]'"
    assert "s3cret" not in command


def _pipx(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    main: str,
    injected: dict[str, str] | None = None,
    pip_args: list[str] | None = None,
    name: str = "novafabric",
) -> None:
    metadata = {
        "main_package": {"package": "novafabric", "package_or_url": main, "pip_args": pip_args or []},
        "injected_packages": {
            key: {"package": key, "package_or_url": spec} for key, spec in (injected or {}).items()
        },
    }
    _environment(monkeypatch, tmp_path, "pipx_metadata.json", json.dumps(metadata), name)


def test_pipx_install_is_told_to_inject(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _pipx(monkeypatch, tmp_path, "novafabric")

    assert install_command("serve") == "pipx inject novafabric 'novafabric[serve]'"


def test_pipx_command_keeps_recorded_extras_pin_and_venv_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Injecting the package rewrites its recorded spec, so earlier extras go along."""
    _pipx(
        monkeypatch,
        tmp_path,
        "novafabric[query]==0.120.0",
        injected={"novafabric": "novafabric[spkg]==0.120.0", "six": "six"},
        name="novafabric_old",
    )

    assert install_command("serve") == (
        "pipx inject novafabric_old 'novafabric[query,serve,spkg]==0.120.0'"
    )


@pytest.mark.parametrize(
    ("main", "pip_args"),
    [
        ("git+https://u:s3cret@example.org/n.git", []),
        ("/srv/s3cret/novafabric.whl", []),
        ("novafabric", ["--index-url=https://u:s3cret@example.org/simple"]),
    ],
    ids=["git-source", "local-wheel", "index-options"],
)
def test_pipx_command_adds_in_place_when_the_recorded_source_is_not_an_index(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, main: str, pip_args: list[str]
) -> None:
    _pipx(monkeypatch, tmp_path, main, pip_args=pip_args)

    command = install_command("serve")

    assert command == "pipx runpip novafabric install 'novafabric[serve]'"


def test_doctor_server_preflight_names_the_command_for_this_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.cli import _server_preflight as preflight

    _pipx(monkeypatch, tmp_path, "novafabric")
    monkeypatch.setattr(preflight.importlib.util, "find_spec", lambda name: None)

    result = preflight.check_server_extra()

    assert result.fix == "pipx inject novafabric 'novafabric[server]'"
