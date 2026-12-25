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

"""No new identifier may be minted under a domain the project does not hold.

The ``.io`` spelling of the project's domain is **not registered**. Released schemas,
predicate types and vocabulary namespaces already use it, and they stay as they are:
an identifier is compared as a string, so renaming one breaks whoever stored it. A new
one is a different matter — whoever registers the domain would control what it resolves
to. New identifiers go under ``novafabric.ai``, which the project does hold.

The allowlist beside this file is every ``.io`` identifier the public tree carried when
the guard was added. It only shrinks: an entry that no longer occurs fails too, so a
retired identifier cannot quietly come back.

Matched: any scheme or none, subdomains and mail addresses, in every tracked public text
file. Not matched: a name assembled at run time from pieces (``"novafabric" + ".io"``),
and anything inside a binary or compressed file.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from _public_tree import tracked_paths

REPO = Path(__file__).resolve().parents[2]
ALLOWLIST = Path(__file__).with_name("unregistered_domain_identifiers.txt")

#: Spelled in two pieces so that this file passes its own sweep.
DOMAIN = "novafabric" + ".io"

_IDENTIFIER = re.compile(
    r"(?:[a-z][a-z0-9+.-]*://)?"
    r"(?:[a-z0-9._%+-]+@)?"
    r"(?<![a-z0-9-])(?:[a-z0-9-]+\.)*" + re.escape(DOMAIN) +
    # Not ``<domain>.example`` or ``<domain>rg``: those are other names.
    r"(?![a-z0-9-]|\.[a-z0-9])"
    r"""[^\s"'`)<>,;|\\\[\]]*""",
    re.IGNORECASE,
)
#: Every identifier holds the domain, so text without it is not searched with the slow
#: pattern above. It folds case as that pattern does (``str.lower`` would not for all).
_HINT = re.compile(re.escape(DOMAIN), re.IGNORECASE)
#: Sentence and markdown punctuation that follows an identifier in prose.
_TRAILING = ".:!?*_…"


def identifiers_in(text: str) -> list[tuple[int, str]]:
    """``(line number, identifier)`` for every identifier under the domain."""
    if not _HINT.search(text):
        return []
    return [
        (number, match.group(0).rstrip(_TRAILING))
        for number, line in enumerate(text.splitlines(), start=1)
        if _HINT.search(line)
        for match in _IDENTIFIER.finditer(line)
    ]


def sweep(repo: Path) -> dict[str, list[str]]:
    """Every identifier in the public tree of *repo*, with the places it occurs."""
    found: dict[str, list[str]] = {}
    for rel in tracked_paths(repo):
        path = repo / rel
        if path == repo / ALLOWLIST.relative_to(REPO) or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        for number, identifier in identifiers_in(data.decode("utf-8", errors="replace")):
            found.setdefault(identifier, []).append(f"{rel}:{number}")
    return found


def allowed() -> list[str]:
    lines = ALLOWLIST.read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.startswith("#")]


@pytest.fixture(scope="module")
def found() -> dict[str, list[str]]:
    return sweep(REPO)


def test_no_identifier_outside_the_allowlist(found: dict[str, list[str]]) -> None:
    known = set(allowed())
    new = [
        f"{identifier}  ({', '.join(places[:3])})"
        for identifier, places in sorted(found.items())
        if identifier not in known
    ]
    assert not new, (
        f"{DOMAIN} is not registered: mint new identifiers under novafabric.ai instead "
        "(do not add them to the allowlist):\n  " + "\n  ".join(new)
    )


def test_every_allowlist_entry_still_occurs(found: dict[str, list[str]]) -> None:
    entries = allowed()
    assert len(entries) == len(set(entries)), "duplicate allowlist entry"
    stale = sorted(set(entries) - set(found))
    assert not stale, "remove these from the allowlist:\n  " + "\n  ".join(stale)


@pytest.mark.parametrize(
    "written",
    [
        f"https://{DOMAIN}/brand-new-predicate/v0",
        f"http://{DOMAIN}/runcapsule/v0",  # the released one is https
        f"https://schemas.{DOMAIN}/x.json",
        f"HTTPS://{DOMAIN.upper()}/runcapsule/v0",
        f"security@{DOMAIN}",
        f"{DOMAIN}/brand-new/v0",
    ],
)
def test_control_a_new_identifier_in_a_tracked_file_is_caught(
    written: str, tmp_path: Path
) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "new.py").write_text(f'TYPE = "{written}"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "new.py"], check=True)
    found_here = sweep(tmp_path)
    assert found_here == {written: ["new.py:1"]}
    assert written not in allowed()


@pytest.mark.parametrize(
    ("text", "identifiers"),
    [
        (f"see https://{DOMAIN}/a.json.", [f"https://{DOMAIN}/a.json"]),
        (f"**{DOMAIN}**", [DOMAIN]),
        (f"`https://{DOMAIN}/prov#`", [f"https://{DOMAIN}/prov#"]),
        # IGNORECASE also takes the dotless i; the shortcut must fold the same way.
        (DOMAIN.replace("i", "\u0131"), [DOMAIN.replace("i", "\u0131")]),
        (f"first\nhttps://{DOMAIN.upper()}/x", [f"https://{DOMAIN.upper()}/x"]),
        ("https://novafabric.ai/x/v0", []),
        (f"https://my{DOMAIN}/x", []),
        (f"https://{DOMAIN}.example/x", []),
    ],
)
def test_control_what_counts_as_an_identifier(text: str, identifiers: list[str]) -> None:
    assert [identifier for _, identifier in identifiers_in(text)] == identifiers
