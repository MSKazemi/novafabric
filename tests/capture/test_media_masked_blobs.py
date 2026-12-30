"""A secret inside a stored media blob: record, manifest and blob agree after masking.

The seal-time secret scan rewrites a text blob (or drops a binary one). The media
reference and the manifest ``Artifact`` have to follow, or ``nova validate`` fails on
a capsule NovaFabric itself wrote. Fake keys are built from two pieces.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import textwrap
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.capsule._relist import (
    RelistError,
    carried_forward,
    listed_digests,
    matching_entries,
    relist,
    stale_entries,
)
from novafabric.capture import secrets
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.media import (
    MEDIA_CAPTURE_ENV,
    reconcile_masked_media,
    verify_media_blobs,
)
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.capture.recover import redact_after_failed_finalise
from novafabric.cli.main import app
from novafabric.replay._request_compare import rewritten_at_capture

runner = CliRunner()
RUN_ID = "01HXMASKEDMEDIA00000000000"

KEY = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
TEXT_DOC = f"deploy notes\ntoken {KEY}\nend\n".encode()
BINARY_DOC = b"\x89PNG\r\n\x1a\n\x00\x00 " + KEY.encode() + b" \x00\x00"

WORKLOAD = textwrap.dedent(
    """\
    import base64, os
    from pathlib import Path
    from novafabric.capture.capsule import CapsuleWriter

    capsule_dir = Path(os.environ["NOVAFABRIC_CAPSULE_DIR"])
    w = CapsuleWriter(run_id=capsule_dir.name, base_dir=capsule_dir.parent)
    w._dir = capsule_dir
    doc = base64.b64decode({doc!r})
    part = {{"type": "document", "source": {{
        "type": "base64", "media_type": "text/plain",
        "data": base64.b64encode(doc).decode()}}}}
    for call in ("01HXCA7700000000000000MED1", "01HXCA7700000000000000MED2"):
        w.append_model_call({{
            "schema_version": "0.1.0",
            "model_call_id": call,
            "gen_ai.system": "anthropic",
            "gen_ai.request.model": "claude-x",
            "gen_ai.request.messages": [{{"role": "user", "content": [part, part]}}],
            "gen_ai.response.choices": [],
            "status": "success",
        }})
    """
)


@pytest.fixture
def sealing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    done = runner.invoke(app, ["seal", "init", "--home", str(home)])
    assert done.exit_code == 0, done.output


def _capture_doc(tmp_path: Path, doc: bytes) -> Path:
    script = tmp_path / "workload.py"
    script.write_text(WORKLOAD.format(doc=base64.b64encode(doc).decode()))
    result = CaptureOrchestrator(base_dir=tmp_path / "runs", capture_media=True).run(
        command=[sys.executable, str(script)]
    )
    assert result.exit_code == 0
    assert result.sealed
    return result.capsule_dir


def _media(capsule: Path) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for line in (capsule / "model-calls.jsonl").read_text().splitlines():
        for message in json.loads(line)["gen_ai.request.messages"]:
            found += [p["media"] for p in message["content"] if "media" in p]
    return found


def _outputs(capsule: Path) -> list[dict[str, Any]]:
    outputs: list[dict[str, Any]] = yaml.safe_load((capsule / "capsule.yaml").read_text())[
        "outputs"
    ]
    return outputs


def _assert_clean_and_valid(capsule: Path) -> None:
    for path in capsule.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path
    for command in ("validate", "verify"):
        done = runner.invoke(app, [command, str(capsule)])
        assert done.exit_code == 0, done.output


def _assert_agrees(capsule: Path, parts: list[dict[str, Any]]) -> None:
    """Every part, the one blob and the one manifest entry name the same bytes."""
    (blob,) = (capsule / "outputs").glob("*.*")
    data = blob.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    assert blob.stem == digest
    for part in parts:
        assert part["content_hash"] == f"sha256:{digest}"
        assert part["byte_size"] == len(data)
        assert part["blob_ref"] == f"outputs/{blob.name}"
        assert part["redacted"] is True
    (artifact,) = _outputs(capsule)
    assert artifact["path"] == f"outputs/{blob.name}"
    assert artifact["content_hash"] == f"sha256:{digest}"
    assert artifact["size_bytes"] == len(data)


@pytest.mark.usefixtures("sealing")
def test_a_masked_text_blob_is_readdressed_for_every_reference(tmp_path: Path) -> None:
    capsule = _capture_doc(tmp_path, TEXT_DOC)

    parts = _media(capsule)
    assert len(parts) == 4
    _assert_agrees(capsule, parts)
    _assert_clean_and_valid(capsule)


@pytest.mark.usefixtures("sealing")
def test_a_dropped_binary_blob_leaves_a_reference_without_bytes(tmp_path: Path) -> None:
    capsule = _capture_doc(tmp_path, BINARY_DOC)

    for part in _media(capsule):
        assert part["blob_ref"] is None
        assert part["redacted"] is True
        # The bytes are gone; what the model saw is still identified.
        assert part["content_hash"] == f"sha256:{hashlib.sha256(BINARY_DOC).hexdigest()}"
        assert part["byte_size"] == len(BINARY_DOC)
    assert _outputs(capsule) == []
    _assert_clean_and_valid(capsule)


@pytest.mark.usefixtures("sealing")
def test_a_blob_without_a_secret_is_left_as_captured(tmp_path: Path) -> None:
    doc = b"nothing to mask here\n"
    capsule = _capture_doc(tmp_path, doc)

    digest = hashlib.sha256(doc).hexdigest()
    for part in _media(capsule):
        assert part["content_hash"] == f"sha256:{digest}"
        assert part["redacted"] is False
    assert (capsule / "outputs" / f"{digest}.bin").read_bytes() == doc
    _assert_clean_and_valid(capsule)


@pytest.mark.usefixtures("sealing")
def test_a_masked_converse_blob_validates_and_verifies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("boto3")
    from _bedrock_agent import write_agent

    agent = write_agent(tmp_path)
    for var in ("AWS_ENDPOINT_URL_BEDROCK_RUNTIME", "AWS_ENDPOINT_URL_BEDROCK",
                "AWS_ENDPOINT_URL", "AWS_PROFILE", "AWS_ACCESS_KEY_ID",
                "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-aws-config"))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-aws-credentials"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AGENT_OUT", str(tmp_path / "out.json"))
    monkeypatch.setenv("AGENT_SIDE", str(tmp_path / "side.log"))
    monkeypatch.setenv("AGENT_PLAN", json.dumps([{"op": "converse", "media": True}]))
    monkeypatch.setenv("BEDROCK_IMAGE", TEXT_DOC.decode())

    runs = tmp_path / "runs"
    done = runner.invoke(
        app,
        ["capture", "--capture-media", "--output-dir", str(runs), sys.executable, str(agent)],
    )
    assert done.exit_code == 0, done.output
    (capsule,) = [p for p in runs.iterdir() if (p / "capsule.yaml").exists()]

    parts = _media(capsule)
    assert parts
    _assert_agrees(capsule, parts)
    _assert_clean_and_valid(capsule)


def _raw_capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CapsuleWriter:
    """A capsule as a workload leaves it: a model call and its blob, not yet scanned."""
    monkeypatch.setenv(MEDIA_CAPTURE_ENV, "1")
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / "runs")
    writer.open()
    writer.append_model_call({
        "schema_version": "0.1.0",
        "model_call_id": "01HXCA7700000000000000MED1",
        "gen_ai.system": "anthropic",
        "gen_ai.request.model": "claude-x",
        "gen_ai.request.messages": [{"role": "user", "content": [{
            "type": "document",
            "source": {"type": "base64", "media_type": "text/plain",
                       "data": base64.b64encode(TEXT_DOC).decode()},
        }]}],
        "gen_ai.response.choices": [],
        "status": "success",
    })
    return writer


def _assert_media_agrees_without_key(capsule: Path) -> None:
    (part,) = _media(capsule)
    assert part["redacted"] is True
    assert verify_media_blobs(capsule) == []
    for path in capsule.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path


def test_an_in_process_capsule_reconciles_its_masked_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _raw_capsule(tmp_path, monkeypatch)
    finalize_in_process_capsule(
        writer.capsule_dir,
        {"schema_version": "0.1.0", "run_id": RUN_ID, "outputs": []},
        run_id=RUN_ID, writer=writer,
    )
    _assert_media_agrees_without_key(writer.capsule_dir)


def test_a_recovered_capsule_reconciles_its_masked_blob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    writer = _raw_capsule(tmp_path, monkeypatch)
    outcome = redact_after_failed_finalise(RUN_ID, writer.capsule_dir)
    assert outcome.status != "failed"
    _assert_media_agrees_without_key(writer.capsule_dir)


def _stored_part(capsule: Path, data: bytes) -> dict[str, Any]:
    digest = hashlib.sha256(data).hexdigest()
    return {
        "type": "document", "media_type": "text/plain", "content_hash": f"sha256:{digest}",
        "byte_size": len(data), "redacted": False, "blob_ref": f"outputs/{digest}.bin",
    }


def _write_call(capsule: Path, media: dict[str, Any]) -> str:
    text = json.dumps({"gen_ai.request.messages": [
        {"role": "user", "content": [{"type": "document", "media": media}]}
    ]}) + "\n"
    (capsule / "model-calls.jsonl").write_text(text)
    return text


@pytest.mark.parametrize("hash_before", ["sha256:" + "0" * 64, None])
def test_a_blob_the_scan_did_not_read_as_recorded_is_not_repaired(
    tmp_path: Path, hash_before: str | None
) -> None:
    """A blob that differed before the scan (or was never scanned) stays an error."""
    media = _stored_part(tmp_path, b"as recorded")
    text = _write_call(tmp_path, media)
    (tmp_path / "outputs").mkdir()
    (tmp_path / media["blob_ref"]).write_bytes(b"changed by someone")
    targets = [] if hash_before is None else [
        {"ref": media["blob_ref"], "hash_before_redaction": hash_before}
    ]

    assert reconcile_masked_media(tmp_path, {"targets": targets}) == []
    assert (tmp_path / "model-calls.jsonl").read_text() == text
    assert (tmp_path / media["blob_ref"]).read_bytes() == b"changed by someone"


def test_a_blob_ref_outside_the_blob_store_is_never_touched(tmp_path: Path) -> None:
    media = {**_stored_part(tmp_path, b"x"), "blob_ref": "env.lock"}
    text = _write_call(tmp_path, media)
    (tmp_path / "env.lock").write_text("changed")
    proof = {"targets": [{"ref": "env.lock", "hash_before_redaction": media["content_hash"]}]}

    assert reconcile_masked_media(tmp_path, proof) == []
    assert (tmp_path / "model-calls.jsonl").read_text() == text
    assert (tmp_path / "env.lock").read_text() == "changed"


def test_replay_does_not_compare_a_request_whose_stored_media_was_masked() -> None:
    media = {"type": "document", "redacted": True, "blob_ref": "outputs/x.bin"}
    record = {"gen_ai.request.messages": [{"role": "user", "content": [{"media": media}]}]}
    assert rewritten_at_capture(record) == (True, False)
    # Withheld bytes keep the original hash and size, so they still compare.
    media["blob_ref"] = None
    assert rewritten_at_capture(record) == (False, False)


def _captured_by_older_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: bytes) -> Path:
    """An unsealed capsule whose capture had no rule for the key in *doc*."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    script = tmp_path / "workload.py"
    script.write_text(WORKLOAD.format(doc=base64.b64encode(doc).decode()))
    with monkeypatch.context() as older:
        for rules in ("_RULES", "_DROP_RULES", "_BINARY_BLOCK_RULES", "_NAME_RULES"):
            older.setattr(f"novafabric.capture.secrets.{rules}", [])
        result = CaptureOrchestrator(base_dir=tmp_path / "runs", capture_media=True).run(
            command=[sys.executable, str(script)]
        )
    assert result.exit_code == 0
    assert not result.sealed
    assert KEY.encode() in b"".join(
        p.read_bytes() for p in (result.capsule_dir / "outputs").glob("*.*")
    )
    return result.capsule_dir


