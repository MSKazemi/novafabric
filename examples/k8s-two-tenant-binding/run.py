"""Bind MCP tool calls of two tenants to a real API server's audit log. Experimental.

``scripts/k8s_binding_kind_smoke.sh`` creates the cluster and calls this:

    python run.py collect OUT --api-server URL --ca-file FILE --tokens DIR --audit-node CONTAINER
    python run.py check OUT        # offline: reads only OUT

``collect`` makes each tool call through ``nova capture`` and ``nova mcp-proxy`` and keeps the
capsules, the traces and one audit log of both tenants. ``check`` signs one audit statement per
case, binds the calls, swaps evidence between the tenants and writes ``OUT/report.json``. It
exits 0 only when every case came out as expected.
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, NamedTuple

import mcp_server

HERE = Path(__file__).resolve().parent
A, B = "tenant-a", "tenant-b"
READER = {A: f"system:serviceaccount:{A}:reader", B: f"system:serviceaccount:{B}:reader"}
VISITOR = f"system:serviceaccount:{B}:visitor"
#: The audit log of all calls below, and of the one call whose audit ID B used again.
SHARED_LOG, REUSED_LOG = "audit.jsonl", "audit-reused-id.jsonl"
NOT_COVERED = (
    "a vendor's MCP server, a gateway, or an agent with a language model",
    "OpenShift: no Security Context Constraint, Route or user-defined network was used",
    "users of an OIDC issuer: every identity here is a service account",
    "network isolation between the tenants, and retention or disposal of their evidence",
    "requests that are missing from the trace or were removed from the audit log",
    "sovereignty or data location: nothing here shows where data was kept",
)

#: The caller's environment variables that reach the calls.
PASSED_ON = ("PATH", "PYTHONPATH", "LD_LIBRARY_PATH", "LANG", "LC_ALL", "TMPDIR", "TZ")

#: One real tool call each: (the namespace it names, the token the MCP server used).
CALLS = {
    "a-own": (A, "reader-a"),
    "b-own": (B, "reader-b"),
    "a-reads-b": (B, "reader-a"),  # RBAC refuses it
    "visitor": (A, "visitor"),  # an identity of B that A's RoleBinding lets in
    "bad-token": (A, "invalid"),
}


class Case(NamedTuple):
    """What is combined, and what the binding must then say about the one call."""

    authorization: str
    reasons: tuple[str, ...] = ()
    api_user: str | None = None
    tenant: str = A  # whose key and API user the reader of the report trusts
    capsule: str = "a-own"
    trace: str = "a-own"
    scope: tuple[str, ...] = (A,)  # the namespaces of the signed statement
    signer: str | None = None  # default: the tenant's own
    log: str = SHARED_LOG
    #: Files handed over with the statement instead of those it was derived from.
    shown_log: str | None = None
    shown_trace: str | None = None


_NOT_VERIFIED = ("audit_evidence_not_verified",)
CASES = {
    "a-own": Case("allowed", api_user=READER[A]),
    "b-own": Case(
        "allowed", api_user=READER[B], tenant=B, capsule="b-own", trace="b-own", scope=(B,)
    ),
    # Tenant A's own statement does not show B's namespace; the operator's shows the refusal.
    "a-reads-b": Case(
        "unknown", ("audit_id_not_in_evidence",), capsule="a-reads-b", trace="a-reads-b"
    ),
    "a-reads-b-operator": Case(
        "denied", api_user=READER[A], capsule="a-reads-b", trace="a-reads-b", scope=(A, B)
    ),
    # The API server allowed it: only the expected user tells it is not tenant A's.
    "visitor": Case(
        "unknown", ("unexpected_user",), api_user=VISITOR, capsule="visitor", trace="visitor"
    ),
    "bad-token": Case("denied", ("identity_unknown",), capsule="bad-token", trace="bad-token"),
    "reused-audit-id": Case(
        "unknown", _NOT_VERIFIED, capsule="reused-id", trace="reused-id", log=REUSED_LOG
    ),
    # Evidence of tenant B handed over for tenant A's capsule.
    "statement-of-b": Case("unknown", _NOT_VERIFIED, trace="b-own", scope=(B,), signer=B),
    "statement-of-b-signed-by-a": Case(
        "unknown", ("no_audit_id_for_call",), trace="b-own", scope=(B,)
    ),
    "trace-of-b": Case("unknown", _NOT_VERIFIED, shown_trace="b-own"),
    "another-audit-log": Case("unknown", _NOT_VERIFIED, shown_log=REUSED_LOG),
    # Tenant A's trace names the audit ID of tenant B's request.
    "audit-id-of-b": Case(
        "unknown", ("namespace_mismatch", "unexpected_user"), api_user=READER[B],
        trace="forged", scope=(A, B),
    ),
    "audit-id-of-b-own-scope": Case("unknown", ("audit_id_not_in_evidence",), trace="forged"),
}  # fmt: skip


# -- collect: the only part that talks to the cluster ----------------------------------------


def _environment(home: Path) -> dict[str, str]:
    """Only what a Python program needs to start: a list of secrets to leave out is never whole."""
    env = {name: os.environ[name] for name in PASSED_ON if name in os.environ}
    return env | {"HOME": str(home), "NOVAFABRIC_HOME": str(home)}


def _trace(out: Path, call: str) -> Path:
    return out / "calls" / call / "trace.json"


def _audit_id(trace: Path) -> str:
    """The audit ID in a trace of ``mcp_server.py``: its second span is the API request."""
    spans = json.loads(trace.read_text(encoding="utf-8"))["resourceSpans"][0]["scopeSpans"][0]
    (attribute,) = spans["spans"][1]["attributes"]
    return str(attribute["value"]["arrayValue"]["values"][0]["stringValue"])


def _logged(read_log: Callable[[], bytes], start: int, audit_ids: list[str]) -> bytes:
    """The whole lines after the first *start* bytes, once every request is among them."""
    deadline = time.monotonic() + 30
    missing = sorted(audit_ids)
    while time.monotonic() < deadline:
        added = read_log()[start:]
        added = added[: added.rfind(b"\n") + 1]
        found = []
        for line in added.splitlines():
            event = json.loads(line)
            # A failed authentication is logged once, at an earlier stage than an answer.
            code = (event.get("responseStatus") or {}).get("code")
            if event["stage"] == "ResponseComplete" or code == 401:
                found.append(event["auditID"])
        missing = [a for a in set(audit_ids) if found.count(a) < audit_ids.count(a)]
        if not missing:
            return added
        time.sleep(0.5)
    raise RuntimeError(f"not in the audit log after 30 s: {', '.join(missing)}")


def collect(
    out: Path, api_server: str, ca_file: str | None, tokens: Path, read_log: Callable[[], bytes]
) -> None:
    out.mkdir(parents=True)

    def config(name: str, namespace: str, token: str) -> dict[str, Any]:
        return {
            "api_server": api_server,
            "ca_file": ca_file,
            "token_file": str(tokens / token),
            "namespace": namespace,
            "traceparent": f"00-{secrets.token_hex(16)}-{secrets.token_hex(8)}-01",
            "trace_file": str(_trace(out, name)),
        }

    def capture(name: str, namespace: str, token: str) -> None:
        directory = out / "calls" / name
        directory.mkdir(parents=True)
        config_file = directory / "config.json"
        config_file.write_text(json.dumps(config(name, namespace, token)), encoding="utf-8")
        nova = [sys.executable, "-m", "novafabric.cli.main", "capture"]
        agent = [sys.executable, str(HERE / "agent.py"), str(config_file)]
        done = subprocess.run(
            [*nova, "--output-dir", str(directory / "capsules"), "--", *agent],
            env=_environment(directory / "home"),
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        if done.returncode:
            raise RuntimeError(f"{name}: exit {done.returncode}: {done.stderr[-2000:]}")

    start = len(read_log())
    with ThreadPoolExecutor(3) as pool:
        for done in [pool.submit(capture, name, *call) for name, call in CALLS.items()]:
            done.result()
    ids = [_audit_id(_trace(out, name)) for name in CALLS]
    (out / SHARED_LOG).write_bytes(_logged(read_log, start, ids))

    # Tenant B asks the API server to log its request under the audit ID of tenant A's.
    start = len(read_log())
    capture("reused-id", A, "reader-a")
    audit_id = _audit_id(_trace(out, "reused-id"))
    status, _, answered = mcp_server.list_configmaps(
        config("reused-id", B, "reader-b"), B, audit_id=audit_id
    )
    if (status, answered) != (200, audit_id):
        raise RuntimeError(f"the API server did not take the audit ID: {status} {answered}")
    (out / REUSED_LOG).write_bytes(_logged(read_log, start, [audit_id, audit_id]))


# -- check: offline --------------------------------------------------------------------------


def _files(directory: Path) -> list[Path]:
    return [path for path in sorted(directory.rglob("*")) if path.is_file()]


def check(out: Path) -> dict[str, Any]:
    from novafabric.evidence.signing import generate_keypair

    try:
        keys = {tenant: generate_keypair(out / "keys" / tenant) for tenant in (A, B)}
        return _check(out, keys)
    finally:
        for key in _files(out / "keys"):  # OUT is copied and handed on, also after a failure
            if not key.name.endswith(".pub.pem"):
                key.unlink()


def _check(out: Path, keys: dict[str, tuple[Path, Path]]) -> dict[str, Any]:
    from novafabric.evidence.k8s_audit import derive_k8s_audit_evidence
    from novafabric.evidence.k8s_tool_binding import bind_tool_calls_to_k8s_audit
    from novafabric.evidence.signing import LocalSigner

    (out / "statements").mkdir()
    own, of_b = _trace(out, "a-own"), _trace(out, "b-own")
    _trace(out, "forged").parent.mkdir()
    _trace(out, "forged").write_text(
        own.read_text(encoding="utf-8").replace(_audit_id(own), _audit_id(of_b)), encoding="utf-8"
    )

    results: dict[str, dict[str, Any]] = {}
    for name, case in CASES.items():
        envelope = derive_k8s_audit_evidence(
            out / case.log,
            namespaces=list(case.scope),
            otlp_trace=_trace(out, case.trace),
            signer=LocalSigner(keys[case.signer or case.tenant][0]),
        )
        (out / "statements" / f"{name}.json").write_text(json.dumps(envelope), encoding="utf-8")
        (manifest,) = (out / "calls" / case.capsule / "capsules").glob("*/capsule.yaml")
        report = bind_tool_calls_to_k8s_audit(
            manifest.parent,
            envelope,
            trusted_public_key_pem=keys[case.tenant][1].read_bytes(),
            audit_log=out / (case.shown_log or case.log),
            otlp_trace=_trace(out, case.shown_trace or case.trace),
            expected_user=READER[case.tenant],
        )
        (call,) = report.calls
        got = (call.authorization, tuple(call.reasons), call.api_user)
        results[name] = {
            "authorization": call.authorization,
            "reasons": call.reasons,
            "api_user": call.api_user,
            "namespaces": [request.namespace for request in call.requests],
            "as_expected": got == (case.authorization, case.reasons, case.api_user),
        }

    # What tenant A gets: the capsules of its two calls and its own statements.
    of_a = [out / "statements" / f"{name}.json" for name in ("a-own", "a-reads-b")]
    for name in ("a-own", "a-reads-b"):
        of_a += _files(out / "calls" / name / "capsules")
    seen = b"".join(path.read_bytes() for path in of_a)
    report_data = {
        "status": "experimental",
        "cases": results,
        "marker_of_a_seen_by_a": b"marker-of-tenant-a" in seen,
        "marker_of_b_seen_by_a": b"marker-of-tenant-b" in seen,
        "not_covered": list(NOT_COVERED),
    }
    (out / "report.json").write_text(json.dumps(report_data, indent=2) + "\n", encoding="utf-8")
    return report_data


def passed(report: dict[str, Any]) -> bool:
    return (
        all(case["as_expected"] for case in report["cases"].values())
        and report["marker_of_a_seen_by_a"]
        and not report["marker_of_b_seen_by_a"]
    )


def files_with_a_token(out: Path, tokens: Path) -> list[str]:
    """Files under *out* that hold one of the bearer tokens, or the signature part of one."""
    needles = set()
    for path in tokens.iterdir():
        token = path.read_text(encoding="utf-8").strip()
        needles |= {token.encode(), token.rsplit(".", 1)[-1].encode()} - {b""}
    return [
        str(path.relative_to(out))
        for path in _files(out)
        if any(needle in path.read_bytes() for needle in needles)
    ]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="run.py")
    steps = parser.add_subparsers(dest="step", required=True)
    collecting = steps.add_parser("collect")
    collecting.add_argument("out", type=Path)
    collecting.add_argument("--api-server", required=True)
    collecting.add_argument("--ca-file")
    collecting.add_argument("--tokens", type=Path, required=True)
    collecting.add_argument("--audit-node", required=True, help="the kind node's container")
    steps.add_parser("check").add_argument("out", type=Path)
    args = parser.parse_args(argv)
    out = args.out.resolve()
    if args.step == "collect":
        command = ["docker", "exec", args.audit_node, "cat", "/var/log/kubernetes/audit.log"]

        def read_log() -> bytes:
            return subprocess.run(command, capture_output=True, check=True, timeout=60).stdout

        collect(out, args.api_server, args.ca_file, args.tokens.resolve(), read_log)
        leaked = files_with_a_token(out, args.tokens)
        if leaked:
            sys.stderr.write(f"a bearer token is in: {', '.join(leaked)}\n")
        return 1 if leaked else 0
    report = check(out)
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    return 0 if passed(report) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
