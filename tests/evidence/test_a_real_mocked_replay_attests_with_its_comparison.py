"""A real mocked replay's fidelity block backs a ``semantic-match`` end to end.

``nova capture`` runs an agent process; ``nova replay`` re-runs it with the recorded
responses. The re-performance attestation built from that result records the comparison
(the shapes the replay emits, not hand-built ones), the signer accepts it, and the
safety-case compiler counts it as support.
"""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest
import yaml
from _mocked_replay_agent import openai_body
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.comparison_support import comparison_backs_match
from novafabric.evidence.reperformance import (
    build_reperformance_attestation,
    sign_reperformance,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.replay._result import ReplayResult

pytest.importorskip("openai")

runner = CliRunner()

AGENT = r'''
import json, os
import httpx, openai

CANNED = json.loads(os.environ.get("FID_CANNED") or "null")


def handler(request):
    if CANNED is None:
        raise RuntimeError("network reached during replay")
    return httpx.Response(200, json=CANNED)


client = openai.OpenAI(
    api_key="test-key", http_client=httpx.Client(transport=httpx.MockTransport(handler))
)
resp = client.chat.completions.create(
    model="gpt-4o", messages=[{"role": "user", "content": "hi"}]
)
print("answer:", resp.choices[0].message.content)
'''


def _result_from(replay_dir: Path) -> ReplayResult:
    data = yaml.safe_load((replay_dir / "replay_result.yaml").read_text())
    known = {f.name for f in dataclasses.fields(ReplayResult)}
    return ReplayResult(**{k: v for k, v in data.items() if k in known})


def test_a_real_faithful_replay_is_attested_with_a_comparison_that_backs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("FORCE_COLOR", "COLORTERM", "FID_CANNED"):
        monkeypatch.delenv(var, raising=False)
    agent = tmp_path / "agent.py"
    agent.write_text(AGENT)
    runs, replays = tmp_path / "runs", tmp_path / "replays"
    monkeypatch.setenv("FID_CANNED", json.dumps(openai_body(content="Paris", rid="r1")))
    runner.invoke(app, ["capture", "--output-dir", str(runs), sys.executable, str(agent)])
    monkeypatch.delenv("FID_CANNED")
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]
    result = runner.invoke(app, ["replay", str(capsule), "-o", str(replays)])
    (replay_dir,) = list(replays.iterdir())
    replay = _result_from(replay_dir)
    assert replay.fidelity and replay.fidelity["verdict"] == "faithful", (result.output, replay)

    attestation = build_reperformance_attestation(capsule, replay, replay_capsule=replay_dir)
    assert attestation.match == "semantic-match"
    assert comparison_backs_match(attestation.model_dump())
    priv, _ = generate_keypair(tmp_path / "keys")
    assert attestation.notes is None or "not bound" not in attestation.notes
    assert sign_reperformance(
        attestation, LocalSigner(priv), replay_capsule=replay_dir, original_capsule=capsule
    )[
        "signatures"
    ]
