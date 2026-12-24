"""Check a signed audit statement without NovaFabric.

    python -I check_statement.py STATEMENT.json PUBLIC_KEY.pem AUDIT.jsonl TRACE.json

A second implementation of what the statement promises: the DSSE signature over the in-toto
payload, the SHA-256 of both source files, and that every record repeats what its audit line
says. It needs Python and the ``cryptography`` package, no network and no NovaFabric.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key


def _get(event: dict[str, Any], *path: str) -> Any:
    value: Any = event
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def problems(envelope: dict[str, Any], key_pem: bytes, audit: bytes, trace: bytes) -> list[str]:
    """What does not hold; empty when the statement is good."""
    key = load_pem_public_key(key_pem)
    assert isinstance(key, Ed25519PublicKey)
    payload = base64.b64decode(envelope["payload"])
    kind = envelope["payloadType"].encode()
    signed = b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload)
    try:
        key.verify(base64.b64decode(envelope["signatures"][0]["sig"]), signed)
    except InvalidSignature:
        return ["the signature is not by this key"]
    statement = json.loads(payload)
    found = []
    if statement["subject"][0]["digest"]["sha256"] != hashlib.sha256(audit).hexdigest():
        found.append("the audit log is not the one that was signed")
    traced = statement["predicate"]["otlp_source"]["sha256"].removeprefix("sha256:")
    if traced != hashlib.sha256(trace).hexdigest():
        found.append("the trace is not the one that was signed")
    if found:
        return found
    lines = audit.split(b"\n")
    for record in statement["predicate"]["records"]:
        event = json.loads(lines[record["source_lines"][-1] - 1])
        said = {
            "audit_id": _get(event, "auditID"),
            "user": _get(event, "user", "username"),
            "namespace": _get(event, "objectRef", "namespace"),
            "verb": _get(event, "verb"),
            "response_code": _get(event, "responseStatus", "code"),
            "authorization_decision": _get(event, "annotations", "authorization.k8s.io/decision"),
        }
        found += [
            f"{record['audit_id']}: {name} is {record[name]!r}, the log says {value!r}"
            for name, value in said.items()
            if record[name] != value
        ]
    return found


def main(argv: list[str]) -> int:
    statement, key, audit, trace = (Path(name).read_bytes() for name in argv)
    found = problems(json.loads(statement), key, audit, trace)
    print("\n".join(found) if found else "OK: signature, source digests and records")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
