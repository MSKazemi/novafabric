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

"""CLI tests for ``nova promote direct --slsa-provenance`` (NF-031, ADR-0096)."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import serialization
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.intoto import dsse_pae
from novafabric.registry.service import get_asset
from novafabric.trust.keyring import ensure_keypair

runner = CliRunner()


@pytest.fixture
def promote_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(tmp_path / "reg.db"))
    monkeypatch.setenv("HOME", str(tmp_path))  # isolate the keyring under a temp HOME
    return tmp_path


def _register_model(fixtures_dir: Path) -> None:
    result = runner.invoke(app, ["register", str(fixtures_dir / "valid_model.yaml")])
    assert result.exit_code == 0, result.output


def test_slsa_provenance_emitted_and_signed(
    promote_env: Path, fixtures_dir: Path
) -> None:
    _register_model(fixtures_dir)
    out = promote_env / "prov.slsa.json"
    result = runner.invoke(
        app,
        [
            "promote", "direct", "fraud-model@1.0.0", "--to", "staging",
            "--slsa-provenance", "--slsa-out", str(out), "--identity", "tester",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "SLSA provenance written" in result.output
    assert out.exists()

    envelope = json.loads(out.read_text())
    assert envelope["payloadType"] == "application/vnd.in-toto+json"
    statement = json.loads(base64.b64decode(envelope["payload"]))
    assert statement["predicateType"] == "https://slsa.dev/provenance/v1"
    assert statement["subject"][0]["name"] == "fraud-model@1.0.0"
    # subject digest is the sha256 of the registered spec_json
    assert len(statement["subject"][0]["digest"]["sha256"]) == 64
    assert statement["predicate"]["runDetails"]["byproducts"][0]["content"] == "promoted"

    # signature verifies against the keyring public key
    priv, _fp = ensure_keypair("tester")
    pae = dsse_pae(envelope["payloadType"], base64.b64decode(envelope["payload"]))
    priv.public_key().verify(base64.b64decode(envelope["signatures"][0]["sig"]), pae)


def test_subject_digest_of_an_archived_asset_is_that_of_the_stored_bytes(
    promote_env: Path, fixtures_dir: Path
) -> None:
    """Archiving works when the spec is not UTF-8 text, and nothing else may be signed for it."""
    _register_model(fixtures_dir)
    from novafabric.registry.store import get_connection

    with get_connection() as connection:
        connection.execute("UPDATE assets SET spec_json = CAST(? AS TEXT)", (b"{\xff",))
    connection.close()
    out = promote_env / "prov.slsa.json"
    result = runner.invoke(
        app,
        [
            "promote", "direct", "fraud-model@1.0.0", "--to", "archived",
            "--slsa-provenance", "--slsa-out", str(out), "--identity", "tester",
        ],
    )
    assert result.exit_code == 0, result.output
    statement = json.loads(base64.b64decode(json.loads(out.read_text())["payload"]))
    assert statement["subject"][0]["digest"]["sha256"] == hashlib.sha256(b"{\xff").hexdigest()


def test_subject_digest_matches_spec_json(promote_env: Path, fixtures_dir: Path) -> None:
    _register_model(fixtures_dir)
    out = promote_env / "prov.slsa.json"
    runner.invoke(
        app,
        [
            "promote", "direct", "fraud-model@1.0.0", "--to", "staging",
            "--slsa-provenance", "--slsa-out", str(out), "--identity", "tester",
        ],
    )
    from novafabric.registry.store import get_connection, init_schema

    conn = get_connection(promote_env / "reg.db")
    init_schema(conn)
    try:
        row = conn.execute(
            "SELECT spec_json FROM assets WHERE name = ? AND version = ?",
            ("fraud-model", "1.0.0"),
        ).fetchone()
    finally:
        conn.close()
    expected = hashlib.sha256(row["spec_json"].encode("utf-8")).hexdigest()
    statement = json.loads(base64.b64decode(json.loads(out.read_text())["payload"]))
    assert statement["subject"][0]["digest"]["sha256"] == expected


def test_default_no_flag_emits_no_provenance(
    promote_env: Path, fixtures_dir: Path
) -> None:
    _register_model(fixtures_dir)
    result = runner.invoke(
        app, ["promote", "direct", "fraud-model@1.0.0", "--to", "staging"]
    )
    assert result.exit_code == 0, result.output
    assert "SLSA provenance" not in result.output
    assert not (promote_env / "fraud-model-1.0.0.slsa.json").exists()


def test_provenance_verifiable_via_verify_envelope_cli(
    promote_env: Path, fixtures_dir: Path
) -> None:
    _register_model(fixtures_dir)
    out = promote_env / "prov.slsa.json"
    runner.invoke(
        app,
        [
            "promote", "direct", "fraud-model@1.0.0", "--to", "staging",
            "--slsa-provenance", "--slsa-out", str(out), "--identity", "tester",
        ],
    )
    priv, _fp = ensure_keypair("tester")
    pub_pem = priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    pub_path = promote_env / "pub.pem"
    pub_path.write_bytes(pub_pem)
    result = runner.invoke(
        app, ["verify-envelope", str(out), "--key", str(pub_path)]
    )
    assert result.exit_code == 0, result.output
    assert "verified" in result.output


def _record_eval(passed: bool, score: float) -> None:
    """One eval_results row for the model, as `nova eval agent` would store it."""
    import uuid

    from novafabric.registry.service import get_asset
    from novafabric.registry.store import get_connection, init_schema

    asset = get_asset("fraud-model", "1.0.0")
    conn = get_connection()
    init_schema(conn)
    conn.execute(
        "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (str(uuid.uuid4()), asset["id"], "accuracy", int(passed),
         json.dumps({"score": score}), "2026-10-24T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()


def _ml_provenance(promote_env: Path, name: str) -> dict:  # type: ignore[type-arg]
    out = promote_env / f"{name}.slsa.json"
    result = runner.invoke(
        app,
        [
            "promote", "direct", "fraud-model@1.0.0", "--to", "staging",
            "--slsa-provenance", "--slsa-ml-profile", "--slsa-out", str(out),
            "--identity", "tester",
        ],
    )
    assert result.exit_code == 0, result.output
    assert "SLSA-for-ML SLSA provenance written" in result.output
    statement = json.loads(base64.b64decode(json.loads(out.read_text())["payload"]))
    assert statement["predicate"]["buildDefinition"]["buildType"] == (
        "https://novafabric.dev/promote-ml/v1"
    )
    return {b["name"]: b for b in statement["predicate"]["runDetails"]["byproducts"]}


def test_slsa_ml_profile_digests_the_recorded_eval_verdict(
    promote_env: Path, fixtures_dir: Path
) -> None:
    """Review cli-b-13: the digest hashed the CLI's own constants (asset, decision,
    gate), so any two promotions of one asset carried the same "verdict"."""
    from novafabric.registry.service import eval_verdict_sha256, get_asset

    _register_model(fixtures_dir)
    _record_eval(passed=True, score=0.91)
    digest = _ml_provenance(promote_env, "a")["eval-verdict"]["digest"]["sha256"]
    asset_id = get_asset("fraud-model", "1.0.0")["id"]
    assert digest == eval_verdict_sha256(asset_id)  # the recorded rows, not CLI constants
    _record_eval(passed=False, score=0.40)
    assert eval_verdict_sha256(asset_id) not in (None, digest)


def test_slsa_ml_profile_without_an_eval_verdict_claims_none(
    promote_env: Path, fixtures_dir: Path
) -> None:
    _register_model(fixtures_dir)
    byproducts = _ml_provenance(promote_env, "none")
    assert "eval-verdict" not in byproducts



def _gate_names(result_path: Path) -> set[str]:
    statement = json.loads(base64.b64decode(json.loads(result_path.read_text())["payload"]))
    byproducts = statement["predicate"]["runDetails"]["byproducts"]
    return {b["name"] for b in byproducts} & {"promotion-gate", "gate-rule"}


def _promote_with_gate(ref: str, out: Path, *extra: str, confirm: str = "") -> str:
    result = runner.invoke(
        app,
        [
            "promote", "direct", ref, "--to", "staging", "--significance-gate",
            "--slsa-provenance", "--slsa-out", str(out), "--identity", "tester", *extra,
        ],
        input=confirm,
    )
    assert result.exit_code == 0, result.output
    return result.output


def test_no_gate_entry_for_a_model(promote_env: Path, fixtures_dir: Path) -> None:
    _register_model(fixtures_dir)
    out = promote_env / "model.slsa.json"
    output = _promote_with_gate("fraud-model@1.0.0", out, "--slsa-ml-profile")
    assert "did not run" in output
    assert _gate_names(out) == set()


def test_no_gate_entry_for_a_forced_agent(promote_env: Path, fixtures_dir: Path) -> None:
    result = runner.invoke(app, ["register", str(fixtures_dir / "valid_agent.yaml")])
    assert result.exit_code == 0, result.output
    out = promote_env / "forced.slsa.json"
    output = _promote_with_gate(
        "kube-rca-agent@v1.0.0", out, "--force", confirm="kube-rca-agent\n"
    )
    assert "did not run" in output
    assert _gate_names(out) == set()


def test_gate_entry_when_the_gate_ran(promote_env: Path, fixtures_dir: Path) -> None:
    from novafabric.registry.service import get_asset
    from novafabric.registry.store import get_connection, init_schema

    result = runner.invoke(app, ["register", str(fixtures_dir / "valid_agent.yaml")])
    assert result.exit_code == 0, result.output
    asset = get_asset("kube-rca-agent", "v1.0.0")
    conn = get_connection()
    init_schema(conn)
    conn.execute(
        "INSERT INTO eval_results (id, asset_id, suite_name, passed, score_json, run_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        ("eval-1", asset["id"], "basic", 1, "{}", "2026-10-24T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()
    out = promote_env / "ran.slsa.json"
    output = _promote_with_gate("kube-rca-agent@v1.0.0", out)
    assert "did not run" not in output
    assert _gate_names(out) == {"promotion-gate"}


def test_unwritable_slsa_out_is_refused_before_the_promotion(
    promote_env: Path, fixtures_dir: Path
) -> None:
    """The asset moved to staging first, so the command could not be run again."""
    _register_model(fixtures_dir)
    out = promote_env / "missing" / "prov.json"
    result = runner.invoke(
        app,
        [
            "promote", "direct", "fraud-model@1.0.0", "--to", "staging",
            "--slsa-provenance", "--slsa-out", str(out), "--identity", "tester",
        ],
    )
    assert result.exit_code == 2, result.output
    assert "Promoted" not in result.output
    assert get_asset("fraud-model", "1.0.0")["status"] == "development"


def test_unwritable_default_slsa_file_is_refused_before_the_promotion(
    promote_env: Path, fixtures_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register_model(fixtures_dir)
    monkeypatch.chdir(promote_env)
    (promote_env / "fraud-model-1.0.0.slsa.json").mkdir()
    result = runner.invoke(
        app,
        ["promote", "direct", "fraud-model@1.0.0", "--to", "staging", "--slsa-provenance"],
    )
    assert result.exit_code == 2, result.output
    assert get_asset("fraud-model", "1.0.0")["status"] == "development"