def _assert_valid_and_listed(capsule: Path) -> None:
    for path in capsule.rglob("*"):
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path
    done = runner.invoke(app, ["validate", str(capsule)])
    assert done.exit_code == 0, done.output
    assert stale_entries(capsule) == ()
    listed = listed_digests(capsule)
    for path in (capsule / "outputs").glob("*.*"):
        assert f"outputs/{path.name}" in listed


def test_nova_redact_readdresses_a_blob_it_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)

    done = runner.invoke(app, ["redact", str(capsule)])

    assert done.exit_code == 0, done.output
    _assert_agrees(capsule, _media(capsule))
    _assert_valid_and_listed(capsule)


def test_nova_redact_leaves_no_bytes_behind_a_blob_it_drops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, BINARY_DOC)

    done = runner.invoke(app, ["redact", str(capsule)])

    assert done.exit_code == 0, done.output
    for part in _media(capsule):
        assert part["blob_ref"] is None
        assert part["redacted"] is True
    assert _outputs(capsule) == []
    _assert_valid_and_listed(capsule)


def test_the_server_redaction_readdresses_a_blob_it_rewrites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)
    client = TestClient(create_app(
        token="t", capsule_dir=capsule.parent, static_dir=None,
        db_path=tmp_path / "registry.db",
    ), base_url="http://localhost")

    done = client.post(
        f"/api/runs/{capsule.name}/redact",
        json={"confirmed": True},
        headers={"Authorization": "Bearer t"},
    )

    assert done.status_code == 200, done.text
    _assert_agrees(capsule, _media(capsule))
    _assert_valid_and_listed(capsule)


