"""examples/k8s-two-tenant-binding: two tenants' tool calls against a stand-in API server.

The stand-in answers and logs as an API server does, on loopback. It is not Kubernetes: the
real one is only reached by ``scripts/k8s_binding_kind_smoke.sh``. The manifests, the example's
own capture and all its checks are the real ones.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import shutil
import subprocess
import sys
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

# One xdist worker, so the module-scoped demo run happens once and not once per worker.
pytestmark = pytest.mark.xdist_group("example-k8s-two-tenant-binding")

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "k8s-two-tenant-binding"
#: token -> (user, namespaces its RoleBindings let it read)
USERS = {
    "synthetic-reader-a": ("system:serviceaccount:tenant-a:reader", {"tenant-a"}),
    "synthetic-reader-b": ("system:serviceaccount:tenant-b:reader", {"tenant-b"}),
    "synthetic-visitor": ("system:serviceaccount:tenant-b:visitor", {"tenant-a"}),
}


@pytest.fixture(scope="module")
def example() -> Iterator[ModuleType]:
    sys.path.insert(0, str(EXAMPLE))
    try:
        spec = importlib.util.spec_from_file_location("k8s_two_tenant_run", EXAMPLE / "run.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path.remove(str(EXAMPLE))
        sys.modules.pop("mcp_server", None)


@contextmanager
def _api_server(log: Path) -> Iterator[str]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            namespace = self.path.split("/")[4]
            token = self.headers["Authorization"].removeprefix("Bearer ")
            user, allowed = USERS.get(token, (None, set()))
            code = 401 if user is None else 200 if namespace in allowed else 403
            sent_id = self.headers.get("Audit-ID") or str(uuid.uuid4())
            audit_id = sent_id.replace("\r", "").replace("\n", "")  # goes back in a header
            event: dict[str, Any] = {
                "kind": "Event",
                "apiVersion": "audit.k8s.io/v1",
                "level": "Metadata",
                "auditID": audit_id,
                "stage": "ResponseStarted" if code == 401 else "ResponseComplete",
                "requestURI": self.path,
                "verb": "list",
                "user": {"username": user} if user else {},
                "sourceIPs": ["192.0.2.10"],
                "objectRef": {"resource": "configmaps", "namespace": namespace, "apiVersion": "v1"},
                "responseStatus": {"metadata": {}, "code": code},
            }
            if user:
                decision = "allow" if code == 200 else "forbid"
                event["annotations"] = {"authorization.k8s.io/decision": decision}
            items = [{"metadata": {"name": f"marker-of-{namespace}"}}] if code == 200 else []
            body = json.dumps({"items": items}).encode()
            self.send_response(code)
            self.send_header("Audit-ID", audit_id)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            with log.open("a", encoding="utf-8") as file:
                file.write(json.dumps(event, separators=(",", ":")) + "\n")

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture(scope="module")
def collected(example: ModuleType, tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("two-tenants")
    tokens, log = root / "tokens", root / "audit.log"
    tokens.mkdir()
    log.touch()
    for name, token in zip(("reader-a", "reader-b", "visitor"), USERS):
        (tokens / name).write_text(token, encoding="utf-8")
    (tokens / "invalid").write_text("synthetic-revoked", encoding="utf-8")
    with _api_server(log) as url:
        example.collect(root / "out", url, None, tokens, log.read_bytes)
    assert example.files_with_a_token(root / "out", tokens) == []
    leak = root / "out" / "leak.txt"
    leak.write_text("Bearer synthetic-visitor", encoding="utf-8")
    assert example.files_with_a_token(root / "out", tokens) == ["leak.txt"]
    leak.unlink()
    return root / "out"


@pytest.fixture()
def out(collected: Path, tmp_path: Path) -> Path:
    shutil.copytree(collected, tmp_path / "out")
    return tmp_path / "out"


def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("the check opened a network connection")

    monkeypatch.setattr("socket.socket.connect", refuse)
    monkeypatch.setattr("socket.socket.connect_ex", refuse)
    monkeypatch.setattr("socket.getaddrinfo", refuse)


def test_every_case_comes_out_as_expected_without_a_network(
    example: ModuleType, out: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _no_network(monkeypatch)
    report = example.check(out)
    cases = report["cases"]
    assert {n: c for n, c in cases.items() if not c["as_expected"]} == {}
    assert [n for n, c in cases.items() if c["authorization"] == "allowed"] == ["a-own", "b-own"]
    assert example.passed(report)
    assert not list((out / "keys").rglob("ed25519.pem"))  # no signing key is left


def test_a_call_the_cluster_wrongly_allowed_fails_the_run(example: ModuleType, out: Path) -> None:
    """As with a role that reaches both tenants: the check must notice, not only pass."""
    log = out / "audit.jsonl"
    wrong = log.read_text(encoding="utf-8").replace('"forbid"', '"allow"').replace(":403", ":200")
    log.write_text(wrong, encoding="utf-8")
    report = example.check(out)
    assert report["cases"]["a-reads-b-operator"]["authorization"] == "allowed"
    assert not example.passed(report)


def test_a_marker_of_the_other_tenant_fails_the_run(example: ModuleType, out: Path) -> None:
    (calls,) = (out / "calls" / "a-own" / "capsules").glob("*/tool-calls.jsonl")
    calls.write_bytes(calls.read_bytes().replace(b"marker-of-tenant-a", b"marker-of-tenant-b"))
    assert not example.passed(example.check(out))


def test_a_checker_without_novafabric_agrees(example: ModuleType, out: Path) -> None:
    example.check(out)
    log, trace = out / "audit.jsonl", out / "calls" / "a-own" / "trace.json"

    def verdict(tenant: str, audit: Path) -> tuple[int, str]:
        (key,) = (out / "keys" / tenant).glob("*.pub.pem")
        done = subprocess.run(
            [
                sys.executable, "-I", str(EXAMPLE / "check_statement.py"),
                str(out / "statements" / "a-own.json"), str(key), str(audit),
                str(trace),
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        return done.returncode, done.stdout + done.stderr

    assert "novafabric" not in _imports(EXAMPLE / "check_statement.py")
    code, text = verdict("tenant-a", log)
    records = [namespace for namespace, _ in example.CALLS.values()].count("tenant-a")
    assert (code, text) == (0, f"OK: signature, types, source digests and {records} record(s)\n")
    assert verdict("tenant-b", log) == (1, "the signature is not by this key\n")
    altered = out / "altered.jsonl"
    altered.write_bytes(log.read_bytes().replace(b"allow", b"forbid"))
    assert verdict("tenant-a", altered) == (1, "the audit log is not the one that was signed\n")


def _imports(path: Path) -> set[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return {
        line.split()[1].split(".")[0] for line in lines if line.startswith(("import ", "from "))
    }


def _objects() -> list[dict[str, Any]]:
    return list(yaml.safe_load_all((EXAMPLE / "tenants.yaml").read_text(encoding="utf-8")))


def test_the_tenants_have_namespaced_read_rights_only() -> None:
    objects = _objects()
    kinds = {"Namespace", "ServiceAccount", "Role", "RoleBinding", "ConfigMap"}
    assert {o["kind"] for o in objects} == kinds
    for item in objects:
        if item["kind"] == "Role":
            assert item["rules"] == [
                {"apiGroups": [""], "resources": ["configmaps"], "verbs": ["list"]}
            ]
        if item["kind"] == "RoleBinding":
            assert item["roleRef"]["kind"] == "Role"
            assert {s["kind"] for s in item["subjects"]} == {"ServiceAccount"}
        if item["kind"] == "Namespace":
            labels = item["metadata"]["labels"]
            assert labels["pod-security.kubernetes.io/enforce"] == "restricted"
        if item["kind"] == "ServiceAccount":
            assert item["automountServiceAccountToken"] is False


def test_the_stand_in_grants_what_the_manifests_grant() -> None:
    granted: dict[str, set[str]] = {user: set() for user, _ in USERS.values()}
    for item in _objects():
        for subject in item.get("subjects", []):
            user = f"system:serviceaccount:{subject['namespace']}:{subject['name']}"
            granted[user].add(item["metadata"]["namespace"])
    assert granted == dict(USERS.values())


def test_the_cluster_logs_metadata_of_the_two_tenants_only() -> None:
    policy = yaml.safe_load((EXAMPLE / "audit-policy.yaml").read_text(encoding="utf-8"))
    logged, rest = policy["rules"]
    assert (logged["level"], logged["namespaces"]) == ("Metadata", ["tenant-a", "tenant-b"])
    assert rest == {"level": "None"}
    (node,) = yaml.safe_load((EXAMPLE / "kind.yaml").read_text(encoding="utf-8"))["nodes"]
    server = yaml.safe_load(node["kubeadmConfigPatches"][0])["apiServer"]
    # A map, as in older guides, is refused by kubeadm v1beta4 (Kubernetes 1.36 and later).
    arguments = {a["name"]: a["value"] for a in server["extraArgs"]}
    assert arguments["audit-policy-file"] == node["extraMounts"][0]["containerPath"]
    mounted = [v["mountPath"] for v in server["extraVolumes"]]
    assert all(any(v.startswith(m) for m in mounted) for v in arguments.values())


def test_the_kind_script_uses_the_pinned_release_and_node_image() -> None:
    script = (ROOT / "scripts" / "k8s_binding_kind_smoke.sh").read_text(encoding="utf-8")
    workflow = (ROOT / ".github" / "workflows" / "helm-kind.yml").read_text(encoding="utf-8")
    pins = [
        line.split("=", 1)[1].strip('"')
        for line in script.splitlines()
        if line.startswith(("KIND_VERSION=", "KIND_NODE_IMAGE="))
    ]
    assert len(pins) == 2 and "@sha256:" in pins[1]
    assert all(pin in workflow for pin in pins)


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_a_redirect_is_not_followed_with_the_token(
    example: ModuleType, tmp_path: Path, code: int
) -> None:
    elsewhere: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/stolen":
                elsewhere.append(self.headers["Authorization"])
            self.send_response(code if self.path != "/stolen" else 200)
            self.send_header("Location", f"http://localhost:{self.server.server_address[1]}/stolen")
            self.send_header("Audit-ID", "the-first-answer")
            self.send_header("Content-Length", "12")
            self.end_headers()
            self.wfile.write(b'{"items":[]}')

        def log_message(self, format: str, *args: Any) -> None:
            pass

    (tmp_path / "token").write_text("synthetic-reader-a", encoding="utf-8")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        config = {
            "api_server": f"http://127.0.0.1:{server.server_port}",
            "token_file": str(tmp_path / "token"),
        }
        answer = example.mcp_server.list_configmaps(config, "tenant-a")
    finally:
        server.shutdown()
        server.server_close()
    assert elsewhere == []
    assert answer == (code, [], "the-first-answer")


def test_a_check_that_fails_leaves_no_signing_key(example: ModuleType, tmp_path: Path) -> None:
    out = tmp_path / "out"  # nothing was collected
    out.mkdir()
    with pytest.raises(FileNotFoundError):
        example.check(out)
    assert not [p for p in out.rglob("*") if p.is_file() and not p.name.endswith(".pub.pem")]


def test_the_kind_script_copies_no_signing_key(tmp_path: Path) -> None:
    """Also when the check was killed and could not remove them itself."""
    script = (ROOT / "scripts" / "k8s_binding_kind_smoke.sh").read_text(encoding="utf-8")
    lines = [line.strip() for line in script.splitlines()]
    (remove,) = [i for i, line in enumerate(lines) if line.startswith('find "$WORK/out/keys"')]
    (copy,) = [i for i, line in enumerate(lines) if line.startswith('cp -R "$WORK/out"')]
    assert remove < copy
    keys = tmp_path / "out" / "keys" / "tenant-a"
    keys.mkdir(parents=True)
    for name in ("ed25519.pem", "ed25519.pub.pem"):
        (keys / name).touch()
    subprocess.run(["bash", "-ec", lines[remove]], env={"WORK": str(tmp_path)}, check=True)
    assert [p.name for p in keys.iterdir()] == ["ed25519.pub.pem"]


def test_only_named_variables_reach_the_calls(
    example: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secrets = (
        "MISTRAL_API_KEY", "AZURE_OPENAI_API_KEY", "GITHUB_TOKEN", "KUBECONFIG", "HTTPS_PROXY",
        "NOVAFABRIC_CAPSULE_DIR", "A_NAME_NOBODY_THOUGHT_OF",
    )  # fmt: skip
    with monkeypatch.context() as patched:
        for name in secrets:
            patched.setenv(name, "synthetic-secret")
        environment = example._environment(tmp_path)
    assert "synthetic-secret" not in environment.values()
    assert environment["PATH"]
    assert environment["HOME"] == environment["NOVAFABRIC_HOME"] == str(tmp_path)


def _checked(tmp_path: Path, change: Any, payload_type: str | None = None) -> tuple[int, str]:
    """What ``check_statement.py`` says of a rightly signed statement after *change*."""
    from novafabric.evidence.intoto import DSSE_PAYLOAD_TYPE, dsse_sign_payload
    from novafabric.evidence.k8s_audit import derive_k8s_audit_evidence
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    private, public = generate_keypair(tmp_path / "key")
    log, trace = tmp_path / "audit.jsonl", tmp_path / "trace.json"
    event = {
        "kind": "Event", "apiVersion": "audit.k8s.io/v1", "level": "Metadata",
        "auditID": "one", "stage": "ResponseComplete", "verb": "list",
        "user": {"username": "reader"},
        "objectRef": {"resource": "configmaps", "namespace": "tenant-a"},
        "responseStatus": {"code": 200},
    }  # fmt: skip
    log.write_text(json.dumps(event) + "\n", encoding="utf-8")
    attribute = {"key": "k8s.audit.id", "value": {"stringValue": "one"}}
    span = {"traceId": "1" * 32, "spanId": "2" * 16, "attributes": [attribute]}
    trace.write_text(
        json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}), encoding="utf-8"
    )
    envelope = derive_k8s_audit_evidence(
        log, namespaces=["tenant-a"], otlp_trace=trace, signer=LocalSigner(private)
    )
    statement = json.loads(base64.b64decode(envelope["payload"]))
    assert len(statement["predicate"]["records"][0]["spans"]) == 1
    change(statement)
    signed = dsse_sign_payload(
        json.dumps(statement).encode(), payload_type or DSSE_PAYLOAD_TYPE, LocalSigner(private)
    )
    (tmp_path / "statement.json").write_text(json.dumps(signed), encoding="utf-8")
    files = [str(p) for p in (tmp_path / "statement.json", public, log, trace)]
    done = subprocess.run(
        [sys.executable, "-I", str(EXAMPLE / "check_statement.py"), *files],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    return done.returncode, done.stdout + done.stderr


def test_the_checker_says_how_many_records_it_checked(tmp_path: Path) -> None:
    code, text = _checked(tmp_path, lambda statement: None)
    assert (code, text) == (0, "OK: signature, types, source digests and 1 record(s)\n")


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda s: s["predicate"]["records"].clear(), "the statement has no records"),
        (lambda s: s.update(predicateType="https://example.org/other/v1"), "predicate type"),
        (lambda s: s.update(_type="https://example.org/Statement"), "statement type"),
        (lambda s: s.update(extra=1), "unknown field: extra"),
        (lambda s: s["predicate"].update(extra=1), "unknown field: predicate.extra"),
        (
            lambda s: s["predicate"]["records"][0].update(approved_by="someone"),
            "unknown field: predicate.records.approved_by",
        ),
        (
            lambda s: s["predicate"]["records"][0]["spans"][0].update(extra=1),
            "unknown field: predicate.records.spans.extra",
        ),
        (lambda s: s["predicate"]["coverage"].update(extra=1), "predicate.coverage.extra"),
    ],
    ids=["no-records", "predicate-type", "statement-type", "statement", "predicate", "record",
         "span", "coverage"],
)  # fmt: skip
def test_the_checker_refuses_what_it_does_not_know(tmp_path: Path, change: Any, said: str) -> None:
    code, text = _checked(tmp_path, change)
    assert code == 1, text
    assert said in text and "Traceback" not in text and "OK" not in text


def test_the_checker_refuses_another_payload_type(tmp_path: Path) -> None:
    code, text = _checked(tmp_path, lambda statement: None, "application/json")
    assert code == 1, text
    assert "payload type" in text and "Traceback" not in text
