"""``nova incident handover`` — a signed link between an incident and its evidence."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.compliance.incident import handover
from novafabric.compliance.incident.handover import CauseBasis, StatedCause
from novafabric.compliance.incident.models import Incident, IncidentStatus
from novafabric.compliance.incident.store import IncidentStore
from novafabric.evidence.signing import LocalSigner, generate_keypair

runner = CliRunner()

_TITLE = "free text an operator typed"


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_INCIDENTS_DB_PATH", raising=False)
    monkeypatch.chdir(tmp_path)


def _key(tmp_path: Path) -> tuple[Path, Path]:
    (tmp_path / "keys").mkdir()
    return generate_keypair(tmp_path / "keys")


def _bundle(tmp_path: Path, key: Path, name: str = "evidence.zip") -> tuple[Path, str]:
    """A signed Evidence Bundle of one captured run, and that run's id."""
    run = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    )
    out = tmp_path / name
    result = runner.invoke(
        app, ["export-evidence", str(run.capsule_dir), "--key", str(key), "--output", str(out)]
    )
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(out) as zf:
        envelope = json.loads(zf.read("attestations/run.intoto.json"))
    statement = json.loads(base64.b64decode(envelope["payload"]))
    return out, statement["predicate"]["run_id"]


def _open_incident(*run_ids: str) -> str:
    args = [
        "incident", "open", "--title", _TITLE, "--classification", "unauthorized_tool_use",
        "--severity", "high", "--occurred-at", "2026-06-10T08:00:00+00:00",
    ]  # fmt: skip
    for run_id in run_ids:
        args += ["--run-id", run_id]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    return result.output.split()[2]


def _handover(incident_id: str, key: Path, out: Path, *bundles: Path) -> Result:
    args = ["incident", "handover", incident_id, "--key", str(key), "--output", str(out)]
    for bundle in bundles:
        args += ["--bundle", str(bundle)]
    return runner.invoke(app, args)


def _statement(path: Path) -> dict[str, Any]:
    return json.loads(base64.b64decode(json.loads(path.read_text())["payload"]))


def test_handover_binds_the_incident_to_its_bundle_and_verifies(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id, "run-nobody-exported")
    out = tmp_path / "handover.json"

    result = _handover(incident_id, key, out, bundle)

    assert result.exit_code == 0, result.output
    assert "run-nobody-exported" in result.output
    statement = _statement(out)
    assert statement["subject"] == [
        {"name": bundle.name, "digest": {"sha256": hashlib.sha256(bundle.read_bytes()).hexdigest()}}
    ]
    predicate = statement["predicate"]
    assert predicate["incident"]["id"] == incident_id
    assert predicate["incident"]["source"] == "operator_asserted"
    assert predicate["bundles"][0]["run_ids"] == [run_id]
    assert predicate["runs_without_evidence"] == ["run-nobody-exported"]
    assert predicate["cause"] == "not_stated"
    assert predicate["does_not_prove"]
    assert _TITLE not in json.dumps(statement)

    verify = ["verify-envelope", str(out), "--key", str(pub)]
    verified = runner.invoke(app, verify)
    assert verified.exit_code == 0, verified.output

    # The recipient's step, on the real bundle: this file and no other.
    checked = runner.invoke(app, [*verify, "--bundle", str(bundle), "--format", "report"])
    assert checked.exit_code == 0, checked.output
    assert "Bundle file MATCH: evidence.zip" in checked.output
    # One key signed both, and its id is written in two forms.
    assert "(the key that signed this handover)" in checked.output
    assert "not know" not in checked.output  # the report shows every field that is written


def test_an_edited_handover_fails_verification(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    out = tmp_path / "handover.json"
    assert _handover(_open_incident(run_id), key, out, bundle).exit_code == 0

    envelope = json.loads(out.read_text())
    statement = _statement(out)
    statement["predicate"]["incident"]["severity"] = "low"
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()
    out.write_text(json.dumps(envelope))

    assert runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)]).exit_code == 1


def test_a_modified_bundle_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    with zipfile.ZipFile(bundle, "a") as zf:
        zf.writestr("run-capsule/added-later.txt", "x")
    out = tmp_path / "handover.json"

    result = _handover(_open_incident(run_id), key, out, bundle)

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_a_file_that_is_not_a_bundle_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    not_zip = tmp_path / "notes.zip"
    not_zip.write_text("not a zip")
    out = tmp_path / "handover.json"

    result = _handover(_open_incident("run-a"), key, out, not_zip)

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_a_bundle_of_an_unlinked_run_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, _run_id = _bundle(tmp_path, key)
    out = tmp_path / "handover.json"

    result = _handover(_open_incident("some-other-run"), key, out, bundle)

    assert result.exit_code == 1, result.output
    assert not out.exists()


