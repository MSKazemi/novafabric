"""Signed approvals in an incident handover, unsigned ones named as such, no personal contact details."""

from __future__ import annotations

import base64
import hashlib
import json
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from seal._x509_pki import make_cert
from typer.testing import CliRunner, Result

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.compliance.incident import handover
from novafabric.compliance.incident.models import Incident
from novafabric.evidence.intoto import dsse_sign
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    PROMOTE_CA_BUNDLE_ENV,
    PROMOTE_INSECURE_ENV,
    PROPOSAL_PAYLOAD_TYPE,
    sign_promote_envelope,
)

runner = CliRunner()

#: The approver's name and address: neither may be copied into a handover.
_APPROVER = "Alice Approver"
_EMAIL = "alice.approver@corp.example"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NOVAFABRIC_INCIDENTS_DB_PATH", raising=False)
    monkeypatch.delenv(PROMOTE_CA_BUNDLE_ENV, raising=False)
    monkeypatch.delenv(PROMOTE_INSECURE_ENV, raising=False)
    monkeypatch.chdir(tmp_path)


class _Case:
    """One incident with a bundle, a handover key, and a CA that issues approvers."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "keys").mkdir()
        self.key, self.pub = generate_keypair(root / "keys")
        self.ca = make_cert("promote-root-ca", issuer=None, ca=True)
        self.ca_bundle = root / "promote-ca.pem"
        self.ca_bundle.write_bytes(self.ca.cert_pem)
        run = CaptureOrchestrator(base_dir=root / "runs").run(
            command=[sys.executable, "-c", "pass"]
        )
        self.bundle = root / "evidence.zip"
        exported = runner.invoke(
            app,
            ["export-evidence", str(run.capsule_dir), "--key", str(self.key),
             "--output", str(self.bundle)],
        )  # fmt: skip
        assert exported.exit_code == 0, exported.output
        with zipfile.ZipFile(self.bundle) as zf:
            envelope = json.loads(zf.read("attestations/run.intoto.json"))
        self.run_id = json.loads(base64.b64decode(envelope["payload"]))["predicate"]["run_id"]
        opened = runner.invoke(
            app,
            ["incident", "open", "--title", "t", "--classification", "unauthorized_tool_use",
             "--severity", "high", "--occurred-at", "2026-06-10T08:00:00+00:00",
             "--run-id", self.run_id],
        )  # fmt: skip
        assert opened.exit_code == 0, opened.output
        self.incident = opened.output.split()[2]
        self.out = root / "handover.json"

    def approval(
        self,
        name: str = "approval.json",
        *,
        self_signed: bool = False,
        payload_type: str = APPROVAL_PAYLOAD_TYPE,
        store_file: bool = True,
        first_in_payload: str = "",
        **predicate: Any,
    ) -> Path:
        """What ``nova seal approve`` stores (or the bare envelope), signed by a new key."""
        node = make_cert(_APPROVER, issuer=None if self_signed else self.ca, ca=False)
        key, cert = self.root / f"{name}.key", self.root / f"{name}.crt"
        key.write_bytes(node.key_pem)
        cert.write_bytes(node.cert_pem)
        body = {
            "role": "approver",
            "proposal_digest": {"sha256": "ab" * 32},
            "decision": "approved",
            "approver_subject": _APPROVER,
            "justification": "free text of the approver",
            "timestamp": "2026-06-10T12:00:00+00:00",
            **predicate,
        }
        text = "{" + first_in_payload + json.dumps(body)[1:]
        signed = sign_promote_envelope(text.encode(), payload_type, key, cert)
        path = self.root / name
        if store_file:
            doc = {"envelope": signed.decode(), "approval_uuid": "u-1"}
            path.write_text(json.dumps(doc))
        else:
            path.write_bytes(signed)
        return path

    def hand_over(self, *approvals: Path, links: tuple[str, ...] = ()) -> Result:
        args = ["incident", "handover", self.incident, "--bundle", str(self.bundle),
                "--key", str(self.key), "--output", str(self.out)]  # fmt: skip
        for path in approvals:
            args += ["--approval", str(path)]
        for link in links:
            args += ["--link", link]
        return runner.invoke(app, args)

    def statement(self) -> dict[str, Any]:
        return json.loads(base64.b64decode(json.loads(self.out.read_text())["payload"]))

    def resign(self, statement: dict[str, Any]) -> None:
        self.out.write_text(json.dumps(dsse_sign(statement, LocalSigner(self.key))))

    def check(self, *approvals: Path, report: bool = False) -> Result:
        args = ["verify-envelope", str(self.out), "--key", str(self.pub)]
        for path in approvals:
            args += ["--approval", str(path)]
        if report:
            args += ["--format", "report"]
        return runner.invoke(app, args)


@pytest.fixture
def case(tmp_path: Path) -> _Case:
    return _Case(tmp_path)


def test_a_signed_approval_is_bound_by_digest_and_key_without_the_approvers_name(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PROMOTE_CA_BUNDLE_ENV, str(case.ca_bundle))
    approval = case.approval()

    result = case.hand_over(approval)

    assert result.exit_code == 0, result.output
    statement = case.statement()
    predicate = statement["predicate"]
    [entry] = predicate["approvals"]
    fingerprint = entry.pop("approver_fingerprint")
    assert fingerprint.startswith("sha256:") and len(fingerprint) == 71
    assert entry == {
        "name": "approval.json",
        "sha256": hashlib.sha256(approval.read_bytes()).hexdigest(),
        "decision": "approved",
        "signed_at": "2026-06-10T12:00:00+00:00",
        "proposal_sha256": "ab" * 32,
        "signer_trust": "anchored",
    }
    assert predicate["text_sources"]["approvals.name"] == "operator_asserted"
    assert handover.APPROVALS_DO_NOT_PROVE in predicate["does_not_prove"]
    signed = json.dumps(statement)
    assert _APPROVER not in signed and "free text of the approver" not in signed
    # Only the bundles are the handover's files.
    assert [s["name"] for s in statement["subject"]] == ["evidence.zip"]


def test_one_approval_given_twice_is_named_once(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PROMOTE_CA_BUNDLE_ENV, str(case.ca_bundle))
    approval = case.approval()

    result = case.hand_over(approval, approval)

    assert result.exit_code == 0, result.output
    assert len(case.statement()["predicate"]["approvals"]) == 1
    assert "1 signed approval(s)" in result.output


def test_without_a_trust_root_the_approver_is_reported_as_unanchored(case: _Case) -> None:
    result = case.hand_over(case.approval(self_signed=True, store_file=False))

    assert result.exit_code == 0, result.output
    assert "unanchored" in result.output
    assert case.statement()["predicate"]["approvals"][0]["signer_trust"] == "unanchored"


def test_without_an_approval_the_statement_is_unchanged(case: _Case) -> None:
    assert case.hand_over().exit_code == 0

    predicate = case.statement()["predicate"]
    assert "approvals" not in predicate and "approvals.name" not in predicate["text_sources"]


def _edited(path: Path) -> Path:
    """The signed payload changed, the signature left as it was."""
    doc = json.loads(path.read_text())
    envelope = json.loads(doc["envelope"])
    body = json.loads(base64.b64decode(envelope["payload"]))
    body["decision"] = "rejected"
    envelope["payload"] = base64.b64encode(json.dumps(body).encode()).decode()
    doc["envelope"] = json.dumps(envelope)
    path.write_text(json.dumps(doc))
    return path


def _text(case: _Case, content: str) -> Path:
    path = case.root / "approval.json"
    path.write_text(content)
    return path


def _first(path: Path, member: str) -> Path:
    """The file at *path* with *member* put first in its outer object."""
    path.write_text("{" + member + path.read_text()[1:])
    return path


def _first_in_the_stored_envelope(path: Path, member: str) -> Path:
    doc = json.loads(path.read_text())
    doc["envelope"] = "{" + member + doc["envelope"][1:]
    path.write_text(json.dumps(doc))
    return path


_PAYLOAD_AGAIN = '"payload": "shown instead", '


@pytest.mark.parametrize(
    "make",
    [
        lambda c: _first(c.approval(), '"envelope": "shown instead", '),
        lambda c: _first(c.approval(store_file=False), _PAYLOAD_AGAIN),
        lambda c: _first_in_the_stored_envelope(c.approval(), _PAYLOAD_AGAIN),
        lambda c: c.approval(first_in_payload='"decision": "rejected", '),
    ],
    ids=["store-file", "bare-envelope", "stored-envelope", "signed-text"],
)
def test_an_approval_that_repeats_a_key_is_refused(
    case: _Case, monkeypatch: pytest.MonkeyPatch, make: Any
) -> None:
    monkeypatch.setenv(PROMOTE_CA_BUNDLE_ENV, str(case.ca_bundle))

    result = case.hand_over(make(case))

    assert result.exit_code == 1, result.output
    assert "a key is repeated" in " ".join(result.output.split())
    assert not case.out.exists()


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (lambda c: _edited(c.approval()), "signature verification failed"),
        (lambda c: c.approval(payload_type=PROPOSAL_PAYLOAD_TYPE), "payloadType"),
        (lambda c: c.approval(self_signed=True), "does not chain"),
        (lambda c: c.approval(decision="maybe"), "approved or rejected"),
        (lambda c: c.approval(timestamp="when alice said so"), "time"),
        (lambda c: c.approval(proposal_digest={"sha256": "the cause"}), "proposal"),
        (lambda c: _text(c, "approved by Alice"), "not a signed approval"),
        (lambda c: _text(c, "{}"), "no signatures"),
        (lambda c: _text(c, " " * (1 << 20) + "{}"), "larger than"),
    ],
    ids=[
        "edited", "a-proposal", "outside-the-ca", "no-decision", "no-time", "no-digest",
        "not-json", "unsigned", "too-large",
    ],  # fmt: skip
)
def test_an_approval_that_does_not_verify_is_refused_and_nothing_is_written(
    case: _Case, monkeypatch: pytest.MonkeyPatch, make: Any, reason: str
) -> None:
    monkeypatch.setenv(PROMOTE_CA_BUNDLE_ENV, str(case.ca_bundle))

    result = case.hand_over(make(case))

    assert result.exit_code == 1, result.output
    assert reason in " ".join(result.output.split())
    assert not case.out.exists()


def test_the_output_never_overwrites_an_approval(case: _Case) -> None:
    approval = case.approval()
    case.out = approval
    before = approval.read_bytes()

    assert case.hand_over(approval).exit_code == 1
    assert approval.read_bytes() == before


def test_approval_and_decision_links_are_reported_as_signed_by_no_approver(
    case: _Case,
) -> None:
    result = case.hand_over(links=("approval=CHG-4411", "decision=ADR-12", "retest=r2"))
    assert result.exit_code == 0, result.output

    for report in (False, True):
        output = " ".join(case.check(report=report).output.split())
        assert output.count("no approver signed this link") == 2, output
    assert "approval links are not signatures" in result.output


def test_the_recipient_verifies_the_approval_signature_itself(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(PROMOTE_CA_BUNDLE_ENV, str(case.ca_bundle))
    approval = case.approval()
    assert case.hand_over(approval).exit_code == 0

    unchecked = case.check(report=True)
    assert unchecked.exit_code == 0, unchecked.output
    assert "Approval signatures: NOT CHECKED, no --approval was given" in unchecked.output

    checked = case.check(approval, report=True)
    assert checked.exit_code == 0, checked.output
    assert "Approval file MATCH: approval.json" in checked.output
    assert "chains to your promote trust root" in checked.output
    assert _APPROVER not in checked.output

    monkeypatch.delenv(PROMOTE_CA_BUNDLE_ENV)
    unanchored = case.check(approval)
    assert unanchored.exit_code == 0, unanchored.output
    assert "nothing checked who holds that key" in " ".join(unanchored.output.split())


def test_the_recipient_refuses_another_approval_than_the_one_named(case: _Case) -> None:
    assert case.hand_over(case.approval()).exit_code == 0

    result = case.check(case.approval("later.json", decision="rejected"))

    assert result.exit_code == 1, result.output
    assert "not named" in result.output and "missing" in result.output


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("decision", "rejected"),
        ("approver_fingerprint", "sha256:" + "0" * 64),
        ("signed_at", "2026-01-01T00:00:00+00:00"),
        ("proposal_sha256", "cd" * 32),
    ],
)
def test_the_recipient_refuses_what_the_handover_says_of_an_approval_and_the_file_does_not(
    case: _Case, field: str, value: str
) -> None:
    approval = case.approval()
    assert case.hand_over(approval).exit_code == 0
    statement = case.statement()
    statement["predicate"]["approvals"][0][field] = value
    case.resign(statement)

    result = case.check(approval, report=True)

    assert result.exit_code == 1, result.output
    assert "Approval file CHANGED" in result.output and field in result.output


def test_the_recipient_refuses_a_signer_outside_their_own_trust_root(
    case: _Case, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval = case.approval(self_signed=True)
    assert case.hand_over(approval).exit_code == 0
    monkeypatch.setenv(PROMOTE_CA_BUNDLE_ENV, str(case.ca_bundle))

    result = case.check(approval, report=True)

    assert result.exit_code == 1, result.output
    assert "does not chain" in " ".join(result.output.split())


def test_the_recipient_cannot_check_an_approval_the_handover_does_not_name(case: _Case) -> None:
    assert case.hand_over().exit_code == 0

    result = case.check(case.approval())

    assert result.exit_code == 1, result.output
    assert "not named" in result.output


def _build(tmp_path: Path, note: str, **given: Any) -> dict[str, Any]:
    (tmp_path / "k").mkdir(exist_ok=True)
    key, _ = generate_keypair(tmp_path / "k")
    record = {
        "id": "inc-1", "title": "t", "classification": "unauthorized_tool_use",
        "severity": "high", "run_ids": ["run-a"], "occurred_at": "2026-06-10T08:00:00Z",
        **given.pop("record", {}),
    }  # fmt: skip
    signed = SimpleNamespace(signed_run_ids=["run-a"], signer_fingerprints=[], seal_notes=[note])
    outcome = SimpleNamespace(signatures=signed, members_signed=True, signer_trust="unanchored")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(handover, "_bundle_entry", lambda *_: ("0" * 64, outcome))
        envelope = handover.build_handover(
            Incident.model_validate(record),
            [Path(given.pop("file", "evidence.zip"))],
            LocalSigner(key),
            now=datetime(2026, 6, 11, tzinfo=timezone.utc),
            **given,
        )
    return json.loads(base64.b64decode(envelope["payload"]))


@pytest.mark.parametrize(
    ("given", "field"),
    [
        ({"record": {"classification": f"reported by {_EMAIL}"}}, "the classification"),
        ({"record": {"run_ids": ["run-a", _EMAIL]}}, "run id 2 of the incident"),
        ({"file": f"{_EMAIL}.zip"}, "the file name of bundle 1"),
        ({"note": f"sealed by {_EMAIL}"}, "seal note 1 of bundle 1"),
        ({"cause": handover.StatedCause(f"{_EMAIL} removed the limit")}, "the cause"),
        ({"links": [f"approval={_EMAIL}"]}, "link 1 (approval)"),
        ({"links": [f"decision=mailto:{_EMAIL}"]}, "link 1 (decision)"),
    ],
    ids=["classification", "run-id", "file-name", "seal-note", "cause", "link", "mailto"],
)
def test_an_email_address_is_refused_by_field_and_never_printed(
    tmp_path: Path, given: dict[str, Any], field: str
) -> None:
    with pytest.raises(handover.HandoverError) as refused:
        _build(tmp_path, given.pop("note", ""), **given)

    assert str(refused.value).startswith(field), refused.value
    assert "e-mail address" in str(refused.value)
    assert _EMAIL not in str(refused.value)


def test_a_version_suffix_is_not_an_email_address(tmp_path: Path) -> None:
    statement = _build(tmp_path, "", links=["retest=model@20240620"])

    assert statement["predicate"]["links"][0]["ref"] == "model@20240620"


# Numbers from the ranges kept for fiction, and obvious placeholders.
_PHONES = [
    "+393331234567",
    "+39 333 123 4567",
    "+44 20 7946 0958",
    "+44 (0)20 7946 0958",
    "(+39) 333 1234567",
    "+1 (555) 010-4477",
    "+1.555.010.4477",
    "(555) 010-4477",
    "555-010-4477",
    "555.010.4477",
    "(555) 010 4477",
    "1-555-010-4477",
    "1 555 010 4477",
    "0039 333 123 4567",
    "020 7946 0958",
    "(020) 7946 0958",
    "020 7946 0958 12 times",
    "06 39 98 12 34",
    "0333-1234567",
    "333 1234567",
    "333-1234567",
    "Tel.555-010-4477",
    "Tel.020 7946 0958",
    "555\u2013010\u20134477",  # en dashes, as a word processor writes them
]


@pytest.mark.parametrize("number", _PHONES)
def test_a_telephone_number_in_any_of_its_written_forms_is_refused(
    tmp_path: Path, number: str
) -> None:
    with pytest.raises(handover.HandoverError) as refused:
        _build(tmp_path, "", cause=handover.StatedCause(f"call {number}."))

    assert str(refused.value) == "the cause holds a telephone number; nothing was signed"


# Spaces and dashes that word processors write; a cause refuses such spaces as it is.
@pytest.mark.parametrize(
    "number",
    [
        "+39\u00a0333\u00a01234567",
        "+39\u202f333\u202f123\u202f4567",
        "020\u20097946\u20090958",
        "Marco\u2014333 1234567",
        "Marco\u2013333 1234567",
        "555\u2014010\u20144477",
    ],
)
def test_unicode_spaces_and_dashes_do_not_hide_a_telephone_number(
    tmp_path: Path, number: str
) -> None:
    with pytest.raises(handover.HandoverError) as refused:
        _build(tmp_path, f"call {number}.")

    assert str(refused.value) == "seal note 1 of bundle 1 holds a telephone number; nothing was signed"


@pytest.mark.parametrize("name", ["evidence_01-20261226.zip", "evidence_001-20261226.zip"])
def test_a_file_named_by_index_and_date_is_not_a_telephone_number(
    tmp_path: Path, name: str
) -> None:
    statement = _build(tmp_path, "", file=name)

    assert statement["subject"][0]["name"] == name


def test_a_tab_after_a_telephone_word_is_a_separator_too() -> None:
    # The stated fields are one printable line; other values that are checked need not be.
    assert handover._holds_phone("phone\t5551234567")


# A bare run of digits is a telephone number where the word before it says so.
@pytest.mark.parametrize(
    "value",
    [
        "phone 3331234567",
        "Phone: 5550104477",
        "tel:5550104477",
        "Tel. 02079460958",
        "telephone number 5550104477",
        "mobile no. 07700900123",
        "customer_phone=5550104477",
        "WhatsApp 3331234567",
        "fax #02079460958",
        "phone:  5551234567",
        "phone (5551234567)",
        '"phone": "5551234567"',
        "'mobile': '5551234567'",
        "phone 2026123456",
        '"phone" : "5550104477"',
        '"phone": ["5550104477"]',
        "'mobile' : ['3331234567', '3339876543']",
        '\\"phone\\": \\"5550104477\\"',
        '\\"phone\\" : [\\"5550104477\\"]',
        # Columns aligned with many spaces.
        "phone     5551234567",
        "Phone:     5551234567",
        "mobile      : 5551234567",
        '"phone":        "5551234567"',
        "fax" + " " * 64 + "02079460958",
    ],
)
def test_a_bare_number_after_a_telephone_word_is_refused(tmp_path: Path, value: str) -> None:
    with pytest.raises(handover.HandoverError) as refused:
        _build(tmp_path, "", cause=handover.StatedCause(f"{value}."))

    assert str(refused.value) == "the cause holds a telephone number; nothing was signed"


_PHONE = "+15550104477"


@pytest.mark.parametrize(
    ("given", "field"),
    [
        ({"record": {"classification": f"reported by {_PHONE}"}}, "the classification"),
        ({"record": {"run_ids": ["run-a", _PHONE]}}, "run id 2 of the incident"),
        ({"file": "call_555-010-4477.zip"}, "the file name of bundle 1"),
        ({"note": f"sealed, ring {_PHONE}"}, "seal note 1 of bundle 1"),
        ({"links": [f"approval={_PHONE}"]}, "link 1 (approval)"),
        ({"links": ["decision=tel:555-010-4477"]}, "link 1 (decision)"),
    ],
    ids=["classification", "run-id", "file-name", "seal-note", "link", "tel"],
)
def test_a_telephone_number_is_refused_by_field_and_never_printed(
    tmp_path: Path, given: dict[str, Any], field: str
) -> None:
    with pytest.raises(handover.HandoverError) as refused:
        _build(tmp_path, given.pop("note", ""), **given)

    assert str(refused.value).startswith(field), refused.value
    assert "telephone number" in str(refused.value)
    assert "4477" not in str(refused.value)


@pytest.mark.parametrize(
    "value",
    [
        "01JG2M4N8P9QRSTVWXYZ012345",
        "123e4567-e89b-12d3-a456-426614174000",
        "01234567-0123-4567-8901-234567890123",
        "run-20261226-120000-1234567",
        "20261226T120000Z",
        "2026-12-26T10:00:00.123456+05:30",
        "2026-12-26 10:00:00 +0000",
        "05-06-2026 12:00",
        "05.06.2026 12:00",
        "05 06 2026 10 retries",
        "09:00 2026-12-26",
        "1766750000",
        "1766750000123",
        "0.124.0",
        "1.2.3+20261226120000",
        "120.0.6099.109",
        "10.0.19045.3803",
        "sha256:" + "3f" * 32,
        "sha256:" + "0123456789" * 6 + "0123",
        "commit 0123456789",
        "192.168.100.200",
        "10.100.200.254:8080",
        "2001:db8::0123:4567",
        "CHG-4411",
        "INC-2026-000123456",
        "exit codes 0 100 200",
        "HTTP 200 404 5000",
        "ports 443 808 8080",
        "shape 224 224 3000",
        "free dropped 512 256 1024",
        "nodes 001 002 003",
        "555 010 4477",
        "HTTP 302 1234567 times",
        "0.333 1234567",
        "run 01 2026-12-26",
        "run 01 26-12-2026",
        "run 001 2026-12-26",
        "evidence_01-20261226.zip",
        "evidence_001-20261226.zip",
        "evidence_01-20261226-101500.zip",
        "headphone 1234567",
        "hotel 5550104477",
        "smartphone: 1766750000",
        "phone 123456",
        "mobile build 1766750000",
        "mobile 20261230",
        "tel: 20260101.",
        "phone " + " " * 64 + "5551234567",
    ],
)
def test_ids_times_versions_digests_and_addresses_are_not_telephone_numbers(
    tmp_path: Path, value: str
) -> None:
    statement = _build(
        tmp_path,
        f"run run-a: carried {value}",
        record={"classification": f"seen {value}", "run_ids": ["run-a", value]},
        cause=handover.StatedCause(f"seen {value}."),
    )

    assert statement["predicate"]["stated_cause"]["text"] == f"seen {value}."


@pytest.mark.parametrize(
    "ref",
    [
        "https://tracker.example/INC-7#note-1766750000",
        "https://git.example/org/repo/pull/9",
        "http://192.168.100.200:8080/runs/01JG2M4N8P9QRSTVWXYZ012345",
        "model-2026-12-26",
    ],
)
def test_a_reference_with_numbers_is_not_a_telephone_number(tmp_path: Path, ref: str) -> None:
    statement = _build(tmp_path, "", links=[f"retest={ref}"])

    assert statement["predicate"]["links"][0]["ref"] == ref