def test_a_rerun_repairs_the_digests_after_the_server_could_not_list_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)
    client = TestClient(create_app(
        token="t", capsule_dir=capsule.parent, static_dir=None,
        db_path=tmp_path / "registry.db",
    ), base_url="http://localhost")

    def refuse(*args: object, **kwargs: object) -> None:
        raise RelistError("no space left")

    with monkeypatch.context() as failing:
        failing.setattr("novafabric.capsule._relist.relist", refuse)
        for _ in range(2):
            done = client.post(
                f"/api/runs/{capsule.name}/redact",
                json={"confirmed": True},
                headers={"Authorization": "Bearer t"},
            )
            assert done.status_code == 200, done.text
    assert stale_entries(capsule) != ()

    again = runner.invoke(app, ["redact", str(capsule)])

    assert again.exit_code == 0, again.output
    assert stale_entries(capsule) == ()
    _assert_valid_and_listed(capsule)
    _assert_proof_matches_the_disk(capsule)


def _rewrite_media(capsule: Path, change: Callable[[int, dict[str, Any]], None]) -> None:
    """Apply *change* to every media block, then list the stream as it now is."""
    path = capsule / "model-calls.jsonl"
    records = [json.loads(line) for line in path.read_text().splitlines()]
    index = 0
    for record in records:
        for message in record["gen_ai.request.messages"]:
            for part in message["content"]:
                change(index, part["media"])
                index += 1
    before = matching_entries(capsule, ["model-calls.jsonl"])
    path.write_text("".join(json.dumps(r) + "\n" for r in records))
    relist(capsule, before)


