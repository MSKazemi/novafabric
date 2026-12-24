"""Check a signed audit statement without NovaFabric.

    python -I check_statement.py STATEMENT.json PUBLIC_KEY.pem AUDIT.jsonl TRACE.json

A second implementation of what the statement promises: the DSSE signature over the in-toto
payload, the types, the SHA-256 of both source files, and that the audit ID, user, namespace,
verb, response code and decision of every record are those of its audit line. The other known
fields are not compared; a field that is not known, or a statement without records, is refused.
It needs Python and the ``cryptography`` package, no network and no NovaFabric.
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

PAYLOAD_TYPE = "application/vnd.in-toto+json"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://novafabric.io/k8s-audit-derivation/v0"
_SOURCE = {"sha256": None, "size_bytes": None}
#: Every field a statement of this type has; a list stands for any number of its one element.
FIELDS: dict[str, Any] = {
    "_type": None,
    "subject": [{"name": None, "digest": {"sha256": None}}],
    "predicateType": None,
    "predicate": {
        "audit_source": _SOURCE,
        "otlp_source": _SOURCE,
        "coverage": dict.fromkeys((
            "lines", "invalid_events", "duplicate_events", "conflicting_events",
            "out_of_scope_events", "incomplete_records", "truncated_tail", "spans_linked",
            "spans_unmatched",
        )),
        "records": [{
            "spans": [dict.fromkeys(("trace_id", "span_id", "link_attribute"))],
            **dict.fromkeys((
                "audit_id", "stages", "terminal", "source_lines", "verb", "user",
                "impersonated_user", "namespace", "resource", "subresource", "name",
                "object_uid", "resource_version", "response_code", "authorization_decision",
                "request_received_at", "stage_at",
            )),
        }],
        **dict.fromkeys((
            "schema_version", "namespaces", "collected_at", "derived_at", "producer_signature",
            "signed_by", "status", "reasons", "caveats",
        )),
    },
}  # fmt: skip


def _unknown(value: Any, known: Any, path: str = "") -> list[str]:
    """The fields in *value* that *known* does not have."""
    if isinstance(known, list) and isinstance(value, list):
        return [name for item in value for name in _unknown(item, known[0], path)]
    if not isinstance(known, dict) or not isinstance(value, dict):
        return []
    found = [f"unknown field: {path}{name}" for name in value if name not in known]
    for name in value.keys() & known.keys():
        found += _unknown(value[name], known[name], f"{path}{name}.")
    return found


def _get(event: dict[str, Any], *path: str) -> Any:
    value: Any = event
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def problems(
    envelope: dict[str, Any], key_pem: bytes, audit: bytes, trace: bytes
) -> tuple[list[str], int]:
    """What does not hold, empty when the statement is good, and the number of its records."""
    key = load_pem_public_key(key_pem)
    assert isinstance(key, Ed25519PublicKey)
    payload = base64.b64decode(envelope["payload"])
    kind = envelope["payloadType"].encode()
    signed = b"DSSEv1 %d %s %d %s" % (len(kind), kind, len(payload), payload)
    try:
        key.verify(base64.b64decode(envelope["signatures"][0]["sig"]), signed)
    except InvalidSignature:
        return ["the signature is not by this key"], 0
    if envelope["payloadType"] != PAYLOAD_TYPE:
        return [f"the payload type is {envelope['payloadType']!r}"], 0
    statement = json.loads(payload)
    if statement["_type"] != STATEMENT_TYPE:
        return [f"the statement type is {statement['_type']!r}"], 0
    if statement["predicateType"] != PREDICATE_TYPE:
        return [f"the predicate type is {statement['predicateType']!r}"], 0
    records = statement["predicate"]["records"]
    found = _unknown(statement, FIELDS)
    if not records:
        found.append("the statement has no records")
    if statement["subject"][0]["digest"]["sha256"] != hashlib.sha256(audit).hexdigest():
        found.append("the audit log is not the one that was signed")
    traced = statement["predicate"]["otlp_source"]["sha256"].removeprefix("sha256:")
    if traced != hashlib.sha256(trace).hexdigest():
        found.append("the trace is not the one that was signed")
    if found:
        return found, len(records)
    lines = audit.split(b"\n")
    for record in records:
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
    return found, len(records)


def main(argv: list[str]) -> int:
    statement, key, audit, trace = (Path(name).read_bytes() for name in argv)
    found, records = problems(json.loads(statement), key, audit, trace)
    good = f"OK: signature, types, source digests and {records} record(s)"
    print("\n".join(found) if found else good)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
