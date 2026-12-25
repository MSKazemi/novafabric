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

"""CLI output shows a stored value as stored, also when it holds an emoji code.

Rich replaces ``:name:`` in everything a default console prints, with
``markup=False`` too, so ``agent:x:bot`` was shown as another value. The scan
below covers all of ``src/novafabric``; the command tests show the effect.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
import yaml
from rich.console import Console
from rich.panel import Panel
from typer.testing import CliRunner

from novafabric.cli import inspect_
from novafabric.cli._markup import literal
from novafabric.cli.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src" / "novafabric"
FIXTURES = REPO_ROOT / "tests" / "fixtures" / "conversation"
STORED = "agent:x:bot"


def _name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return node.attr if isinstance(node, ast.Attribute) else None


def _is_false(node: ast.expr | None) -> bool:
    return isinstance(node, ast.Constant) and node.value is False


def _title_is_literal(node: ast.expr | None) -> bool:
    if node is None or isinstance(node, ast.Constant):
        return True
    return isinstance(node, ast.Call) and _name(node.func) in {"literal", "Text"}


def offenders(source: str) -> list[int]:
    """Lines that would let Rich replace an emoji code in a printed value."""
    lines: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and node.module == "rich":
            # rich.print and rich.get_console use a default console; `import as` hides one.
            lines += [node.lineno for a in node.names if a.name in {"print", "get_console"}]
        if isinstance(node, ast.ImportFrom) and node.module == "rich.console":
            lines += [node.lineno for a in node.names if a.name == "Console" and a.asname]
        if not isinstance(node, ast.Call):
            continue
        given = {kw.arg: kw.value for kw in node.keywords}
        name = _name(node.func)
        if name == "Console" and not _is_false(given.get("emoji")):
            lines.append(node.lineno)
        elif name == "Panel" and not all(
            _title_is_literal(given.get(key)) for key in ("title", "subtitle")
        ):
            lines.append(node.lineno)
        elif name == "TextColumn" and not _is_false(given.get("markup")):
            lines.append(node.lineno)
        elif name == "from_markup" and not _is_false(given.get("emoji")):
            lines.append(node.lineno)
    return lines


def test_no_console_in_the_package_replaces_emoji_codes() -> None:
    found: list[str] = []
    consoles = 0
    for path in sorted(SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "rich" not in source:
            continue
        consoles += source.count("Console(emoji=False")
        found += [f"{path.relative_to(REPO_ROOT)}:{line}" for line in offenders(source)]
    assert found == [], "use Console(emoji=False, ...) and literal() for a Panel title"
    assert consoles > 100, "the scan did not reach the CLI modules"


@pytest.mark.parametrize(
    "source",
    [
        "console = Console()",
        "console = Console(stderr=True)",
        "console = Console(emoji=True)",
        "rich.console.Console().print(x)",
        "from rich.console import Console as C",
        "from rich import print",
        "Panel(x, title=f'{y}')",
        "Panel(x, title='a', subtitle=safe(y))",
        "TextColumn('{task.description}')",
        "Text.from_markup(x)",
    ],
)
def test_the_scan_flags(source: str) -> None:
    assert offenders(source) == [1]


@pytest.mark.parametrize(
    "source",
    [
        "console = Console(emoji=False, stderr=True)",
        "Panel(x, title='nova serve')",
        "Panel(x, title=literal(y))",
        "Panel(x)",
        "TextColumn('{task.description}', markup=False)",
        "Text.from_markup(x, emoji=False)",
        "from rich.console import Console",
    ],
)
def test_the_scan_accepts(source: str) -> None:
    assert offenders(source) == []


def test_a_literal_panel_title_reads_no_code_and_no_markup() -> None:
    console = Console(record=True, width=80, color_system=None, emoji=False)
    console.print(Panel("body", title=literal(f"{STORED}[/x]\x1b")))
    assert f"{STORED}[/x]\\x1b" in console.export_text()


def test_thread_show_prints_a_stored_author_as_stored(tmp_path: Path) -> None:
    data = json.loads((FIXTURES / "accountability-capsule.json").read_text())
    agent = next(t for t in data["facets"]["conversation"]["turns"] if t["role"] == "agent")
    agent["author"] = STORED
    (tmp_path / "capsule.yaml").write_text(yaml.safe_dump(data))
    result = CliRunner().invoke(app, ["hitl", "thread", "show", "--capsule", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert STORED in result.output


def test_inspect_prints_a_stored_asset_as_stored(monkeypatch: pytest.MonkeyPatch) -> None:
    asset = {"name": STORED, "version": "v:x:1", "owner": "team:x:a", "spec_json": "{}"}
    monkeypatch.setattr(inspect_, "get_asset", lambda name, version: asset)
    monkeypatch.setattr(inspect_, "latest_selector_note", lambda *args: None)
    result = CliRunner().invoke(app, ["inspect", "bot"])
    assert result.exit_code == 0, result.output
    assert f"{STORED}@v:x:1" in result.output  # the panel title
    assert "team:x:a" in result.output  # the panel body