@pytest.mark.parametrize("size", [None, "many", [1], 1e999], ids=["null", "text", "list", "inf"])
def test_nova_redact_finishes_when_a_media_block_has_no_usable_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: object
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)
    _rewrite_media(capsule, lambda _i, media: media.update(byte_size=size))

    done = runner.invoke(app, ["redact", str(capsule)])

    assert done.exit_code == 0, (done.output, done.exception)
    assert (capsule / "redaction-proof.json").is_file()
    assert stale_entries(capsule) == ()
    _assert_agrees(capsule, _media(capsule))


def test_nova_redact_finishes_when_a_name_is_not_a_string(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)
    _rewrite_media(capsule, lambda i, media: i == 3 and media.update(blob_ref=["x"]))
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest["outputs"].append({"name": "odd", "path": ["x"]})
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))

    done = runner.invoke(app, ["redact", str(capsule)])

    assert done.exit_code == 0, (done.output, done.exception)
    assert (capsule / "redaction-proof.json").is_file()
    assert stale_entries(capsule) == ()
    _assert_agrees_in(capsule, _media(capsule)[:3])
    _assert_proof_matches_the_disk(capsule)


def _assert_agrees_in(capsule: Path, parts: list[dict[str, Any]]) -> None:
    (blob,) = (capsule / "outputs").glob("*.*")
    assert {p["blob_ref"] for p in parts} == {f"outputs/{blob.name}"}


