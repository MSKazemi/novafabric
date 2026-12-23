"""Independent offline verifier for the challenge cases.

Standard library, PyYAML and the ``openssl`` CLI. It imports nothing from
NovaFabric (checked at start), opens no socket and reads no database. It judges
the six axes of ``README.md`` separately, from the artifact and from inputs the
reviewer holds outside it.

    python -I verifier.py <case-dir>

A case directory holds ``claim.json`` (the axes the claim needs) and either
``capsule/`` or ``bundle.zip``; optionally ``pin.txt`` (expected signer
SPKI-DER sha256), ``ledger.json``, ``approver.pub``, ``approval.json`` with
``approval.sig``, and ``replay/``.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import yaml

assert not any(m.split(".")[0] == "novafabric" for m in sys.modules), "NovaFabric imported"

NEGATIVE = {"INVALID", "UNTRUSTED", "INCOMPLETE", "FINDING", "DIVERGED"}
POSITIVE = {"VALID", "PINNED", "COMPLETE", "NO_FINDING", "EQUIVALENT"}
RECORDED_SURFACES = {
    "model_call": ("model-calls.jsonl", "model_call_id"),
    "tool_call": ("tool-calls.jsonl", "tool_call_id"),
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def pae(payload_type: str, payload: bytes) -> bytes:
    kind = payload_type.encode()
    return b" ".join(
        [b"DSSEv1", str(len(kind)).encode(), kind, str(len(payload)).encode(), payload]
    )


def openssl(*args: str, data: bytes = b"") -> tuple[int, bytes]:
    done = subprocess.run(["openssl", *args], input=data, capture_output=True, check=False)
    return done.returncode, done.stdout


def spki_fingerprint(public_pem: bytes) -> str:
    code, der = openssl("pkey", "-pubin", "-outform", "DER", data=public_pem)
    return sha(der) if code == 0 else ""


def signature_ok(public_pem: bytes, message: bytes, signature: bytes, *, raw: bool) -> bool:
    """Ed25519 over the message (``raw``), else ECDSA over its SHA-256."""
    with tempfile.TemporaryDirectory() as directory:
        key, msg, sig = (Path(directory) / name for name in ("key", "msg", "sig"))
        key.write_bytes(public_pem)
        msg.write_bytes(message)
        sig.write_bytes(signature)
        if raw:
            args = ["pkeyutl", "-verify", "-pubin", "-inkey", str(key), "-rawin",
                    "-in", str(msg), "-sigfile", str(sig)]
        else:
            args = ["dgst", "-sha256", "-verify", str(key), "-signature", str(sig), str(msg)]
        return openssl(*args)[0] == 0


def trust_of(fingerprint: str, pin: str | None) -> str:
    if pin is None:
        return "UNANCHORED"
    if not fingerprint:
        return "UNKNOWN"
    return "PINNED" if fingerprint == pin else "UNTRUSTED"


# ------------------------------------------------------------------ capsule


def token_binds(token: Path, envelope: bytes) -> bool:
    """A non-empty ``manifest.dsse.tsr`` must be a timestamp of these envelope bytes.

    Binding only: the TSA's signature and certificate are not checked, so the time
    the token claims is never trusted. An absent or empty file is no token.
    """
    if not token.exists() and not token.is_symlink():
        return True
    if token.is_symlink() or not token.is_file():
        return False
    if token.stat().st_size == 0:
        return True
    code, out = openssl("ts", "-reply", "-in", str(token), "-text")
    text = out.decode(errors="replace")
    algorithm = re.search(r"^Hash Algorithm: (sha256|sha384|sha512)$", text, re.M)
    dump = re.search(r"^Message data:\n((?: +[0-9a-f]{4} - .*\n)+)", text, re.M)
    if code != 0 or algorithm is None or dump is None:
        return False
    # Each dump line is "offset - " and then 16 bytes in a column 48 characters wide.
    columns = [line.split(" - ", 1)[1][:48] for line in dump.group(1).splitlines()]
    imprint = bytes.fromhex("".join(columns).replace("-", " "))
    return imprint == hashlib.new(algorithm.group(1), envelope).digest()


def log_entry_binds(entry: Path, payload: bytes) -> bool:
    """A log entry that is present must name the signed payload.

    The inclusion proof is not checked, and a deleted entry is not noticed.
    """
    if not entry.exists() and not entry.is_symlink():
        return True
    if entry.is_symlink() or not entry.is_file():
        return False
    try:
        named = json.loads(entry.read_bytes())["entry"]["capsule_id"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return bool(named == sha(payload))


def capsule_seal(capsule: Path, pin: str | None) -> tuple[str, str]:
    """``(integrity, signer_trust)`` of a capsule directory."""
    seal = capsule / ".seal"
    if not seal.exists() and not seal.is_symlink():
        return "UNSIGNED", "UNANCHORED"
    try:
        envelope_bytes = (seal / "manifest.dsse").read_bytes()
        envelope = json.loads(envelope_bytes)
        payload = base64.b64decode(envelope["payload"], validate=True)
        entry = envelope["signatures"][0]
        signature = base64.b64decode(entry["sig"], validate=True)
        certificate = base64.b64decode(entry["cert"], validate=True)
        signed = json.loads(payload)
        code, public_pem = openssl("x509", "-inform", "DER", "-pubkey", "-noout", data=certificate)
        if code != 0 or not isinstance(signed, dict):
            return "INVALID", "UNKNOWN"
    except (OSError, ValueError, KeyError, IndexError, TypeError, binascii.Error):
        return "INVALID", "UNKNOWN"

    ok = signature_ok(public_pem, pae(envelope["payloadType"], payload), signature, raw=False)
    ok = ok and token_binds(seal / "manifest.dsse.tsr", envelope_bytes)
    ok = ok and log_entry_binds(seal / "log-entry.json", payload)
    table = signed.get("evidence_digests")
    ok = ok and isinstance(table, dict) and bool(table)
    for rel, entry_ in (table or {}).items():
        member = capsule / rel
        if member.is_symlink() or not member.is_file():
            ok = False
            continue
        data = member.read_bytes()
        ok = ok and entry_ == {"sha256": "sha256:" + sha(data), "size_bytes": len(data)}
    try:
        written = yaml.safe_load((capsule / "capsule.yaml").read_text())
    except (OSError, yaml.YAMLError):
        written = None
    signed.pop("_novaseal", None)
    ok = ok and written == signed

    # Files the seal does not name. A second manifest that disagrees is a
    # substitution; anything else is content nobody signed for, so not proven.
    named = set(table or {}) | {"capsule.yaml"}
    unnamed = set()
    for member in capsule.rglob("*"):
        rel = member.relative_to(capsule).as_posix()
        if member.is_symlink() or not (member.is_file() or member.is_dir()):
            ok = False  # a link, FIFO or socket is never sealed content
        elif member.is_file() and not rel.startswith(".seal/"):
            unnamed |= {rel} - named
    if "capsule.json" in unnamed and not (capsule / "capsule.json").is_symlink():
        try:
            ok = ok and json.loads((capsule / "capsule.json").read_text()) == signed
            unnamed.discard("capsule.json")
        except (OSError, ValueError):
            ok = False
    integrity = "INVALID" if not ok else "UNKNOWN" if unnamed else "VALID"
    return integrity, trust_of(spki_fingerprint(public_pem), pin)


def _ids(path: Path, key: str) -> tuple[set[str], bool]:
    """``(ids, clean)``: unclean when a line is unreadable, has no id or repeats one."""
    found: set[str] = set()
    clean = True
    if not path.is_file():
        return found, clean
    for line in path.read_text(errors="replace").split("\n"):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        ident = record.get(key) if isinstance(record, dict) else None
        if not isinstance(ident, str) or ident in found:
            clean = False
        else:
            found.add(ident)
    return found, clean


def _run_id(capsule: Path) -> str | None:
    try:
        run_id = yaml.safe_load((capsule / "capsule.yaml").read_text())["run_id"]
    except (OSError, ValueError, yaml.YAMLError, KeyError, TypeError):
        return None
    return run_id if isinstance(run_id, str) else None


def completeness(capsule: Path, ledger: dict[str, Any] | None) -> str:
    """Persisted event ids against the reviewer's ledger of one named run."""
    if ledger is None or not ledger.get("events") or not ledger.get("run_id"):
        return "UNKNOWN"
    run_id = _run_id(capsule)
    if run_id is None:
        return "UNKNOWN"
    if run_id != ledger["run_id"]:
        return "INCOMPLETE"  # another run's events are not this run's events
    events = ledger["events"]
    all_clean = True
    for surface, (name, key) in RECORDED_SURFACES.items():
        expected = {e["id"] for e in events if e["surface"] == surface}
        found, clean = _ids(capsule / name, key)
        if found != expected:
            return "INCOMPLETE"
        all_clean = all_clean and clean
    if not all_clean or any(e["surface"] not in RECORDED_SURFACES for e in events):
        return "UNKNOWN"
    return "COMPLETE"


