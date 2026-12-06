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

"""No pipe into an early-exiting ``grep`` where ``pipefail`` may be on.

``producer | grep -q pattern`` stops reading at the first match. When the producer
writes again after that (bash's ``printf`` writes one line per ``write()``), it is
killed by SIGPIPE, and under ``pipefail`` the pipeline then fails: a match is
reported as "absent". The release check's steps run ``set -euo pipefail`` (and a
step with ``shell: bash`` gets ``bash -eo pipefail``); it once reported a release
as having no signed bundle this way. Use a here-string
(``grep -q -- "$x" <<<"$list"``) or let grep read everything
(``grep pattern >/dev/null``).

Scanned: every YAML file under ``.github/`` (workflows and composite actions) and
every tracked shell script that mentions ``pipefail``, in the published file set: in a
checkout of the private superset, files that ``.dualgit/public.allow`` and
``.dualgit/private.deny`` keep private are left out, so both checkouts check the same files.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_PIPES = {"|", "|&"}
#: Tokens that end one command of a pipeline or list.
_COMMAND_END = {"|", "|&", "||", "&&", ";", "&", "(", ")", ";;"}
_WRAPPERS = {"command", "env", "exec", "nice", "nohup"}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_GREPS = {"grep", "egrep", "fgrep", "rg"}
#: Short options that stop reading early: -q (quiet), -m (max count), -l (files with matches).
_EARLY_SHORT = set("qml")
_EARLY_LONG = ("--quiet", "--silent", "--max-count", "--files-with-matches")
#: Options whose next argument is a pattern or a file, never an option.
_VALUE_OPTIONS = {"-e", "-f", "--regexp", "--file"}


def _tracked(*patterns: str) -> list[Path]:
    out = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", *patterns],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout.decode()
    return [ROOT / name for name in out.split("\0") if name]


def _entries(name: str) -> list[str]:
    path = ROOT / ".dualgit" / name
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def _firewall() -> str:
    """The public firewall, built as dualgit builds ``.git/info/exclude`` (gitignore syntax)."""
    lines = ["/*"] + [f"!/{entry.strip('/')}" for entry in _entries("public.allow")]
    lines += [f"**/{entry.lstrip('/')}" for entry in _entries("private.deny")]
    for entry in _entries("public.carveout"):
        lines += [f"!/{entry.strip('/')}", f"!/{entry.strip('/')}/**"]
    return "\n".join(lines) + "\n"


def _published(paths: list[Path]) -> list[Path]:
    """The files of *paths* the public tree carries (all of them in a public checkout).

    Git itself applies the firewall (``check-ignore --no-index`` in an empty scratch
    repository), so the gitignore rules (``**/`` names, directory-only entries, globs,
    carve-out re-includes) are git's, not a re-implementation.
    """
    if not _entries("public.allow"):  # a public checkout: no classification
        return paths
    rels = [path.relative_to(ROOT).as_posix() for path in paths]
    # No GIT_DIR / GIT_WORK_TREE from a hook may redirect the scratch repository.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    with tempfile.TemporaryDirectory() as scratch:
        subprocess.run(
            ["git", "init", "-q", "--template=", scratch], check=True, timeout=60, env=env
        )
        info = Path(scratch) / ".git" / "info"
        info.mkdir(exist_ok=True)
        (info / "exclude").write_text(_firewall(), encoding="utf-8")
        proc = subprocess.run(
            # Only the firewall: not the developer's global excludes file.
            [
                "git",
                "-c",
                f"core.excludesFile={os.devnull}",
                "-C",
                scratch,
                "check-ignore",
                "--no-index",
                "--stdin",
                "-z",
            ],
            env=env,
            input="".join(rel + "\0" for rel in rels),
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
    assert proc.returncode in (0, 1), proc.stderr  # 1: nothing ignored
    ignored = set(filter(None, proc.stdout.split("\0")))
    return [path for path, rel in zip(paths, rels, strict=True) if rel not in ignored]


def _pipefail_sources() -> list[Path]:
    github = [p for p in _tracked(".github") if p.suffix in {".yml", ".yaml"}]
    scripts = [
        p
        for p in _tracked("*.sh", "*.bash", "*.sbatch")
        if p.is_file() and "pipefail" in p.read_text(encoding="utf-8", errors="replace")
    ]
    return sorted(set(_published(github + scripts)))


def _tokens(line: str) -> list[str]:
    lexer = shlex.shlex(line, posix=True, punctuation_chars="|&;()")
    lexer.whitespace_split = True
    lexer.commenters = ""  # `${#a}` and `a#b` are words; comment lines are skipped by the caller
    try:
        return list(lexer)
    except ValueError:  # an unbalanced quote: a fragment of a multi-line string
        return []


def _early_exit_option(token: str) -> bool:
    if token.startswith("--"):
        return token.split("=", 1)[0] in _EARLY_LONG
    if token.startswith("-") and len(token) > 1:
        letters = re.match(r"[A-Za-z]*", token[1:])
        return bool(letters and _EARLY_SHORT & set(letters.group(0)))
    return False


#: The body of a command substitution with no nested parentheses: ``$(git tag | grep -m1 v)``.
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)")


def _early_exit(line: str) -> bool:
    if line.lstrip().startswith("#"):
        return False
    # A quoted "$(... | grep -q ...)" is one shell word: look inside it as well.
    if any(_early_exit(body) for body in _SUBSTITUTION.findall(line)):
        return True
    tokens = _tokens(line)
    for index, token in enumerate(tokens):
        if token not in _PIPES:
            continue
        rest = tokens[index + 1 :]
        while rest and (rest[0] in _WRAPPERS or _ASSIGNMENT.match(rest[0])):
            rest = rest[1:]
        if not rest or Path(rest[0]).name not in _GREPS:
            continue
        takes_value = False
        for arg in rest[1:]:
            if arg in _COMMAND_END:
                break
            if takes_value:  # the pattern or file after -e / -f, even when it starts with -
                takes_value = False
                continue
            if arg in _VALUE_OPTIONS:
                takes_value = True
                continue
            if _early_exit_option(arg):
                return True
    return False


def _offenders(text: str) -> list[str]:
    joined = text.replace("\\\n", " ")  # join backslash continuations
    return [line.strip() for line in joined.splitlines() if _early_exit(line)]


def test_the_sources_scanned_include_workflows_actions_and_scripts() -> None:
    names = {p.name for p in _pipefail_sources()}
    assert {"verify-release.yml", "action.yml", "stop-scoped-tests.sh"} <= names


def test_no_pipe_into_grep_q_where_pipefail_is_on() -> None:
    found = {
        str(p.relative_to(ROOT)): hits
        for p in _pipefail_sources()
        if (hits := _offenders(p.read_text(encoding="utf-8", errors="replace")))
    }
    assert not found, f"pipe into an early-exiting grep under pipefail: {found}"


@pytest.mark.parametrize(
    "line",
    [
        'printf \'%s\\n\' "$assets" | grep -qxF "$1"',
        "git status --porcelain | grep -qE '\\.py$'",
        "echo x | grep --quiet x",
        "echo x | grep -E -q x",
        "echo x | grep -m1 x",
        "echo x |& grep -q x",
        "echo x | command grep -q x",
        "echo x | LC_ALL=C grep -q x",
        "echo x | egrep -q x",
        "echo x | rg -q x",
        "echo x | grep -E 'a|b' -q",
        "echo x | grep -E '(a)' -q",
        "echo x | grep -l x",
        "echo x | grep --max-count=1 x",
        "echo ${#a} | grep -q x",
        "echo a#b | grep -q x",
        'v="$(git tag | grep -m1 v)"',
        '[ "$(x | grep -l y)" ]',
    ],
)
def test_the_guard_catches_the_hazard(line: str) -> None:
    assert _offenders(line) == [line]


@pytest.mark.parametrize(
    "line",
    [
        'grep -qxF -- "$1" <<<"$assets"',
        "git status --porcelain | grep -E '\\.py$' >/dev/null",
        "printf '%s\\n' \"$tags\" | grep -E '^v[0-9]+$' | sort -rV",
        "ls | grep -v quiet",
        "# not `printf | grep -q` (a comment)",
        "grep -q x file | sort",  # grep is the producer here, not the reader
        "test -f a || grep -q foo file",  # || is not a pipe
        "echo x | grep -c x",  # -c reads everything
        "# echo x | grep -q x (a comment)",
        'v="$(git tag | grep -c v)"',
        "echo x | grep -E -e '-q' x",  # '-q' is the pattern given to -e
    ],
)
def test_the_guard_accepts_the_safe_forms(line: str) -> None:
    assert _offenders(line) == []


def test_a_backslash_continuation_is_joined() -> None:
    # Neither line alone is a pipe into grep: the pipe ends line 1, grep starts line 2.
    text = 'printf "%s\\n" "$a" | \\\n  grep -qx b\n'
    assert all(not _early_exit(line) for line in text.splitlines())
    assert _offenders(text) != []


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_hazard_is_real_a_later_write_turns_a_match_into_a_failure() -> None:
    # The producer writes the matching line, then keeps writing after grep -q has exited:
    # it always dies of SIGPIPE, and cannot hang, because grep exits on "a".
    hazard = "set -o pipefail; { echo a; while :; do echo b; done; } | grep -qx a"
    safe = 'set -o pipefail; list=$(printf "a\\nb"); grep -qx -- a <<<"$list"'
    assert subprocess.run(["bash", "-c", hazard], check=False, timeout=10).returncode == 141
    assert subprocess.run(["bash", "-c", safe], check=False, timeout=10).returncode == 0


def test_a_private_checkout_scans_only_published_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path
    (root / ".dualgit").mkdir()
    (root / ".dualgit" / "public.allow").write_text("# roots\nscripts\ntests\n.github\n")
    (root / ".dualgit" / "private.deny").write_text("lab/\nsecret/\nNOTES.md\n*.key\n")
    (root / ".dualgit" / "public.carveout").write_text("tests/lab\n")
    monkeypatch.setitem(globals(), "ROOT", root)
    files = {
        "scripts/a.sh": True,
        ".github/workflows/e.yml": True,
        "tests/lab/run.sh": True,  # denied by name, re-included by the carve-out
        "scripts/secret/b.sh": False,  # a denied directory nested in a public root
        "scripts/NOTES.md": False,  # a denied bare name anywhere
        "scripts/x.key": False,  # a glob
        "lab/d.sh": False,  # not a public root
        "README.md": False,  # a root-level file not in the allow list
    }
    kept = {p.relative_to(root).as_posix() for p in _published([root / f for f in files])}
    assert kept == {f for f, published in files.items() if published}


def test_a_public_checkout_scans_every_tracked_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    files = [tmp_path / "lab" / "d.sh", tmp_path / "scripts" / "a.sh"]
    assert _published(files) == files
