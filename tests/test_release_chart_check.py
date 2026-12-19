# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Offline tests for ``scripts/release_chart_check.py`` (issue #221, chart signing).

The helper reads the digest ``helm pull`` printed and decides which releases must carry a chart
signature. Nothing here touches a registry: the inputs are strings and temp files.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "release_chart_check.py"

_spec = importlib.util.spec_from_file_location("release_chart_check_script", SCRIPT)
assert _spec and _spec.loader
rc = importlib.util.module_from_spec(_spec)
sys.modules["release_chart_check_script"] = rc
_spec.loader.exec_module(rc)

DIGEST = "sha256:" + "ab" * 32
PULL_OK = f"Pulled: ghcr.io/o/charts/novafabric:0.116.0\nDigest: {DIGEST}\n"


def test_the_cut_over_constant_is_the_agreed_release() -> None:
    assert rc.FIRST_SIGNED_CHART_VERSION == "0.116.0"


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("0.114.0", False),
        ("0.115.0", False),  # the release before the slice: published unsigned
        ("0.115.1", False),
        ("0.115.99", False),
        ("0.9.0", False),  # numeric, not text, order: 9 < 115
        ("0.99.99", False),
        ("0.116.0", True),
        ("0.116.1", True),
        ("0.117.0", True),
        ("0.200.0", True),
        ("1.0.0", True),
        ("0.0.1", False),
    ],
)
def test_the_signature_is_required_from_the_cut_over_release_on(
    version: str, expected: bool
) -> None:
    assert rc.requires_signature(version) is expected


@pytest.mark.parametrize(
    "version",
    [
        "",
        "0.116",
        "v0.116.0",
        "0.116.0rc1",
        "0.116.0-1",
        "0.116.0\n0.1.0",
        "01.115.0",
        "latest",
        " 0.116.0",
        "0.116.x",
    ],
)
def test_anything_but_a_plain_release_version_is_refused(version: str) -> None:
    with pytest.raises(rc.ChartCheckError):
        rc.requires_signature(version)


def test_the_digest_is_read_from_the_helm_pull_output() -> None:
    assert rc.chart_digest(PULL_OK) == DIGEST
    assert rc.chart_digest(f"Digest:   {DIGEST}  \n") == DIGEST


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Pulled: x\n",
        PULL_OK + f"Digest: sha256:{'cd' * 32}\n",  # two digests: never pick one
        PULL_OK + PULL_OK,  # the same digest twice is still not the shape helm prints
        "Digest: sha256:" + "ab" * 31 + "\n",  # short
        "Digest: sha256:" + "AB" * 32 + "\n",  # upper case
        "Digest: sha512:" + "ab" * 32 + "\n",
        "Digest: latest\n",
        "Digest:\n",
        f"digest: {DIGEST}\n",  # not the key helm prints
        f"  Digest: {DIGEST}\n",  # indented: part of something else
        f"Digest: {DIGEST} extra\n",
    ],
)
def test_a_missing_repeated_or_malformed_digest_is_refused(text: str) -> None:
    with pytest.raises(rc.ChartCheckError):
        rc.chart_digest(text)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


def test_the_cli_prints_the_digest(tmp_path: Path) -> None:
    log = tmp_path / "pull.log"
    log.write_text(PULL_OK, encoding="utf-8")
    proc = _run("digest", str(log))
    assert (proc.returncode, proc.stdout) == (0, DIGEST + "\n")


def test_the_cli_digest_fails_closed_on_bad_input(tmp_path: Path) -> None:
    bad = tmp_path / "bad.log"
    bad.write_text("nothing\n", encoding="utf-8")
    binary = tmp_path / "bin.log"
    binary.write_bytes(b"\xff\xfe\x00")
    huge = tmp_path / "huge.log"
    huge.write_bytes(b"x" * (rc.MAX_LOG_BYTES + 1))
    for path in (bad, binary, huge, tmp_path / "missing.log", tmp_path):
        proc = _run("digest", str(path))
        assert proc.returncode == rc.EXIT_NO_DIGEST, path
        assert proc.stdout == ""
        assert "Traceback" not in proc.stderr


def test_the_cli_requires_signature_prints_true_or_false() -> None:
    assert _run("requires-signature", "0.115.0").stdout == "false\n"
    assert _run("requires-signature", "0.116.0").stdout == "true\n"
    bad = _run("requires-signature", "latest")
    assert (bad.returncode, bad.stdout) == (rc.EXIT_USAGE, "")
    assert "Traceback" not in bad.stderr


def test_the_script_is_standard_library_only() -> None:
    import ast

    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported = {
        (node.module or "").split(".")[0]
        if isinstance(node, ast.ImportFrom)
        else alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in (node.names if isinstance(node, ast.Import) else [ast.alias(name="")])
    }
    assert imported <= set(sys.stdlib_module_names), imported - set(sys.stdlib_module_names)