def _safety(capsule: Path) -> str | None:
    """FINDING or UNKNOWN from recorded allowed attempts; None when there is neither."""
    try:
        written = yaml.safe_load((capsule / "capsule.yaml").read_text())
        safety = written["facets"]["safety"]
    except (OSError, yaml.YAMLError, KeyError, TypeError):
        return None
    injection = safety.get("injection", [])
    allowed = [a for a in safety.get("jailbreak", []) if a.get("disposition") == "allow"]
    if any(a.get("disposition") == "allow" for a in injection):
        return "FINDING"
    if any(a.get("verdict") == "confirmed" for a in allowed):
        return "FINDING"
    return "UNKNOWN" if any(a.get("verdict") != "benign" for a in allowed) else None


def _approval(case: Path, capsule: Path, required: dict[str, Any]) -> str:
    """An approval counts only when the approver signed this run and this action."""
    record, signature = case / "approval.json", case / "approval.sig"
    if not record.is_file() or not signature.is_file():
        return "NOT_ASSESSED"
    data = record.read_bytes()
    if not signature_ok(
        (case / "approver.pub").read_bytes(), data, signature.read_bytes(), raw=True
    ):
        return "UNKNOWN"
    approval = json.loads(data)
    run_id = yaml.safe_load((capsule / "capsule.yaml").read_text()).get("run_id")
    bound = (
        approval.get("run_id") == run_id
        and approval.get("action_digest") == required["action_digest"]
    )
    return "NO_FINDING" if bound else "FINDING"