def test_the_output_never_overwrites_a_bundle(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    before = bundle.read_bytes()

    result = _handover(_open_incident(run_id), key, bundle, bundle)

    assert result.exit_code == 1, result.output
    assert bundle.read_bytes() == before


def test_an_unknown_incident_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, _run_id = _bundle(tmp_path, key)

    result = _handover("inc-missing", key, tmp_path / "handover.json", bundle)

    assert result.exit_code == 1
    assert "not found" in result.output


def test_the_handover_says_who_signed_each_bundle_and_applies_the_trust_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id)
    out = tmp_path / "handover.json"
    trust = tmp_path / "trusted.pem"
    monkeypatch.delenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", raising=False)

    # No trust list: still written, and it says the signer was not checked.
    result = _handover(incident_id, key, out, bundle)
    assert result.exit_code == 0, result.output
    predicate = _statement(out)["predicate"]
    (entry,) = predicate["bundles"]
    assert entry["signer_trust"] == "unanchored"
    assert entry["signer_fingerprints"][0].startswith("sha256:")
    assert entry["seal_notes"] == []
    assert predicate["runs_with_unanchored_evidence"] == [run_id]
    assert any("unanchored" in line for line in predicate["does_not_prove"])
    assert "Warning" in result.output and run_id in result.output

    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_TRUSTED_KEYS", str(trust))
    trust.write_bytes(pub.read_bytes())
    result = _handover(incident_id, key, out, bundle)
    assert result.exit_code == 0, result.output
    predicate = _statement(out)["predicate"]
    assert predicate["bundles"][0]["signer_trust"] == "anchored"
    assert predicate["runs_with_unanchored_evidence"] == []
    assert "Warning" not in result.output

    # A trust list that does not hold the signer, or cannot be used, refuses.
    other = generate_keypair(tmp_path / "other")[1].read_bytes()
    for content in (other, b"not a key"):
        trust.write_bytes(content)
        refused = tmp_path / "refused.json"
        result = _handover(incident_id, key, refused, bundle)
        assert result.exit_code == 1, result.output
        assert not refused.exists()


def _handover_with(incident_id: str, key: Path, out: Path, *extra: str) -> Result:
    args = ["incident", "handover", incident_id, "--key", str(key), "--output", str(out)]
    return runner.invoke(app, [*args, *extra])


def _linked_handover(incident_id: str, key: Path, out: Path, bundle: Path, *links: str) -> Result:
    args = ["incident", "handover", incident_id, "--key", str(key), "--output", str(out)]
    args += ["--bundle", str(bundle)]
    for link in links:
        args += ["--link", link]
    return runner.invoke(app, args)


def test_links_are_signed_as_claims_and_verification_says_so(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id)
    out = tmp_path / "handover.json"
    refs = {
        "decision": "ADR-12",
        "approval": "CHG-4411",
        "investigation": "https://tracker.example/INC-7#note-2",
        "pull_request": "https://git.example/org/repo/pull/9",
        "retest": "run-after-fix",
    }

    # Without --link the statement is what it was before the field existed.
    assert _handover(incident_id, key, out, bundle).exit_code == 0
    assert "links" not in _statement(out)["predicate"]

    result = _linked_handover(
        incident_id, key, out, bundle, *(f"{kind}={ref}" for kind, ref in refs.items())
    )

    assert result.exit_code == 0, result.output
    assert _statement(out)["predicate"]["links"] == [
        {"kind": kind, "ref": ref, "source": "operator_asserted"} for kind, ref in refs.items()
    ]
    verified = runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)])
    assert verified.exit_code == 0, verified.output
    for ref in refs.values():
        assert ref in verified.output
    assert "claims" in verified.output and "not checked" in verified.output

    envelope = json.loads(out.read_text())
    statement = _statement(out)
    statement["predicate"]["links"][1]["ref"] = "CHG-0000"
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()
    out.write_text(json.dumps(envelope))
    assert runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)]).exit_code == 1


