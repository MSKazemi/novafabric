"""The ``policy_ref`` Rego file is read bounded, regular-file-only and as UTF-8.

``_policy_gate`` read the file with ``Path.read_text`` and caught ``OSError``
only. A non-UTF-8 file raised ``UnicodeDecodeError`` through ``approve_move``
(a traceback, the approval not committed); a FIFO blocked the approve step
until a writer appeared; ``/dev/zero`` was read until memory ran out. Each is
now an "unreadable (fail-closed)" refusal.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.registry.protected_labels import (
    MAX_POLICY_BYTES,
    _policy_gate,
    _read_policy_source,
)


def _record(policy_ref: Path) -> dict[str, Any]:
    return {"policy_ref": str(policy_ref), "asset_name": "triage", "proposed_version": "2"}


def test_utf8_policy_is_read(tmp_path: Path) -> None:
    rego = tmp_path / "ok.rego"
    rego.write_text("package novafabric.authz\n# café\n", encoding="utf-8")
    assert _read_policy_source(rego) == "package novafabric.authz\n# café\n"


def test_policy_at_the_bound_is_read(tmp_path: Path) -> None:
    rego = tmp_path / "big.rego"
    rego.write_bytes(b"#" * MAX_POLICY_BYTES)
    assert len(_read_policy_source(rego)) == MAX_POLICY_BYTES


@pytest.mark.parametrize(
    ("make", "fragment"),
    [
        (lambda p: p.write_bytes(b"package x\n\xff\n"), "not UTF-8"),
        (lambda p: p.write_bytes(b"#" * (MAX_POLICY_BYTES + 1)), "larger than"),
        (lambda p: p.mkdir(), "not a regular file"),
    ],
)
def test_unusable_policy_fails_closed(tmp_path: Path, make: Any, fragment: str) -> None:
    rego = tmp_path / "bad.rego"
    make(rego)
    decision = _policy_gate(_record(rego), "bob")
    allow, reason = decision.allow, decision.reason
    assert allow is False
    assert "fail-closed" in reason and fragment in reason


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs mkfifo")
def test_fifo_policy_fails_closed_without_blocking(tmp_path: Path) -> None:
    fifo = tmp_path / "policy.rego"
    os.mkfifo(fifo)
    decision = _policy_gate(_record(fifo), "bob")
    allow, reason = decision.allow, decision.reason
    assert allow is False
    assert "not a regular file" in reason


@pytest.mark.skipif(not Path("/dev/zero").exists() or sys.platform == "win32",
                    reason="needs /dev/zero")
def test_device_policy_is_not_read(tmp_path: Path) -> None:
    decision = _policy_gate(_record(Path("/dev/zero")), "bob")
    allow, reason = decision.allow, decision.reason
    assert allow is False
    assert "not a regular file" in reason