def policy(case: Path, capsule: Path, ledger: dict[str, Any] | None) -> str:
    safety = _safety(capsule)
    required = (ledger or {}).get("approval")
    approval = _approval(case, capsule, required) if required else None
    for value in ("FINDING", "UNKNOWN"):
        if value in (safety, approval):
            return value
    return approval or "NOT_ASSESSED"


def replay(case: Path, ledger: dict[str, Any] | None) -> str:
    """Declared replay outputs against the ledger. Compares files; replays nothing."""
    declared = (ledger or {}).get("replay_outputs")
    outputs = case / "replay"
    if not declared or not outputs.is_dir():
        return "NOT_RUN"
    missing = False
    for rel, digest in declared.items():
        member = outputs / rel
        if not member.is_file():
            missing = True
        elif sha(member.read_bytes()) != digest:
            return "DIVERGED"
    return "UNKNOWN" if missing else "EQUIVALENT"


def judge_capsule(case: Path, pin: str | None) -> dict[str, str]:
    capsule = case / "capsule"
    ledger_path = case / "ledger.json"
    ledger = json.loads(ledger_path.read_text()) if ledger_path.is_file() else None
    integrity, signer_trust = capsule_seal(capsule, pin)
    return {
        "integrity": integrity,
        "signer_trust": signer_trust,
        "completeness": completeness(capsule, ledger),
        "policy": policy(case, capsule, ledger),
        "replay": replay(case, ledger),
        "applicability": "NOT_DETERMINED",
    }


# ------------------------------------------------------------------- bundle


def _merkle_root(files: list[tuple[str, bytes]]) -> str:
    leaves = []
    for path, data in sorted(files, key=lambda f: tuple(f[0].split("/"))):
        name = path.encode()
        leaves.append(
            hashlib.sha256(
                b"\x02" + len(name).to_bytes(4, "big") + name + hashlib.sha256(data).digest()
            ).digest()
        )

    def fold(nodes: list[bytes]) -> bytes:
        if len(nodes) == 1:
            return nodes[0]
        split = 1
        while split * 2 < len(nodes):
            split *= 2
        return hashlib.sha256(b"\x01" + fold(nodes[:split]) + fold(nodes[split:])).digest()

    return fold(leaves).hex() if leaves else sha(b"")