def test_a_link_that_is_malformed_or_holds_a_secret_is_refused(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id)
    out = tmp_path / "handover.json"
    secret = "AKIA" + "Q7ZLM2XW3RTB4KDN"
    for link in (
        "ADR-12",  # no kind
        "cause=ADR-12",  # unknown kind
        "decision=",
        "decision=two words",
        "decision=" + "x" * 2049,
        "pull_request=https://user:pw@git.example/pull/9",
        "pull_request=https://git.example/pull/9?t=abc",
        f"approval={secret}",
    ):
        result = _linked_handover(incident_id, key, out, bundle, link)

        assert result.exit_code == 1, (link[:40], result.output)
        assert not out.exists(), link[:40]
        assert secret not in result.output and "user:pw" not in result.output


#: False, and written by everybody who can put words in a handover.
_CAUSE = "the-vendor-update-caused-it"


def _texts(value: Any, path: str = "") -> list[tuple[str, str]]:
    """``(field path, text)`` of every string, list positions left out."""
    if isinstance(value, dict):
        return [t for k, v in value.items() for t in _texts(v, f"{path}.{k}".lstrip("."))]
    if isinstance(value, list):
        return [t for item in value for t in _texts(item, path)]
    return [(path, value)] if isinstance(value, str) else []


def test_a_false_cause_is_always_marked_as_the_words_of_whoever_wrote_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key, f"{_CAUSE}.zip")
    real = handover.verify_bundle_archive

    def signed_by_somebody_who_names_a_cause(*args: Any, **kwargs: Any) -> Any:
        outcome = real(*args, **kwargs)
        outcome.signatures.signed_run_ids.append(f"bundled-{_CAUSE}")
        outcome.signatures.seal_notes.append(f"run {run_id}: root cause: {_CAUSE}")
        return outcome

    monkeypatch.setattr(handover, "verify_bundle_archive", signed_by_somebody_who_names_a_cause)
    args = [
        "incident", "open", "--title", f"title {_CAUSE}", "--classification", f"root cause: {_CAUSE}",
        "--severity", "high", "--occurred-at", "2026-06-10T08:00:00+00:00",
        "--run-id", run_id, "--run-id", f"bundled-{_CAUSE}",
        "--run-id", f"x\nThe cause is known: {_CAUSE}",
    ]  # fmt: skip
    incident_id = runner.invoke(app, args).output.split()[2]
    with IncidentStore() as store:
        store.attach_attestation(incident_id, f"attestation {_CAUSE}")
        store.transition(incident_id, IncidentStatus.REPORTED, actor=f"actor {_CAUSE}")
        store.save(
            store.get(incident_id).model_copy(update={"extensions": {"cause": f"model: {_CAUSE}"}})
        )
    out = tmp_path / "handover.json"

    links = [f"{kind}={_CAUSE}" for kind in handover.LINK_KINDS]
    result = _linked_handover(incident_id, key, out, bundle, *links)

    assert result.exit_code == 0, result.output
    statement = _statement(out)
    predicate = statement["predicate"]
    assert predicate["cause"] == "not_stated"
    sources = predicate["text_sources"]
    planted = {
        path.removeprefix("predicate.") for path, text in _texts(statement) if _CAUSE in text
    }
    # In every field that can hold it, so a field that stops being planted fails here.
    assert planted == {
        "subject.name",
        "incident.classification",
        "incident.run_ids",
        "bundles.name",
        "bundles.run_ids",
        "bundles.seal_notes",
        "runs_without_evidence",
        "runs_with_unanchored_evidence",
        "links.ref",
    }
    for path in planted:
        named = path if path in sources else path.split(".")[0]
        assert sources[named] in ("operator_asserted", "bundle_signer_asserted"), path
    assert sources["bundles.seal_notes"] == sources["bundles.run_ids"] == "bundle_signer_asserted"
    # Who that signer is stands beside its words.
    assert predicate["bundles"][0]["signer_fingerprints"]
    assert "text_sources" in predicate["does_not_prove"][0]
    # Free text of the record is left out, not marked.
    for left_out in ("title ", "attestation ", "actor ", "model: "):
        assert left_out + _CAUSE not in json.dumps(statement)

    # Neither command lets a run id pass for a line of its own.
    verified = runner.invoke(app, ["verify-envelope", str(out), "--key", str(pub)])
    assert verified.exit_code == 0, verified.output
    assert "states no cause" in verified.output and "was not checked" in verified.output
    for output in (result.output, verified.output):
        assert not re.search(r"^The cause is known", output, re.MULTILINE), output


