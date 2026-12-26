"""Guard: a ``real-panel`` command has a screen, and the screen is there.

``commandParity.json`` says on which tab a command runs and which route it uses. A route
that the client and the server both name proves no screen: a claim for a panel that was
never built, or was removed, passed. ``command_parity_screens.json`` therefore names for
every claim the file that draws it and the code in that file that does the command's job,
and this guard follows the imports from the tab that ``DashboardApp`` draws.

It reads source text. It cannot tell that the named code does what the command does: that
stays with the reviewer of the two files.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

import pytest

from novafabric.serve.routers.compliance_exports import EXPORT_KINDS

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "ui/dashboard/src"
PARITY_JSON = SRC / "components/dashboard/commands/commandParity.json"
SCREENS_JSON = Path(__file__).with_name("command_parity_screens.json")
APP = SRC / "components/dashboard/DashboardApp.tsx"
API_TS = SRC / "lib/api.ts"
#: One panel for many commands: the server's catalog says which.
EXPORT_PANEL = "components/dashboard/compliance/GenericExportPanel.tsx"

_IMPORT = re.compile(r"""(?:\bfrom\s*|\bimport\s*\(\s*|\bimport\s+)['"]([^'"]+)['"]""")
_TYPE_IMPORT = re.compile(r"""\b(?:import|export)\s+type\s[^;]*?from\s*['"][^'"]+['"]""")


def _code_of(text: str) -> str:
    """*text* without comments, so that code which was commented out proves nothing."""
    text = re.sub(r"(?<![^\s{(])/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?<!\S)//[^\n]*", "", text)


@lru_cache(maxsize=None)
def _code(path: Path) -> str:
    return _code_of(path.read_text(encoding="utf-8"))


def _resolve(spec: str, source: Path) -> Path | None:
    if spec.startswith("@/"):
        base = SRC / spec[2:]
    elif spec.startswith("."):
        base = (source.parent / spec).resolve()
    else:
        return None
    for tail in ("", ".ts", ".tsx", "/index.ts", "/index.tsx"):
        candidate = Path(f"{base}{tail}")
        if candidate.suffix in (".ts", ".tsx") and candidate.is_file():
            return candidate
    return None


@lru_cache(maxsize=None)
def _imports(path: Path) -> tuple[Path, ...]:
    found = _IMPORT.findall(_TYPE_IMPORT.sub("", _code(path)))
    return tuple(t for spec in found if (t := _resolve(spec, path)) is not None)


@lru_cache(maxsize=None)
def _closure(start: Path) -> frozenset[Path]:
    seen = {start}
    todo = [start]
    while todo:
        for target in _imports(todo.pop()):
            if target not in seen:
                seen.add(target)
                todo.append(target)
    return frozenset(seen)


@lru_cache(maxsize=1)
def _tab_files() -> dict[str, frozenset[Path]]:
    """Every file behind the component ``DashboardApp`` draws for a tab."""
    text = _code(APP)
    sources = dict(re.findall(r"const (\w+) = lazy\(\(\) => import\('([^']+)'\)\)", text))
    tabs: dict[str, set[Path]] = {}
    for tab, name in re.findall(
        r"\{tab === '([a-z0-9-]+)'[^\n{]*&& \(?\s*(?:<div[^>]*>\s*)?<(\w+)", text
    ):
        if name in sources:
            target = _resolve(sources[name], APP)
            assert target is not None, sources[name]
            tabs.setdefault(tab, set()).update(_closure(target))
    return {tab: frozenset(files) for tab, files in tabs.items()}


@lru_cache(maxsize=1)
def _api_members() -> dict[str, str]:
    """The source of each member of the ``api`` object, by name."""
    text = API_TS.read_text(encoding="utf-8")
    body = text[text.index("export const api = {") :]
    body = body[: body.index("\n};")]
    parts = re.split(r"(?m)^  (?=(?:async )?\w+\s*[:(<])", body)[1:]
    return {
        found[1]: _code_of(part)
        for part in parts
        if (found := re.match(r"(?:async )?(\w+)", part))
    }


def _asks_for(files: frozenset[Path], route: str) -> bool:
    """True when the code of *files* sends a request whose path holds *route*."""
    names = [name for name, body in _api_members().items() if route in body]
    for path in files - {API_TS}:
        code = _code(path)
        if route.startswith("/api/") and route in code:
            return True
        if any(re.search(rf"\bapi\s*\.\s*{name}\b", code) for name in names):
            return True
    return False


def _screens() -> dict[str, tuple[str, str]]:
    """``command -> (screen file, code in it)``."""
    table = json.loads(SCREENS_JSON.read_text(encoding="utf-8"))
    pairs = [(cmd, (screen, code)) for screen, rows in table.items() for cmd, code in rows.items()]
    assert len(pairs) == len(dict(pairs)), "a command is named under two screens"
    return dict(pairs)


def _problem(command: str, claim: dict[str, str], screen: str, code: str) -> str | None:
    """Why *screen* does not show the panel that *claim* names, or ``None``."""
    path = SRC / screen
    if not path.is_file():
        return f"there is no screen file {screen}"
    if path not in _tab_files().get(claim["tab"], frozenset()):
        return f"the {claim['tab']} tab does not draw {screen}"
    if not code or code not in _code(path):
        return f"{screen} no longer holds {code!r}"
    route = claim["api"]
    for member in re.findall(r"\bapi\.(\w+)", code):
        if route not in _api_members().get(member, ""):
            return f"api.{member} does not call {route}"
    if not _asks_for(_tab_files()[claim["tab"]], route):
        return f"nothing on the {claim['tab']} tab calls {route}"
    if screen == EXPORT_PANEL and not any(
        spec.cli_equivalent.startswith(f"{command} ") for spec in EXPORT_KINDS.values()
    ):
        return f"the server offers {screen} no export of this command"
    return None


def _claims() -> dict[str, dict[str, str]]:
    parity = json.loads(PARITY_JSON.read_text(encoding="utf-8"))
    return {cmd: entry for cmd, entry in parity.items() if entry["status"] == "real-panel"}


def test_every_panel_claim_names_a_screen_and_no_other_command_does() -> None:
    claims, screens = set(_claims()), set(_screens())
    assert sorted(claims - screens) == [], (
        "a real-panel claim needs a screen: add the command to "
        f"{SCREENS_JSON.name} under the file that draws it, or class it builder-only"
    )
    assert sorted(screens - claims) == [], f"no longer real-panel: drop from {SCREENS_JSON.name}"


def test_every_named_screen_is_there_and_does_the_job() -> None:
    claims = _claims()
    problems = {
        cmd: why
        for cmd, (screen, code) in _screens().items()
        if cmd in claims and (why := _problem(cmd, claims[cmd], screen, code))
    }
    assert problems == {}


_HOLDS = "components/dashboard/tabs/HoldsTab.tsx"
_RELEASE = {"status": "real-panel", "tab": "holds", "api": "/release"}


def test_the_claim_used_by_the_negative_cases_holds() -> None:
    assert _problem("nova hold release", _RELEASE, _HOLDS, "api.releaseHold(") is None


@pytest.mark.parametrize(
    ("claim", "screen", "code", "why"),
    [
        (_RELEASE, "components/dashboard/tabs/NoSuchPanel.tsx", "api.releaseHold(", "no screen"),
        ({**_RELEASE, "tab": "runs"}, _HOLDS, "api.releaseHold(", "does not draw"),
        ({**_RELEASE, "tab": "no-such-tab"}, _HOLDS, "api.releaseHold(", "does not draw"),
        (_RELEASE, _HOLDS, "api.noSuchCall(", "no longer holds"),
        (_RELEASE, _HOLDS, "", "no longer holds"),
        ({**_RELEASE, "api": "/api/no-such-route"}, _HOLDS, "api.releaseHold(", "does not call"),
        ({**_RELEASE, "api": "/api/no-such-route"}, _HOLDS, "releaseHold(", "nothing on the"),
    ],
)
def test_a_claim_whose_screen_is_not_there_is_found(
    claim: dict[str, str], screen: str, code: str, why: str
) -> None:
    found = _problem("nova hold release", claim, screen, code)
    assert found is not None and why in found, found


def test_the_export_panel_answers_only_for_the_server_catalog() -> None:
    claim = {"status": "real-panel", "tab": "compliance", "api": "/api/compliance/export/"}
    assert _problem("nova export-foia", claim, EXPORT_PANEL, "runExport(spec.kind") is None
    found = _problem("nova export-nothing", claim, EXPORT_PANEL, "runExport(spec.kind")
    assert found is not None and "no export of this command" in found


def test_commented_out_code_proves_nothing() -> None:
    text = "const a = 1; // api.gone(\n{/* <Gone /> */}\n/** api.old( */\nconst u = '/api/*';\n"
    code = _code_of(text)
    assert "gone" not in code and "Gone" not in code and "old" not in code
    assert "const u = '/api/*';" in code


def test_the_tabs_were_read_from_the_app() -> None:
    """A regex that stops matching must not turn the guard into an empty one."""
    registry = (SRC / "lib/tabRegistry.ts").read_text(encoding="utf-8")
    listed = set(re.findall(r"^  \{ id: '([a-z0-9-]+)', label: '", registry, flags=re.M))
    assert set(_tab_files()) == listed
    assert len(_api_members()) > 150
