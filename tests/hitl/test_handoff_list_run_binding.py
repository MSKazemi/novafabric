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

"""``nova hitl handoff list`` reports each handoff's run binding.

``run_binding`` compares a handoff's signed ``run_id`` with the capsule's:
``bound`` / ``mismatch`` / ``unbound`` / ``unchecked``. Only ``mismatch`` fails
the command; the other non-bound states are shown, never reported as bound.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from rich.console import Console
from typer.testing import CliRunner

from novafabric.cli import hitl as hitl_cli
from novafabric.cli.main import app
from novafabric.hitl import record_handoff, sign_handoff

FIXTURES = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "conversation"
THREADED = FIXTURES / "threaded-capsule.json"
P3 = FIXTURES / "p3-accountability-capsule.json"  # its handoffs predate run_id

KEY = Ed25519PrivateKey.from_private_bytes(bytes(range(32)))
HUMAN = "human:fp:" + hashlib.sha256(KEY.public_key().public_bytes_raw()).hexdigest()[:16]
AGENT = "agent:spiffe://acme.example/ns/agents/sa/triager"
OTHER_RUN = "01HXAY7M5JZ8R7K4P9DPBYK2ZZ"

runner = CliRunner()


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hitl_cli, "console", Console(width=300))


def _load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def _with_signed_handoff() -> dict[str, Any]:
    """THREADED with one handoff signed for its own run."""
    capsule = _load(THREADED)
    rec = sign_handoff(
        KEY,
        signer=HUMAN,
        run_id=capsule["run_id"],
        turn_ref="t2",
        from_party=AGENT,
        to_party=HUMAN,
        at="2026-07-15T10:00:31Z",
        scope=["refund_decision"],
        reason="above_agent_limit",
    )
    outcome = record_handoff(capsule, rec)
    assert outcome.recorded
    return outcome.capsule


def _write(tmp_path: Path, capsule: dict[str, Any]) -> Path:
    cap = tmp_path / "cap"
    cap.mkdir()
    (cap / "capsule.yaml").write_text(yaml.safe_dump(capsule, sort_keys=False))
    return cap


def _list(cap: Path, *extra: str) -> Any:
    return runner.invoke(app, ["hitl", "handoff", "list", "--capsule", str(cap), *extra])


def test_handoff_for_this_run_is_bound(tmp_path: Path) -> None:
    cap = _write(tmp_path, _with_signed_handoff())
    result = _list(cap, "--json")
    assert result.exception is None, result.output
    assert result.exit_code == 0, result.output
    assert [h["run_binding"] for h in json.loads(result.stdout)["handoffs"]] == ["bound"]
    text = _list(cap)
    assert "run_binding=bound" in " ".join(text.stdout.split())


def test_handoff_replayed_into_another_run_exits_1(tmp_path: Path) -> None:
    capsule = _with_signed_handoff()
    capsule["run_id"] = OTHER_RUN  # the same signed record, now inside another run
    cap = _write(tmp_path, capsule)
    result = _list(cap, "--json")
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    handoff = json.loads(result.stdout)["handoffs"][0]
    assert handoff["run_binding"] == "mismatch"
    assert handoff["signature_check"]["signature"] == "valid", "only the run binding fails"
    text = _list(cap)
    assert text.exit_code == 1
    assert "run_binding=mismatch" in " ".join(text.stdout.split())


def test_old_handoffs_are_unbound_and_do_not_fail(tmp_path: Path) -> None:
    cap = _write(tmp_path, _load(P3))
    result = _list(cap, "--json")
    assert result.exception is None, result.output
    assert result.exit_code == 0, result.output
    assert [h["run_binding"] for h in json.loads(result.stdout)["handoffs"]] == [
        "unbound",
        "unbound",
    ]


def test_capsule_without_run_id_is_unchecked(tmp_path: Path) -> None:
    capsule = _with_signed_handoff()
    del capsule["run_id"]
    cap = _write(tmp_path, capsule)
    result = _list(cap, "--json")
    assert result.exception is None, result.output
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["handoffs"][0]["run_binding"] == "unchecked"
    text = _list(cap)
    assert "run_binding=unchecked" in " ".join(text.stdout.split())


def test_unbound_handoffs_print_their_binding_in_the_table(tmp_path: Path) -> None:
    text = _list(_write(tmp_path, _load(P3)))
    assert text.exception is None, text.output
    assert " ".join(text.stdout.split()).count("run_binding=unbound") == 2