def test_every_text_of_a_handover_is_fixed_computed_or_has_a_source(tmp_path: Path) -> None:
    """A new field with somebody's words must be added to ``TEXT_SOURCES``."""
    key, _ = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    out = tmp_path / "handover.json"
    incident_id = _open_incident(run_id, "run-nobody-exported")
    args = ["--bundle", str(bundle), "--link", "retest=r2", "--cause", "c", "--cause-evidence"]
    result = _handover_with(incident_id, key, out, *args, f"run={run_id}")
    assert result.exit_code == 0, result.output

    statement = _statement(out)
    sources = statement["predicate"]["text_sources"]
    ours = {
        "_type", "predicateType", "subject.digest.sha256", "created_at", "cause",
        "does_not_prove", "bundles.signer_trust", "bundles.signer_fingerprints",
    }  # fmt: skip
    for path, text in _texts(statement):
        name = path.removeprefix("predicate.")
        if name in ours or name.startswith("text_sources."):
            continue
        assert name in sources or name.split(".")[0] in sources, (name, text)


def test_a_stated_cause_is_signed_as_a_claim_with_its_basis(tmp_path: Path) -> None:
    key, pub = _key(tmp_path)
    bundle, run_id = _bundle(tmp_path, key)
    incident_id = _open_incident(run_id, "run-nobody-exported")
    out = tmp_path / "handover.json"
    text = "the retry limit was removed"
    given = ["--bundle", str(bundle), "--link", "retest=r2", "--cause", text]
    verify = ["verify-envelope", str(out), "--key", str(pub)]

    result = _handover_with(incident_id, key, out, *given)
    assert result.exit_code == 0, result.output
    predicate = _statement(out)["predicate"]
    assert predicate["cause"] == predicate["text_sources"]["stated_cause"] == "operator_asserted"
    assert predicate["stated_cause"] == {
        "text": text, "basis": "hypothesis", "evidence": [], "source": "operator_asserted",
    }  # fmt: skip
    verified = runner.invoke(app, verify)
    assert verified.exit_code == 0, verified.output
    assert f"basis hypothesis, not checked: {text}" in verified.output

    refs = [f"bundle={bundle.name}", f"run={run_id}", "link=r2"]
    cited = [arg for ref in refs for arg in ("--cause-evidence", ref)]
    result = _handover_with(
        incident_id, key, out, *given, "--cause-basis", "supported", *cited
    )
    assert result.exit_code == 0, result.output
    assert "nothing tested it" in result.output
    predicate = _statement(out)["predicate"]
    assert predicate["stated_cause"]["basis"] == "supported"
    assert [f"{e['kind']}={e['ref']}" for e in predicate["stated_cause"]["evidence"]] == refs
    assert predicate["does_not_prove"][0] == handover.CAUSE_DOES_NOT_PROVE
    for extra in ([], ["--format", "report"]):
        verified = runner.invoke(app, [*verify, *extra])
        assert verified.exit_code == 0, verified.output
        assert f"basis supported, not checked: {text}" in verified.output
        assert "states no cause" not in verified.output
        assert "called supported" not in verified.output  # nothing is missing
        assert "not know" not in verified.output


_SECRET = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