def test_nova_redact_lists_both_names_of_the_same_rewritten_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)
    (blob,) = (capsule / "outputs").glob("*.*")
    twin = blob.with_suffix(".pdf")
    twin.write_bytes(blob.read_bytes())

    def point_some_at_the_twin(index: int, media: dict[str, Any]) -> None:
        if index % 2:
            media["blob_ref"] = f"outputs/{twin.name}"

    _rewrite_media(capsule, point_some_at_the_twin)
    relist(capsule, {}, created=[f"outputs/{twin.name}"])

    done = runner.invoke(app, ["redact", str(capsule)])

    assert done.exit_code == 0, (done.output, done.exception)
    assert len(list((capsule / "outputs").glob("*.*"))) == 2
    _assert_valid_and_listed(capsule)


def _assert_proof_matches_the_disk(capsule: Path) -> None:
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    for target in proof["targets"]:
        ref = target["ref"]
        if ref != "model-calls.jsonl" and not ref.startswith("outputs/"):
            continue
        path = capsule / ref
        data = path.read_bytes() if path.is_file() else b""
        assert target["hash_after_redaction"] == f"sha256:{hashlib.sha256(data).hexdigest()}", ref
    refs = {t["ref"] for t in proof["targets"]}
    assert {f"outputs/{p.name}" for p in (capsule / "outputs").glob("*.*")} <= refs


@pytest.mark.parametrize("doc", [TEXT_DOC, BINARY_DOC], ids=["rewritten", "dropped"])
def test_the_redaction_proof_matches_the_media_left_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: bytes
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, doc)

    done = runner.invoke(app, ["redact", str(capsule)])

    assert done.exit_code == 0, done.output
    _assert_proof_matches_the_disk(capsule)


def test_a_rerun_repairs_the_digests_a_failed_listing_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)

    def refuse(*args: object, **kwargs: object) -> None:
        raise RelistError("no space left")

    with monkeypatch.context() as failing:
        failing.setattr("novafabric.cli.redact.relist", refuse)
        first = runner.invoke(app, ["redact", str(capsule)])
    assert first.exit_code == 1, first.output
    assert stale_entries(capsule) != ()

    again = runner.invoke(app, ["redact", str(capsule)])

    assert again.exit_code == 0, again.output
    _assert_agrees(capsule, _media(capsule))
    _assert_valid_and_listed(capsule)
    _assert_proof_matches_the_disk(capsule)


