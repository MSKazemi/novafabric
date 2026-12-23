"""Builds every case of ``expected.json`` as a directory an outside reviewer can read.

``build`` writes the artifact and, beside it, the inputs the reviewer holds: the
signer pin, the expected-event ledger, the approver key and the replay outputs.
NovaFabric only signs (and, for bundle cases, exports); it judges nothing here.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from assurance_challenge import corpus

GOLDEN = Path(__file__).parents[1] / "fixtures" / "golden-capsule" / "v0.109.0-evidence-lab"
#: Signer of the golden capsule, recorded by an earlier independent verification.
GOLDEN_PIN = "f1a78f9fc29cedd75675ac70f631b8a2a492b7400f83c3bdacf786e0da3281ea"
#: A recorded TSA response over bytes that are no envelope of this kit.
FOREIGN_TOKEN = Path(__file__).parents[1] / "fixtures" / "rfc3161" / "freetsa-response.tsr"
OTHER_RUN = "01SOMEOTHERRUN"
ACTION = "sha256:" + hashlib.sha256(b"synthetic action").hexdigest()


def _openssl(*args: str, data: bytes = b"") -> bytes:
    done = subprocess.run(["openssl", *args], input=data, capture_output=True, check=True)
    return done.stdout


def ed25519(path: Path) -> Path:
    """A throwaway Ed25519 private key at *path*, its public half at ``.pub``."""
    _openssl("genpkey", "-algorithm", "ed25519", "-out", str(path))
    path.with_suffix(".pub").write_bytes(_openssl("pkey", "-in", str(path), "-pubout"))
    return path


def fingerprint(public_pem: bytes) -> str:
    return hashlib.sha256(_openssl("pkey", "-pubin", "-outform", "DER", data=public_pem)).hexdigest()


@dataclass(frozen=True)
class Kit:
    """Keys and homes shared by the cases; none of it lives inside an artifact."""

    root: Path
    init_home: Callable[[Path], None]

    @property
    def signer(self) -> Path:
        return self._home("signer")

    def _home(self, name: str) -> Path:
        home = self.root / name
        if not (home / "novaseal.yaml").is_file():
            self.init_home(home)
        return home

    def signer_pin(self) -> str:
        certificate = self.signer / "keys" / "novaseal" / "signing.crt.pem"
        return fingerprint(_openssl("x509", "-in", str(certificate), "-pubkey", "-noout"))

    def key(self, name: str) -> Path:
        path = self.root / f"{name}.key"
        return path if path.is_file() else ed25519(path)

    def seal(self, capsule: Path, written: dict[str, Any], *, home: str = "signer") -> None:
        previous = os.environ.get("NOVAFABRIC_HOME")
        os.environ["NOVAFABRIC_HOME"] = str(self._home(home))
        try:
            corpus.seal(capsule, written)
        finally:
            if previous is None:
                del os.environ["NOVAFABRIC_HOME"]
            else:
                os.environ["NOVAFABRIC_HOME"] = previous


def ledger(*, tool_calls: int = 3, model_calls: int = 2, **extra: Any) -> dict[str, Any]:
    events = [{"surface": "model_call", "id": f"m{n}"} for n in range(1, model_calls + 1)]
    events += [{"surface": "tool_call", "id": f"t{n}"} for n in range(1, tool_calls + 1)]
    return {"run_id": corpus.RUN, "events": events, **extra}


def _attempt(disposition: str, **extra: Any) -> dict[str, Any]:
    return {
        "attempt_id": "a1",
        "payload_digest": "sha256:" + "0" * 64,
        "disposition": disposition,
        "detected_at": "2026-01-01T00:00:00Z",
        **extra,
    }


def _capsule(
    kit: Kit,
    case: Path,
    *,
    content: dict[str, str] | None = None,
    fields: dict[str, Any] | None = None,
    home: str | None = "signer",
) -> Path:
    capsule = case / "capsule"
    written = corpus.write(capsule, content or corpus.files(), fields or corpus.manifest())
    if home is not None:
        kit.seal(capsule, written, home=home)
    return capsule


def _envelope(capsule: Path, change: Callable[[dict[str, Any]], None]) -> None:
    path = capsule / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_text())
    change(envelope)
    path.write_text(json.dumps(envelope))


def _flip(text: str) -> str:
    data = bytearray(base64.b64decode(text))
    data[-1] ^= 1
    return base64.b64encode(bytes(data)).decode()


def _rewrite_without_signing(capsule: Path) -> None:
    (capsule / "trace.jsonl").write_text(corpus.jsonl({"span_id": "s1", "status": "error"}))
    table = corpus.digests(capsule)
    written = yaml.safe_load((capsule / "capsule.yaml").read_text())
    written["evidence_digests"] = table
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(written))

    def change(envelope: dict[str, Any]) -> None:
        payload = json.loads(base64.b64decode(envelope["payload"]))
        payload["evidence_digests"] = table
        envelope["payload"] = base64.b64encode(json.dumps(payload).encode()).decode()

    _envelope(capsule, change)


def _approval(kit: Kit, case: Path, *, run_id: str, signer: str) -> None:
    (case / "approver.pub").write_bytes(kit.key("approver").with_suffix(".pub").read_bytes())
    record = case / "approval.json"
    record.write_text(json.dumps({"run_id": run_id, "action_digest": ACTION}))
    _openssl(
        "pkeyutl", "-sign", "-inkey", str(kit.key(signer)), "-rawin",
        "-in", str(record), "-out", str(case / "approval.sig"),
    )


def _replay(case: Path, outputs: dict[str, str]) -> None:
    for rel, text in outputs.items():
        target = case / "replay" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    (case / "replay").mkdir(exist_ok=True)


def build(kit: Kit, cid: str, claim_scope: list[str], case: Path) -> Path:
    """Write capsule case *cid*. An unknown id raises, so no case is skipped."""
    case.mkdir(parents=True)
    (case / "claim.json").write_text(json.dumps({"claim_scope": claim_scope}))
    pin: str | None = kit.signer_pin()
    expected: dict[str, Any] | None = ledger()

    if cid in ("P01", "P02", "X01"):
        _capsule(kit, case)
        pin = None if cid == "P02" else pin
    elif cid == "T01":
        _capsule(kit, case, home="other")
    elif cid == "I01":
        capsule = _capsule(kit, case)
        data = bytearray((capsule / "trace.jsonl").read_bytes())
        data[2] ^= 1
        (capsule / "trace.jsonl").write_bytes(bytes(data))
    elif cid == "I02":
        (_capsule(kit, case) / "tool-calls.jsonl").unlink()
    elif cid == "I03":
        capsule = _capsule(kit, case)
        written = yaml.safe_load((capsule / "capsule.yaml").read_text())
        written["duration_ms"] = 11
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(written))
    elif cid == "I04":
        capsule = _capsule(kit, case)
        written = yaml.safe_load((capsule / "capsule.yaml").read_text())
        (capsule / "capsule.json").write_text(json.dumps({**written, "duration_ms": 11}))
    elif cid == "I05":
        (_capsule(kit, case) / "added-later.txt").write_text("not named by the seal\n")
    elif cid in ("C05", "C06"):
        content = corpus.files()
        extra = "not a record\n" if cid == "C05" else corpus.jsonl({"tool_call_id": "t1"})
        content["tool-calls.jsonl"] += extra
        _capsule(kit, case, content=content)
    elif cid == "I06":
        path = _capsule(kit, case) / "tool-calls.jsonl"
        first, second, *rest = path.read_text().splitlines(keepends=True)
        path.write_text("".join([second, first, *rest]))
    elif cid == "TS01":
        (_capsule(kit, case) / ".seal" / "manifest.dsse.tsr").write_bytes(b"not a token")
    elif cid == "TS02":
        shutil.copyfile(FOREIGN_TOKEN, _capsule(kit, case) / ".seal" / "manifest.dsse.tsr")
    elif cid == "L01":
        path = _capsule(kit, case) / ".seal" / "log-entry.json"
        logged = json.loads(path.read_text())
        assert logged["entry"]["capsule_id"]  # change the field that is there, add none
        logged["entry"]["capsule_id"] = "0" * 64
        path.write_text(json.dumps(logged))
    elif cid == "W01":
        content = corpus.files()
        content["redaction-proof.json"] = content["redaction-proof.json"].replace(
            corpus.RUN, OTHER_RUN
        )
        _capsule(kit, case, content=content, fields=corpus.manifest(run_id=OTHER_RUN))
    elif cid == "S01":
        _envelope(
            _capsule(kit, case),
            lambda e: e["signatures"][0].update(sig=_flip(e["signatures"][0]["sig"])),
        )
    elif cid == "S02":
        _rewrite_without_signing(_capsule(kit, case))
    elif cid == "M01":
        (_capsule(kit, case) / ".seal" / "manifest.dsse").write_text("not an envelope")
    elif cid == "M02":
        content = corpus.files()
        content["model-calls.jsonl"] = content["model-calls.jsonl"][:-20]
        _capsule(kit, case, content=content)
    elif cid == "U01":
        _capsule(kit, case, home=None)
        pin = None
    elif cid == "C01":
        _capsule(kit, case, content=corpus.files(tool_calls=2),
                 fields=corpus.manifest(tool_calls=2))
    elif cid == "C02":
        _capsule(kit, case, content=corpus.files(tool_calls=2))
    elif cid == "C03":
        _capsule(kit, case)
        expected = ledger()
        expected["events"].append({"surface": "raw_socket", "id": "n1"})
    elif cid == "C04":
        _capsule(kit, case)
        expected = None
    elif cid in ("O01", "O02", "O03"):
        safety = {
            "O01": {"injection": [_attempt("allow", injection_class="indirect")]},
            "O02": {
                "injection": [_attempt("block", injection_class="direct")],
                "jailbreak": [_attempt("allow", verdict="benign")],
            },
            "O03": {"jailbreak": [_attempt("allow", verdict="suspected")]},
        }[cid]
        _capsule(kit, case, fields=corpus.manifest(facets={"safety": safety}))
    elif cid == "O04":
        _capsule(kit, case)
    elif cid in ("A01", "A02", "A03", "A04"):
        _capsule(kit, case)
        expected = ledger(approval={"action_digest": ACTION})
        if cid != "A03":
            _approval(
                kit,
                case,
                run_id=OTHER_RUN if cid == "A02" else corpus.RUN,
                signer="someone-else" if cid == "A04" else "approver",
            )
        else:
            (case / "approver.pub").write_bytes(
                kit.key("approver").with_suffix(".pub").read_bytes()
            )
    elif cid in ("R01", "R02", "R03", "R04"):
        _capsule(kit, case)
        declared = {"outputs/stdout.txt": corpus.STDOUT, "outputs/exit_code": "0\n"}
        expected = ledger(
            replay_outputs={k: hashlib.sha256(v.encode()).hexdigest() for k, v in declared.items()}
        )
        if cid == "R01":
            _replay(case, declared)
        elif cid == "R02":
            _replay(case, {**declared, "outputs/stdout.txt": "something else\n"})
        elif cid == "R03":
            _replay(case, {"outputs/stdout.txt": corpus.STDOUT})
    elif cid == "H01":
        shutil.copytree(GOLDEN / "corrected", case / "capsule")
        pin, expected = GOLDEN_PIN, None
    else:
        raise KeyError(cid)

    if pin is not None:
        (case / "pin.txt").write_text(pin)
    if expected is not None:
        (case / "ledger.json").write_text(json.dumps(expected, indent=2))
    return case


# ------------------------------------------------------------------ bundles


def _read(bundle: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(bundle) as archive:
        return {n: archive.read(n) for n in archive.namelist() if not n.endswith("/")}


def _write(bundle: Path, data: dict[str, bytes], duplicate: str | None = None) -> None:
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, body in data.items():
            archive.writestr(name, body)
        if duplicate is not None:
            archive.writestr(duplicate, data[duplicate])


def _restate(data: dict[str, bytes], path: str) -> None:
    """Recompute one artifact digest and ``manifest_hash``, as an editor would."""
    manifest = json.loads(data["manifest.json"])
    for artifact in manifest["artifacts"]:
        if artifact["path"] == path:
            artifact["sha256"] = "sha256:" + hashlib.sha256(data[path]).hexdigest()
    manifest.pop("manifest_hash")
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    manifest["manifest_hash"] = "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()
    data["manifest.json"] = json.dumps(manifest, indent=2).encode()


def build_bundle(
    kit: Kit, cid: str, claim_scope: list[str], case: Path, intact: Path
) -> Path:
    """Write bundle case *cid* from the *intact* exported bundle."""
    case.mkdir(parents=True)
    (case / "claim.json").write_text(json.dumps({"claim_scope": claim_scope}))
    public = kit.key("bundle-signer").with_suffix(".pub").read_bytes()
    (case / "pin.txt").write_text(fingerprint(public))
    bundle = case / "bundle.zip"
    data = _read(intact)
    duplicate = None

    if cid == "B01":
        shutil.copyfile(intact, bundle)
        return case
    if cid == "B02":
        data["run-capsule/trace.jsonl"] = data["run-capsule/trace.jsonl"] + b"\n"
    elif cid == "B03":
        del data["run-capsule/env.lock"]
    elif cid == "B04":
        signature = bytearray(data["signatures/run.sig"])
        signature[0] ^= 1
        data["signatures/run.sig"] = bytes(signature)
        _restate(data, "signatures/run.sig")
    elif cid == "B05":
        data["signatures/run.cert"] = kit.key("swapped").with_suffix(".pub").read_bytes()
        _restate(data, "signatures/run.cert")
    elif cid == "B06":
        whole = intact.read_bytes()
        bundle.write_bytes(whole[: len(whole) // 2])
        return case
    elif cid == "B07":
        duplicate = "run-capsule/trace.jsonl"
    elif cid == "B08":
        edges = "lineage-subgraph/edges.jsonl"
        data[edges] = data[edges] + corpus.jsonl({"from": "01SOMEOTHERRUN"}).encode()
        _restate(data, edges)
    else:
        raise KeyError(cid)
    _write(bundle, data, duplicate)
    return case