class _Builder:
    """``build_handover`` over one bundle that is taken as verified; ``opened`` counts it."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.key, _ = _key(tmp_path)
        self.opened = 0
        self.held, self.note = "run-a", "run run-a: carried, not covered by the seal"
        monkeypatch.setattr(handover, "_bundle_entry", self._verified)

    def _verified(self, _path: Path, _anchors: Any) -> tuple[str, Any]:
        self.opened += 1
        signed = SimpleNamespace(
            signed_run_ids=[self.held], signer_fingerprints=[], seal_notes=[self.note]
        )
        return "0" * 64, SimpleNamespace(
            signatures=signed, members_signed=True, signer_trust="unanchored"
        )

    def build(
        self, *, file: str = "evidence.zip", cause: StatedCause | None = None, **record: Any
    ) -> dict[str, Any]:
        fields = {
            "id": "inc-1", "title": "t", "classification": "unauthorized_tool_use",
            "severity": "high", "run_ids": ["run-a", "run-z", "sha256:" + "3f" * 32],
            "occurred_at": "2026-06-10T08:00:00Z", **record,
        }  # fmt: skip
        envelope = handover.build_handover(
            Incident.model_validate(fields), [Path(file)], LocalSigner(self.key),
            now=datetime(2026, 6, 11, tzinfo=timezone.utc), links=["retest=r2"], cause=cause,
        )  # fmt: skip
        return json.loads(base64.b64decode(envelope["payload"]))["predicate"]


def test_without_a_cause_the_statement_has_no_trace_of_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    predicate = _Builder(tmp_path, monkeypatch).build()

    assert predicate["cause"] == "not_stated" and "stated_cause" not in predicate
    assert predicate["text_sources"] == {**handover.TEXT_SOURCES, "links": "operator_asserted"}
    assert predicate["does_not_prove"] == [*handover.DOES_NOT_PROVE, handover.LINKS_DO_NOT_PROVE]


@pytest.mark.parametrize(
    ("cause", "reason"),
    [
        (StatedCause("c", CauseBasis.SUPPORTED), "must name evidence"),
        (StatedCause("c", CauseBasis.SUPPORTED, ["bundle=other.zip"]), "evidence 1 (bundle)"),
        (StatedCause("c", CauseBasis.SUPPORTED, ["run=run-elsewhere"]), "evidence 1 (run)"),
        # Named by the handover, as a run without evidence.
        (StatedCause("c", CauseBasis.SUPPORTED, ["run=run-z"]), "evidence 1 (run)"),
        (StatedCause("c", CauseBasis.SUPPORTED, ["run=run-a", f"link={_SECRET}"]), "evidence 2"),
        (StatedCause("c", CauseBasis.SUPPORTED, ["run-a"]), "is not KIND=REF"),
        (StatedCause("c", CauseBasis.SUPPORTED, ["trace=run-a"]), "is not KIND=REF"),
        (StatedCause("c", evidence=["run=run-elsewhere"]), "evidence 1 (run)"),
        (StatedCause("c", evidence=["run=run-a"] * 101), "at most 100"),
        (StatedCause(" "), "one printable line"),
        (StatedCause("a\nb"), "one printable line"),
        (StatedCause("x" * 1001), "one printable line"),
        (StatedCause(f"the key {_SECRET} leaked"), "the cause looks like it holds a secret"),
    ],
)
def test_a_cause_without_its_evidence_or_its_form_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cause: StatedCause, reason: str
) -> None:
    builder = _Builder(tmp_path, monkeypatch)

    with pytest.raises(handover.HandoverError) as refused:
        builder.build(cause=cause)

    assert reason in str(refused.value)
    assert _SECRET not in str(refused.value)


@pytest.mark.parametrize("option", ["--cause-basis=supported", "--cause-evidence=run=run-a"])
def test_the_cause_options_need_a_cause(tmp_path: Path, option: str) -> None:
    key, _ = _key(tmp_path)
    out = tmp_path / "handover.json"

    result = _handover_with(_open_incident("run-a"), key, out, "--bundle", str(key), option)

    assert result.exit_code == 1, result.output
    assert "need --cause" in result.output
    assert not out.exists()


@pytest.mark.parametrize(
    ("record", "field"),
    [
        ({"id": _SECRET}, "the incident id"),
        ({"classification": f"leaked {_SECRET}"}, "the classification"),
        ({"run_ids": ["run-a", _SECRET]}, "run id 2 of the incident"),
        ({"file": f"{_SECRET}.zip"}, "the file name of bundle 1"),
    ],
)
def test_a_secret_the_operator_typed_is_refused_by_field_before_a_file_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record: dict[str, Any], field: str
) -> None:
    builder = _Builder(tmp_path, monkeypatch)

    with pytest.raises(handover.HandoverError) as refused:
        builder.build(**record)

    assert str(refused.value).startswith(f"{field} looks like it holds a secret")
    assert _SECRET not in str(refused.value)
    assert builder.opened == 0


@pytest.mark.parametrize(
    ("held", "note", "field"),
    [
        (_SECRET, "", "run id 1 in bundle 1"),
        ("run-a", f"run run-a: notes-{_SECRET}.txt", "seal note 1 of bundle 1"),
    ],
)
def test_a_secret_a_bundle_carries_is_refused_by_field(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str, note: str, field: str
) -> None:
    builder = _Builder(tmp_path, monkeypatch)
    builder.held, builder.note = held, note

    with pytest.raises(handover.HandoverError) as refused:
        builder.build()

    assert str(refused.value).startswith(f"{field} looks like it holds a secret")
    assert _SECRET not in str(refused.value)


def test_the_command_writes_nothing_and_prints_no_secret(tmp_path: Path) -> None:
    key, _ = _key(tmp_path)
    out = tmp_path / "handover.json"

    # The key file stands in for a bundle: the refusal comes before it is read.
    result = _handover(_open_incident("run-a", _SECRET), key, out, key)

    assert result.exit_code == 1, result.output
    assert "run id 2 of the incident looks like it holds a secret" in result.output
    assert _SECRET not in result.output and not out.exists()