@pytest.mark.parametrize("failures", [2, 3])
def test_a_rerun_repairs_the_digests_after_the_listing_failed_more_than_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)

    def refuse(*args: object, **kwargs: object) -> None:
        raise RelistError("no space left")

    with monkeypatch.context() as failing:
        failing.setattr("novafabric.cli.redact.relist", refuse)
        for _ in range(failures):
            refused = runner.invoke(app, ["redact", str(capsule)])
            assert refused.exit_code == 1, refused.output

    again = runner.invoke(app, ["redact", str(capsule)])

    assert again.exit_code == 0, again.output
    assert stale_entries(capsule) == ()
    _assert_agrees(capsule, _media(capsule))
    _assert_valid_and_listed(capsule)
    _assert_proof_matches_the_disk(capsule)


def test_a_rerun_does_not_list_a_file_no_redaction_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, TEXT_DOC)
    (capsule / "outputs" / "planted.txt").write_text("added by hand\n")

    for _ in range(2):
        done = runner.invoke(app, ["redact", str(capsule)])
        assert done.exit_code == 0, done.output

    assert "outputs/planted.txt" not in listed_digests(capsule)


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("doc", [TEXT_DOC, BINARY_DOC], ids=["rewritten", "dropped"])
def test_the_proof_of_a_capture_matches_the_media_left_on_disk(
    tmp_path: Path, doc: bytes
) -> None:
    capsule = _capture_doc(tmp_path, doc)

    _assert_proof_matches_the_disk(capsule)


def test_a_blob_moved_twice_is_listed_after_two_failed_listings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    second = "xoxb-" + "123456789012-abcdefghijklmnopqrstuvwx"
    doc = TEXT_DOC + f"chat {second}\n".encode()
    capsule = _captured_by_older_rules(tmp_path, monkeypatch, doc)
    names = [{p.name for p in (capsule / "outputs").glob("*.*")}]

    def refuse(*args: object, **kwargs: object) -> None:
        raise RelistError("no space left")

    with monkeypatch.context() as failing:
        failing.setattr("novafabric.cli.redact.relist", refuse)
        with failing.context() as narrower:  # the first run has no rule for the second key
            narrower.setattr(
                "novafabric.capture.secrets._RULES",
                [r for r in secrets._RULES if r["id"] != "slack-token"],
            )
            first = runner.invoke(app, ["redact", str(capsule)])
        names.append({p.name for p in (capsule / "outputs").glob("*.*")})
        then = runner.invoke(app, ["redact", str(capsule)])
        names.append({p.name for p in (capsule / "outputs").glob("*.*")})
    assert first.exit_code == 1, first.output
    assert then.exit_code == 1, then.output
    assert len({frozenset(n) for n in names}) == 3, names  # moved by each of the two runs

    third = runner.invoke(app, ["redact", str(capsule)])

    assert third.exit_code == 0, third.output
    assert second.encode() not in b"".join(p.read_bytes() for p in (capsule / "outputs").iterdir())
    _assert_agrees(capsule, _media(capsule))
    _assert_valid_and_listed(capsule)
    _assert_proof_matches_the_disk(capsule)


@pytest.mark.parametrize("kind", [None, 3, "no-such-kind"])
def test_a_carried_target_takes_no_kind_the_proof_does_not_allow(kind: object) -> None:
    digest = "sha256:" + "a" * 64
    earlier_target: dict[str, Any] = {
        "ref": "outputs/gone.txt",
        "skipped": False,
        "hash_before_redaction": digest,
        "hash_after_redaction": "sha256:" + hashlib.sha256(b"").hexdigest(),
    }
    if kind is not None:
        earlier_target["kind"] = kind

    proof = carried_forward(
        {"targets": []}, {"targets": [earlier_target]}, {"outputs/gone.txt": digest}
    )

    assert [t["kind"] for t in proof["targets"]] == ["capsule-file"]
