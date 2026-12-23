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

"""Optional extras: what they contain, what is missing, and how to install them.

NovaFabric declares 32 optional extras, so "which one do I need?" is the question a
new install runs into first. Two things here answer it.

**Install hints that survive Rich.** ``pip install 'novafabric[serve]'`` printed
through a Rich console renders as ``pip install 'novafabric'`` — Rich reads
``[serve]`` as a markup tag and drops it. The instruction therefore lost the one
token that made it work, at exactly the moment a user needed it, and it did so
silently in five call sites. :func:`rich_install_command` escapes the brackets so
the extra name survives; use it for anything printed through Rich.

**Hints that work where ``nova`` is installed.** ``uv tool install`` and pipx give
``nova`` its own environment, which ``pip install`` does not reach — on a
distribution-managed Python it refuses outright (PEP 668). Both tools leave a record
in that environment, so :func:`install_command` names the tool's own command and
carries over what the record says is installed, because both can drop it otherwise.

**Extras read from installed metadata, never hardcoded.** The set changes, and a
hardcoded copy goes wrong quietly. :func:`declared_extras` and
:func:`extra_requirements` read ``Provides-Extra`` and ``Requires-Dist`` from the
installed distribution. Note the marker uses single quotes
(``extra == 'serve'``); matching only the double-quoted form silently finds
nothing, which is the kind of bug that makes a check look clean while checking
nothing.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
import tomllib
from importlib.metadata import PackageNotFoundError, distribution, metadata
from pathlib import Path

__all__ = [
    "declared_extras",
    "extra_requirements",
    "extras_status",
    "install_command",
    "missing_requirements",
    "rich_install_command",
]

_DIST = "novafabric"

#: ``name>=1.2; extra == 'serve'`` — the marker quoting varies by build backend,
#: so both forms are accepted rather than assuming one.
_EXTRA_MARKER = re.compile(r"""extra\s*==\s*['"](?P<extra>[^'"]+)['"]""")

#: Leading distribution name of a requirement string, before any version or marker.
_DIST_NAME = re.compile(r"^\s*(?P<name>[A-Za-z0-9._-]+)")


#: A recorded pipx spec that can be repeated: the package from an index, not a
#: path or URL (which this command could not reproduce, and which may hold a token).
_INDEX_SPEC = re.compile(
    r"^novafabric(?:\[(?P<extras>[A-Za-z0-9._,-]*)\])?(?P<version>(?:[=<>!~]=?)[0-9A-Za-z.*+!,<>=~-]+)?$"
)


def _spec(name: str, extras: set[str], version: str = "") -> str:
    return f"{name}[{','.join(sorted(extras))}]{version}" if extras else f"{name}{version}"


def _uv_tool_reinstall(receipt: Path, extra: str) -> str | None:
    """``uv tool install …`` reproducing ``receipt`` plus ``extra``, or ``None``.

    ``uv tool install`` replaces the whole requirement set, so this answers only
    when every recorded setting can be repeated on the command line.
    """
    try:
        data = tomllib.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    tool = data.get("tool")
    if not isinstance(tool, dict) or tool.get("options"):
        return None
    if set(tool) - {"requirements", "entrypoints", "python", "options"}:
        return None
    extras, version, others = {extra}, "", []
    for req in tool.get("requirements") or []:
        if not isinstance(req, dict) or set(req) - {"name", "extras", "specifier"}:
            return None
        name, req_extras = str(req.get("name", "")), set(map(str, req.get("extras") or []))
        if name == _DIST:
            extras |= req_extras
            version = str(req.get("specifier", ""))
        else:
            others.append(_spec(name, req_extras, str(req.get("specifier", ""))))
    command = ["uv", "tool", "install"]
    if "python" in tool:
        command += ["--python", shlex.quote(str(tool["python"]))]
    command.append(shlex.quote(_spec(_DIST, extras, version)))
    for other in others:
        command += ["--with", shlex.quote(other)]
    return " ".join(command)


def _pipx_inject(record: Path, venv: str, extra: str) -> str | None:
    """``pipx inject …`` for ``extra``, or ``None`` when the source cannot be repeated.

    Injecting the package into its own environment rewrites the spec pipx records
    for it, so the extras already recorded go along.
    """
    try:
        data = json.loads(record.read_text(encoding="utf-8"))
        main = data["main_package"]
        injected = (data.get("injected_packages") or {}).get(_DIST)
        if main.get("pip_args"):
            return None
        extras, version = {extra}, ""
        for entry in (main, injected):
            if entry is None:
                continue
            match = _INDEX_SPEC.match(str(entry["package_or_url"]))
            if match is None:
                return None
            extras |= {e for e in (match["extras"] or "").split(",") if e}
            version = match["version"] or version
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return f"pipx inject {shlex.quote(venv)} {shlex.quote(_spec(_DIST, extras, version))}"


def install_command(extra: str) -> str:
    """The literal shell command that installs ``extra`` where ``nova`` runs.

    Quoted because most shells treat ``[`` and ``]`` as glob characters, so an
    unquoted ``pip install novafabric[serve]`` fails or silently installs nothing
    in zsh.

    When a ``uv tool`` or pipx record cannot be repeated (installed from a path or
    URL, or with index settings), the command adds the extra to the existing
    environment instead of reinstalling it.
    """
    prefix = Path(sys.prefix)
    wanted = shlex.quote(_spec(_DIST, {extra}))
    receipt = prefix / "uv-receipt.toml"
    if receipt.is_file():
        return _uv_tool_reinstall(receipt, extra) or (
            f"uv pip install --python {shlex.quote(sys.executable)} {wanted}"
        )
    record = prefix / "pipx_metadata.json"
    if record.is_file():
        return _pipx_inject(record, prefix.name, extra) or (
            f"pipx runpip {shlex.quote(prefix.name)} install {wanted}"
        )
    return f"pip install {wanted}"


def rich_install_command(extra: str) -> str:
    """:func:`install_command`, escaped so a Rich console prints it intact.

    Rich strips ``[serve]`` as a markup tag. Escaping the opening bracket is what
    keeps the extra name in the rendered output.
    """
    return install_command(extra).replace("[", r"\[")


def declared_extras() -> list[str]:
    """Every extra the installed distribution declares, sorted.

    Empty when the distribution is not installed — an editable checkout run
    straight from source — rather than raising, so a diagnostic can report the
    situation instead of crashing on it.
    """
    try:
        md = metadata(_DIST)
    except PackageNotFoundError:
        return []
    return sorted(md.get_all("Provides-Extra") or [])


def extra_requirements(extra: str) -> list[str]:
    """Distribution names required by ``extra``, sorted."""
    try:
        md = metadata(_DIST)
    except PackageNotFoundError:
        return []

    names: set[str] = set()
    for req in md.get_all("Requires-Dist") or []:
        marker = _EXTRA_MARKER.search(req)
        if marker is None or marker.group("extra") != extra:
            continue
        name = _DIST_NAME.match(req)
        if name is not None:
            names.add(name.group("name"))
    return sorted(names)


def missing_requirements(extra: str) -> list[str]:
    """Requirements of ``extra`` that are not installed, sorted.

    Asks whether the *distribution* is present rather than whether a module
    imports. A distribution name is not reliably its import name — ``python-louvain``
    imports as ``community`` — so guessing the module produced a false "missing" for
    a package that was installed all along. Telling someone to reinstall what they
    already have is worse than staying quiet, so the accurate check wins.

    It also avoids importing third-party code purely to look at it, which a
    diagnostic has no business doing.
    """
    missing: list[str] = []
    for dist_name in extra_requirements(extra):
        try:
            distribution(dist_name)
        except PackageNotFoundError:
            missing.append(dist_name)
    return sorted(missing)


def extras_status() -> list[dict[str, object]]:
    """Each declared extra with its install state, for a machine-readable report.

    The same rows ``nova doctor --check-extras`` prints, as data: the dashboard
    reads them from ``/api/doctor`` to decide whether a feature that needs an
    extra can run on this server, and to show the exact command that enables it.

    ``all`` and extras with no requirements are left out, as in the CLI report.
    An empty list means the installed metadata declares no extras (a source
    checkout), which a consumer must read as "unknown", never as "missing".
    """
    report: list[dict[str, object]] = []
    for extra in declared_extras():
        if extra == "all":
            continue
        required = extra_requirements(extra)
        if not required:
            continue
        missing = missing_requirements(extra)
        report.append(
            {
                "name": extra,
                "installed": not missing,
                "requires": required,
                "missing": missing,
                "install": install_command(extra),
            }
        )
    return report