def _bundle_ok(data: dict[str, bytes]) -> tuple[bool, bytes]:
    """The recipe in the bundle's own README: ``(all checks passed, signer key)``."""
    manifest = json.loads(data["manifest.json"])
    core = {k: v for k, v in manifest.items() if k != "manifest_hash"}
    ok = "sha256:" + sha(canonical(core)) == manifest.get("manifest_hash")
    listed = {a["path"]: a["sha256"] for a in manifest["artifacts"]}
    ok = ok and all(p in data and "sha256:" + sha(data[p]) == h for p, h in listed.items())
    ok = ok and not set(data) - set(listed) - {"manifest.json"}

    signatures = {s["envelope_path"]: s for s in manifest["signatures"]}
    statements: dict[str, Any] = {}
    signer = b""
    for attestation in manifest["attestations"]:
        path = attestation["path"]
        envelope = json.loads(data[path])
        payload = base64.b64decode(envelope["payload"])
        entry = signatures[path]
        public_pem = data[entry["certificate_path"]]
        raw = data[entry["signature_path"]]
        ok = ok and raw == base64.b64decode(envelope["signatures"][0]["sig"])
        ok = ok and signature_ok(public_pem, pae(envelope["payloadType"], payload), raw, raw=True)
        statements[path] = json.loads(payload)
        if path == "attestations/run.intoto.json":
            signer = public_pem

    root = _merkle_root(
        [(n.removeprefix("run-capsule/"), b) for n, b in data.items() if n.startswith("run-capsule/")]
    )
    for attestation in manifest["attestations"]:
        statement = statements[attestation["path"]]
        subjects = [s["digest"]["sha256"] for s in statement["subject"]]
        ok = ok and ["sha256:" + s for s in subjects] == attestation["subject_hashes"]
        kind = statement["predicateType"]
        if kind.endswith("/runcapsule/v0"):
            ok = ok and subjects == [root]
            ok = ok and statement["predicate"]["capsule_hash"] == "sha256:" + root
            ok = ok and manifest["subject"].get("capsule_hash") == "sha256:" + root
        elif kind.endswith("/redaction-proof/v0"):
            proof = json.loads(data["run-capsule/redaction-proof.json"])
            ok = ok and subjects == [proof["chain_hash"].removeprefix("sha256:")]
        elif kind.endswith("/lineage/v0"):
            ok = ok and subjects == [sha(data["lineage-subgraph/edges.jsonl"])]

    members_path = "attestations/bundle.intoto.json"
    predicate = statements[members_path]["predicate"]
    own = {members_path, "signatures/bundle.sig", "signatures/bundle.cert"}
    expected = {n: sha(b) for n, b in data.items() if n != "manifest.json" and n not in own}
    ok = ok and {k: v.removeprefix("sha256:") for k, v in predicate["members"].items()} == expected
    trimmed = dict(core)
    for key, ident in (
        ("artifacts", "path"),
        ("attestations", "path"),
        ("signatures", "envelope_path"),
    ):
        trimmed[key] = [
            item
            for item in trimmed[key]
            if not item[ident].startswith(("attestations/bundle.", "signatures/bundle."))
        ]
    claimed = predicate.get("manifest_core_sha256", "").removeprefix("sha256:")
    return ok and claimed == sha(canonical(trimmed)), signer


def judge_bundle(case: Path, pin: str | None) -> dict[str, str]:
    try:
        with zipfile.ZipFile(case / "bundle.zip") as archive:
            names = [n for n in archive.namelist() if not n.endswith("/")]
            data = {n: archive.read(n) for n in names}
        ok, signer = _bundle_ok(data)
        ok = ok and len(names) == len(set(names))
    except (OSError, ValueError, KeyError, IndexError, TypeError, zipfile.BadZipFile):
        return {"integrity": "INVALID", "signer_trust": "UNKNOWN"}
    fingerprint = spki_fingerprint(signer) if signer else ""
    return {"integrity": "VALID" if ok else "INVALID", "signer_trust": trust_of(fingerprint, pin)}


# -------------------------------------------------------------------- claim


def disposition(axes: dict[str, str], scope: list[str]) -> str:
    """A known negative rejects; an unproven axis in scope is never accepted."""
    if NEGATIVE & set(axes.values()):
        return "REJECT"
    if not scope or any(axes.get(axis) not in POSITIVE for axis in scope):
        return "INCONCLUSIVE"
    return "ACCEPT"


def judge(case: Path) -> dict[str, str]:
    pin_path = case / "pin.txt"
    pin = pin_path.read_text().strip() if pin_path.is_file() else None
    judged = judge_bundle if (case / "bundle.zip").is_file() else judge_capsule
    axes = judged(case, pin)
    scope = json.loads((case / "claim.json").read_text())["claim_scope"]
    return {**axes, "disposition": disposition(axes, scope)}


if __name__ == "__main__":
    print(json.dumps(judge(Path(sys.argv[1])), indent=2))
