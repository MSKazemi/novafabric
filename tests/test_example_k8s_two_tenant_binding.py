"""examples/k8s-two-tenant-binding: two tenants' tool calls against a stand-in API server.

The stand-in answers and logs as an API server does, on loopback. It is not Kubernetes: the
real one is only reached by ``scripts/k8s_binding_kind_smoke.sh``. The manifests, the example's
own capture and all its checks are the real ones.
"""

from __future__ import annotations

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
            audit_id = self.headers.get("Audit-ID") or str(uuid.uuid4())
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
    assert (code, text) == (0, "OK: signature, source digests and records\n")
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
