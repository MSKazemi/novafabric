"""A client's model calls joined to Ray Serve receipts (experimental).

The client side is a real ``nova capture`` of a program that calls a local stand-in server with
the OpenAI SDK and with httpx. The replica side is the Serve adapter with a stand-in for
``ray.serve``.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from novafabric.adapters.ray_serve import capture_request, flush
from novafabric.capture.hooks._url_registry import (
    UrlRegistry,
    UrlRegistryEntry,
    load_url_registry,
)
from novafabric.evidence import ray_serve_join
from novafabric.evidence.ray_serve_join import (
    ServeClientCall,
    ServeJoinReport,
    ServeReceipt,
    join_serve_evidence,
)

PROMPT, ANSWER = "PROMPT-CANARY-8c1", "ANSWER-CANARY-5f2"

#: Sends the calls of ``PLAN``: ``[kind, request id]`` pairs.
CLIENT = f'''
import json, os, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import openai


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        message = {{"role": "assistant", "content": "{ANSWER}"}}
        kind = "application/json"
        if body["model"] == "broken":
            status, out = 500, json.dumps({{"error": {{"message": "x"}}}})
        elif body.get("stream"):
            chunk = {{"id": "c", "object": "chat.completion.chunk", "created": 0, "model": "served",
                      "choices": [{{"index": 0, "delta": message, "finish_reason": "stop"}}]}}
            status, out = 200, f"data: {{json.dumps(chunk)}}\\n\\ndata: [DONE]\\n\\n"
            kind = "text/event-stream"
        else:
            status, out = 200, json.dumps({{
                "id": "c", "object": "chat.completion", "created": 0, "model": "served",
                "choices": [{{"index": 0, "finish_reason": "stop", "message": message}}]}})
        self.send_response(status)
        self.send_header("content-type", kind)
        if self.headers.get("x-request-id"):
            self.send_header("x-request-id", self.headers["x-request-id"])
        self.send_header("content-length", str(len(out.encode())))
        self.end_headers()
        self.wfile.write(out.encode())

    def log_message(self, *args):
        pass


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{{server.server_address[1]}}/v1"
client = openai.OpenAI(base_url=url, api_key="none", max_retries=0)
messages = [{{"role": "user", "content": "{PROMPT}"}}]
for kind, request_id in json.loads(os.environ["PLAN"]):
    headers = {{}} if request_id is None else {{"X-Request-ID": request_id}}
    if kind == "httpx":
        httpx.post(url + "/chat/completions", json={{"model": "m", "messages": messages}},
                   headers=headers, trust_env=False)
        continue
    try:
        reply = client.chat.completions.create(
            model="broken" if kind == "sdk-error" else "m", messages=messages,
            stream=kind == "sdk-stream", extra_headers=headers)
        if kind == "sdk-stream":
            list(reply)
    except openai.InternalServerError:
        pass
server.shutdown()
'''


@pytest.fixture
def client(tmp_path: Path) -> Callable[..., Path]:
    """Capture one client run that sends *plan*; its capsule directory."""
    pytest.importorskip("openai")
    script = tmp_path / "client.py"
    script.write_text(CLIENT)
    home = tmp_path / "client-home"
    home.mkdir()
    # List the stand-in as a model endpoint, so that the transport of an SDK call is seen by
    # the HTTP recorder too and must not become a second record.
    base = load_url_registry()
    entry = UrlRegistryEntry(
        match=r"^http://127\.0\.0\.1:\d+/v1/", match_kind="regex", gen_ai_system="stand-in"
    )
    registry = tmp_path / "registry.yaml"
    registry.write_text(yaml.safe_dump(UrlRegistry(
        schema_version=base.schema_version, patterns=[entry, *base.patterns]
    ).model_dump(exclude_none=True), sort_keys=False))

    def run(*plan: tuple[str, str | None], store: str = "client") -> Path:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVA", "OPENAI"))} | {
            "HOME": str(home), "NOVAFABRIC_HOME": str(home / "nova"), "NOVAFABRIC_SUGGEST": "0",
            "NOVAFABRIC_URL_REGISTRY": str(registry), "PLAN": json.dumps(plan), "NO_PROXY": "127.0.0.1",
        }
        root = tmp_path / store
        before = set(root.glob("*"))
        done = subprocess.run(
            [sys.executable, "-m", "novafabric.cli.main", "capture", "--output-dir", str(root),
             "--", sys.executable, str(script)],
            env=env, cwd=tmp_path, capture_output=True, text=True, timeout=300, check=False,
        )
        assert done.returncode == 0, done.stdout + done.stderr
        (made,) = set(root.glob("*")) - before
        return made

    return run


def _serve(monkeypatch: pytest.MonkeyPatch, replica: str = "r1", app: str = "demo") -> None:
    context = SimpleNamespace(app_name=app, deployment="Chat", replica_tag=replica)
    monkeypatch.setitem(sys.modules, "ray.serve", SimpleNamespace(
        get_replica_context=lambda: context, get_multiplexed_model_id=lambda: ""
    ))


@pytest.fixture
def replica(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Handle one request in a stand-in replica; its receipt goes to ``tmp_path/receipts``."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "replica-home"))

    def handle(request_id: str | None, name: str = "r1", app: str = "demo") -> None:
        _serve(monkeypatch, name, app)

        @capture_request(
            "chat", data_dir=tmp_path / "receipts", request_id=lambda rid: rid
        )
        def answer(rid: str | None) -> str:
            return ANSWER

        answer(request_id)
        assert flush(60)

    return handle


def _dirs(root: Path) -> list[Path]:
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.is_dir() else []


def _join(tmp_path: Path, *clients: Path) -> ServeJoinReport:
    return join_serve_evidence(clients, _dirs(tmp_path / "receipts"))


def _outcomes(report: ServeJoinReport) -> dict[str, str]:
    return {join.request_id: join.outcome for join in report.joins}


def test_sdk_and_http_calls_join_their_receipts_and_each_is_counted_once(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    plan = [("sdk", "a-1"), ("sdk-stream", "a-2"), ("sdk-error", "a-3"), ("httpx", "a-4")]
    capsule = client(*plan)
    for _, request_id in plan:
        replica(request_id)

    report = _join(tmp_path, capsule)

    assert _outcomes(report) == {f"a-{n}": "correlated" for n in (1, 2, 3, 4)}
    # The SDK calls left two records each, the call and its HTTP attempt: each counts once.
    records = (capsule / "model-calls.jsonl").read_text().splitlines()
    assert len(records) == 7
    assert [len(j.client_calls) for j in report.joins] == [1, 1, 1, 1]
    assert report.client_calls_without_receipt == []
    assert report.receipts_without_client_call == []
    # The two sides stay apart: what each recorded, not one merged fact.
    failed = report.joins[2]
    assert (failed.client_calls[0].status, failed.receipts[0].status) == ("error", "success")
    assert failed.receipts[0].replica_id == "r1"
    assert report.basis == "request_id" and report.receipts_are == "samples"
    # Neither text is in the report, whatever the client's capsule holds.
    text = report.model_dump_json()
    assert PROMPT not in text and ANSWER not in text


def test_an_sdk_call_to_a_url_that_is_not_listed_keeps_the_reply_id(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    # Only the SDK hook sees the call: the stand-in is not in the registry.
    (tmp_path / "registry.yaml").write_text(
        yaml.safe_dump(load_url_registry().model_dump(exclude_none=True), sort_keys=False)
    )
    capsule = client(("sdk", "u-1"), ("sdk-stream", "u-2"))
    replica("u-1")
    replica("u-2")

    records = [
        json.loads(line) for line in (capsule / "model-calls.jsonl").read_text().splitlines()
    ]

    assert [r.get("provider_request_id") for r in records] == ["u-1", "u-2"]
    assert _outcomes(_join(tmp_path, capsule)) == {"u-1": "correlated", "u-2": "correlated"}


def test_a_copied_or_forged_id_is_ambiguous_and_nothing_is_picked(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    capsule = client(("sdk", "victim"), ("httpx", "twice"), ("httpx", "twice"))
    replica("victim")
    replica("victim", app="someone-else")  # another tenant's request with the same id
    replica("twice")

    report = _join(tmp_path, capsule)

    assert _outcomes(report) == {"twice": "ambiguous", "victim": "ambiguous"}
    assert sorted(r.app_name or "" for r in report.joins[1].receipts) == ["demo", "someone-else"]


def test_receipts_of_another_tenants_client_are_left_over(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    mine = client(("sdk", "mine"))
    client(("sdk", "theirs"), store="other-tenant")
    replica("mine")
    replica("theirs")

    report = _join(tmp_path, mine)

    assert _outcomes(report) == {"mine": "correlated"}
    assert [r.request_id for r in report.receipts_without_client_call] == ["theirs"]


def test_a_stream_that_the_replica_saw_cancelled_keeps_both_statuses(
    client: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    replica: Callable[..., None],
) -> None:
    capsule = client(("sdk-stream", "cut"))
    _serve(monkeypatch)

    @capture_request("chat", data_dir=tmp_path / "receipts", request_id=lambda: "cut")
    async def answer() -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(answer())
    assert flush(60)

    (join,) = _join(tmp_path, capsule).joins

    assert (join.outcome, join.client_calls[0].status, join.receipts[0].status) == (
        "correlated", "success", "partial"
    )


def test_during_a_rollout_each_call_joins_the_replica_that_ran_it(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    capsule = client(("sdk", "before"), ("sdk", "after"), ("sdk", "retried"))
    replica("before", name="old")
    replica("retried", name="old")
    replica("after", name="new")
    replica("retried", name="new")

    report = _join(tmp_path, capsule)

    seen = {j.request_id: sorted(r.replica_id or "" for r in j.receipts) for j in report.joins}
    assert seen == {"after": ["new"], "before": ["old"], "retried": ["new", "old"]}
    assert _outcomes(report)["retried"] == "ambiguous"


def test_what_is_missing_on_either_side_is_listed_and_not_guessed(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    capsule = client(("sdk", "dropped"), ("sdk", None))
    replica(None)

    report = _join(tmp_path, capsule)

    assert report.joins == []
    assert sorted(str(c.request_id) for c in report.client_calls_without_receipt) == [
        "None", "dropped"
    ]
    assert [r.request_id for r in report.receipts_without_client_call] == [None]


def test_neither_side_can_stand_in_for_the_other(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    capsule = client(("sdk", "x"))
    replica("x")
    (receipt,) = _dirs(tmp_path / "receipts")

    swapped = join_serve_evidence([receipt], [capsule])

    assert swapped.joins == []
    assert sorted(r.reason for r in swapped.rejected) == [
        "not_a_client_capsule", "not_a_serve_receipt"
    ]


def test_an_altered_or_repeated_delivery_is_not_counted(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    capsule = client(("sdk", "x"))
    replica("x")
    altered = tmp_path / "altered" / capsule.name
    shutil.copytree(capsule, altered)
    calls = altered / "model-calls.jsonl"
    calls.write_text(calls.read_text().replace('"x"', '"y"'))

    twice = _join(tmp_path, capsule, capsule)
    changed = _join(tmp_path, altered)

    assert (_outcomes(twice), twice.duplicate_deliveries) == ({"x": "correlated"}, 1)
    assert changed.joins == []
    assert [r.reason for r in changed.rejected] == ["damaged_copy"]


def test_receipts_keep_declared_model_identity_apart_and_claim_no_verified_weights(
    client: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = client(("sdk", "d-1"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "replica-home"))
    digest = "sha256:" + "0a" * 32
    # An ingress deployment and the model deployment behind it, both told the same id.
    for deployment, revision in (("Router", None), ("Model", "org/model@9f3c1e2")):
        context = SimpleNamespace(app_name="demo", deployment=deployment, replica_tag="r1")
        monkeypatch.setitem(sys.modules, "ray.serve", SimpleNamespace(
            get_replica_context=lambda context=context: context,
            get_multiplexed_model_id=lambda: "picked-by-caller",
        ))

        @capture_request(
            "chat", data_dir=tmp_path / "receipts", request_id=lambda: "d-1",
            model_revision=revision, image_digest=digest if revision else None,
        )
        def answer() -> None:
            return None

        answer()
        assert flush(60)

    report = _join(tmp_path, capsule)

    (join,) = report.joins
    # Two receipts carry the id: both are listed, by deployment, and neither is picked.
    assert join.outcome == "ambiguous"
    by_name = {r.deployment: r for r in join.receipts}
    assert by_name["Router"].configured_model_revision is None
    model = by_name["Model"]
    assert (model.configured_model_revision, model.declared_image_digest) == (
        "org/model@9f3c1e2", digest
    )
    assert model.multiplexed_model_id == "picked-by-caller"
    (call,) = join.client_calls
    assert (call.requested_model, call.answered_model) == ("m", "served")
    assert report.weights == "not_verified"


def test_every_recorded_fact_has_a_source_class(
    client: Callable[..., Path], replica: Callable[..., None], tmp_path: Path
) -> None:
    capsule = client(("sdk", "s-1"))
    replica("s-1")

    report = _join(tmp_path, capsule)

    fields = {f"client_call.{name}" for name in ServeClientCall.model_fields}
    fields |= {f"receipt.{name}" for name in ServeReceipt.model_fields}
    # A seal and a signer are what this report's reader found, not what either side recorded.
    fields -= {f"{side}.{name}" for side in ("client_call", "receipt") for name in ("seal", "signer")}
    assert set(report.source_trust) == fields
    assert report.source_trust["receipt.deployment"] == "ray_reported"
    assert report.source_trust["receipt.request_id"] == "client_asserted"
    assert report.source_trust["receipt.declared_image_digest"] == "user_code_asserted"
    assert report.source_trust["receipt.model_files_digest"] == "observed"
    assert report.source_trust["client_call.answered_model"] == "server_asserted"


def test_a_digest_of_model_files_is_listed_and_still_says_nothing_of_the_weights(
    client: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = client(("sdk", "m-1"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "replica-home"))
    _serve(monkeypatch)
    weights = tmp_path / "weights.bin"
    weights.write_bytes(b"w")

    @capture_request(
        "chat", data_dir=tmp_path / "receipts", request_id=lambda: "m-1", model_files=weights
    )
    def answer() -> None:
        return None

    answer()
    assert flush(60)

    report = _join(tmp_path, capsule)

    (receipt,) = report.joins[0].receipts
    assert receipt.model_files_digest == f"sha256:{hashlib.sha256(b'w').hexdigest()}"
    assert report.weights == "not_verified"


def test_model_calls_over_the_size_limit_reject_the_client_capsule(
    client: Callable[..., Path],
    replica: Callable[..., None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    capsule = client(("sdk", "x"))
    replica("x")
    size = (capsule / "model-calls.jsonl").stat().st_size
    monkeypatch.setattr(ray_serve_join, "_MAX_CALLS_BYTES", size - 1)

    report = _join(tmp_path, capsule)

    assert report.joins == []
    assert [r.reason for r in report.rejected] == ["unreadable"]


def _handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request_id: str,
    deployment: str, role: str | None, app: str = "demo",
) -> None:
    """One request handled by *deployment* of *app*, which declares *role*."""
    context = SimpleNamespace(app_name=app, deployment=deployment, replica_tag="r1")
    monkeypatch.setitem(sys.modules, "ray.serve", SimpleNamespace(
        get_replica_context=lambda: context, get_multiplexed_model_id=lambda: ""
    ))

    @capture_request(
        "chat", data_dir=tmp_path / "receipts", request_id=lambda: request_id, role=role
    )
    def answer() -> None:
        return None

    answer()
    assert flush(60)


def test_one_receipt_of_each_declared_role_is_linked_to_the_call(
    client: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = client(("sdk", "r-1"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "replica-home"))
    _handle(tmp_path, monkeypatch, "r-1", "Router", "ingress")
    _handle(tmp_path, monkeypatch, "r-1", "Model", "model")

    (join,) = _join(tmp_path, capsule).joins

    assert join.outcome == "correlated"
    assert {r.declared_role: r.deployment for r in join.receipts} == {
        "ingress": "Router", "model": "Model"
    }


@pytest.mark.parametrize(
    "handlers",
    [
        [("Router", "ingress"), ("Model", None)],
        [("Draft", "model"), ("Verify", "model")],
        [("Router", "ingress"), ("Model", "model"), ("Router", "ingress")],
        [("Router", "ingress"), ("Model", "model", "another-app")],
    ],
    ids=["one-undeclared", "two-models", "handled-twice", "two-apps"],
)
def test_receipts_the_roles_cannot_tell_apart_stay_ambiguous(
    client: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    handlers: list[tuple[str, ...]],
) -> None:
    capsule = client(("sdk", "r-2"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "replica-home"))
    for deployment, role, *app in handlers:
        _handle(tmp_path, monkeypatch, "r-2", deployment, role, *app)

    assert _outcomes(_join(tmp_path, capsule)) == {"r-2": "ambiguous"}


def test_declared_roles_do_not_link_two_client_calls(
    client: Callable[..., Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = client(("httpx", "r-3"), ("httpx", "r-3"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "replica-home"))
    _handle(tmp_path, monkeypatch, "r-3", "Router", "ingress")
    _handle(tmp_path, monkeypatch, "r-3", "Model", "model")

    assert _outcomes(_join(tmp_path, capsule)) == {"r-3": "ambiguous"}
