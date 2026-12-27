"""``publish_run`` and ``link_run`` follow no redirect and refuse a Databricks address."""

from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from interop.test_mlflow_sync import CAPSULE_RUN_ID, EXPERIMENT, FakeClient, _capsule
from novafabric.interop.mlflow_link import (
    TAG_CAPSULE_DIGEST,
    TAG_CAPSULE_RUN_ID,
    MlflowLinkError,
    check_link,
    link_run,
)
from novafabric.interop.mlflow_sync import publish_run

REDIRECTS = "MLFLOW_ALLOW_HTTP_REDIRECTS"
ASYNC = "MLFLOW_ENABLE_ASYNC_LOGGING"
#: How long the first queued batch takes, so the next one is sent after the call is over.
SLOW_S = 1.0
RUN_ID = "a" * 32
TOKEN = "stub-" + "token-value"
TRACE_ID = "tr-" + "b" * 32
CALLS = ("search_runs", "create_run", "set_terminated", "get_run")
ENDPOINTS = {
    "search_runs": "/api/2.0/mlflow/runs/search",
    "create_run": "/api/2.0/mlflow/runs/create",
    "set_terminated": "/api/2.0/mlflow/runs/update",
    "get_run": "/api/2.0/mlflow/runs/get",
    "set_tag": "/api/2.0/mlflow/runs/set-tag",
    "server_info": "/api/3.0/mlflow/server-info",
    "log_batch": "/api/2.0/mlflow/runs/log-batch",
    # ``get_trace`` asks for the trace info first, then for the trace with its spans.
    "trace_info": f"/api/3.0/mlflow/traces/{TRACE_ID}",
    "trace": "/api/3.0/mlflow/traces/get",
}
#: The three calls of a ``link_run`` that writes: call, and earlier hits of it to let pass.
LINK_CALLS = {"read": ("get_run", 0), "write": ("set_tag", 0), "readback": ("get_run", 1)}
#: The calls made after the run exists, whose refusal has to name it.
AFTER_CREATE = ("set_terminated", "get_run")


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    return _capsule(tmp_path)


# ── Without MLflow: what each call is made under, and what a refusal says ─────


class SettingClient(FakeClient):
    """Records the redirect setting MLflow would read in each call."""

    def __init__(self, redirected: str | None = None, code: int = 302) -> None:
        super().__init__()
        self.held: list[tuple[str, str | None]] = []
        self.redirected = redirected
        self.code = code

    def _check(self, method: str) -> None:
        self.held.append((method, os.environ.get(REDIRECTS)))
        if method == self.redirected:
            # The text MLflow gives an answer that is not JSON.
            raise RuntimeError(
                f"API request to endpoint {ENDPOINTS[method]} failed with error code "
                f"{self.code} != 200. Response body: '{TOKEN}'"
            )


@pytest.mark.parametrize("before", [None, "true"])
def test_no_call_of_a_publish_may_follow_a_redirect(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, before: str | None
) -> None:
    monkeypatch.delenv(REDIRECTS, raising=False)
    if before is not None:
        monkeypatch.setenv(REDIRECTS, before)
    client = SettingClient()

    for dry_run in (True, False):
        publish_run(capsule, experiment_id=EXPERIMENT, client=client, dry_run=dry_run)

    assert client.held == [(call, "false") for call in ("search_runs", *CALLS)]
    assert os.environ.get(REDIRECTS) == before


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("call", CALLS)
def test_a_redirected_call_is_an_error_that_says_so(
    capsule: Path, caplog: pytest.LogCaptureFixture, call: str, code: int
) -> None:
    client = SettingClient(redirected=call, code=code)

    with pytest.raises(MlflowLinkError, match=rf"redirect \(HTTP {code}\)") as caught:
        publish_run(capsule, experiment_id=EXPERIMENT, client=client, dry_run=False)

    message = str(caught.value)
    assert "https://" in message
    assert TOKEN not in message and TOKEN not in caplog.text
    assert caught.value.__suppress_context__
    assert (next(iter(client.runs), "no run") in message) is (call in AFTER_CREATE)


def test_a_redirect_while_closing_an_earlier_record_is_an_error(capsule: Path) -> None:
    client = SettingClient(redirected="set_terminated")
    with pytest.raises(MlflowLinkError, match="redirect"):
        publish_run(capsule, experiment_id=EXPERIMENT, client=client, dry_run=False)

    [run_id] = client.runs
    with pytest.raises(MlflowLinkError, match=run_id):
        publish_run(capsule, experiment_id=EXPERIMENT, client=client, dry_run=False)


class LinkClient:
    """``get_run`` and ``set_tag``, recording the redirect setting each is made under."""

    def __init__(self, redirected: str | None = None, code: int = 302) -> None:
        self.tags: dict[str, str] = {}
        self.held: list[tuple[str, str | None]] = []
        self.call, self.skip = LINK_CALLS[redirected] if redirected else ("", 0)
        self.code = code

    def _made(self, method: str) -> None:
        self.held.append((method, os.environ.get(REDIRECTS)))
        if method != self.call:
            return
        if self.skip:
            self.skip -= 1
            return
        raise RuntimeError(
            f"API request to endpoint {ENDPOINTS[method]} failed with error code "
            f"{self.code} != 200. Response body: '{TOKEN}'"
        )

    def get_run(self, run_id: str) -> Any:
        self._made("get_run")
        return SimpleNamespace(
            data=SimpleNamespace(tags=dict(self.tags)),
            info=SimpleNamespace(status="FINISHED", lifecycle_stage="active"),
        )

    def set_tag(self, run_id: str, key: str, value: Any) -> None:
        self._made("set_tag")
        self.tags[key] = value


@pytest.mark.parametrize("before", [None, "true"])
def test_no_call_of_a_link_or_its_check_may_follow_a_redirect(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, before: str | None
) -> None:
    monkeypatch.delenv(REDIRECTS, raising=False)
    if before is not None:
        monkeypatch.setenv(REDIRECTS, before)
    client = LinkClient()

    link_run(capsule, RUN_ID, client=client)
    receipt = link_run(capsule, RUN_ID, client=client, dry_run=False)
    check_link(receipt, capsule, client=client)

    calls = ["get_run", "get_run", "set_tag", "set_tag", "get_run", "get_run"]
    assert client.held == [(call, "false") for call in calls]
    assert os.environ.get(REDIRECTS) == before


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("call", LINK_CALLS)
def test_a_redirected_link_is_an_error_that_says_so(
    capsule: Path, caplog: pytest.LogCaptureFixture, call: str, code: int
) -> None:
    client = LinkClient(redirected=call, code=code)

    with pytest.raises(MlflowLinkError, match=rf"redirect \(HTTP {code}\)") as caught:
        link_run(capsule, RUN_ID, client=client, dry_run=False)

    message = str(caught.value)
    assert TOKEN not in message and TOKEN not in caplog.text
    assert caught.value.__suppress_context__
    assert (TAG_CAPSULE_DIGEST in message) is (call == "readback")


def test_a_redirected_check_reports_the_tags_as_unavailable(capsule: Path) -> None:
    receipt = link_run(capsule, RUN_ID, client=LinkClient(), dry_run=False)

    check = check_link(receipt, capsule, client=LinkClient(redirected="read"))

    assert (check.capsule_matches, check.tag_state) == (True, "unavailable")


@pytest.mark.parametrize("before", [None, "true"])
def test_every_write_is_sent_before_the_redirect_setting_is_put_back(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, before: str | None
) -> None:
    monkeypatch.delenv(ASYNC, raising=False)
    if before is not None:
        monkeypatch.setenv(ASYNC, before)
    held: list[str | None] = []

    class Linking(LinkClient):
        def set_tag(self, run_id: str, key: str, value: Any) -> None:
            held.append(os.environ.get(ASYNC))
            super().set_tag(run_id, key, value)

    class Publishing(FakeClient):
        def _check(self, method: str) -> None:
            held.append(os.environ.get(ASYNC))

    receipt = link_run(capsule, RUN_ID, client=Linking(), dry_run=False)
    check_link(receipt, capsule, client=Linking())
    publish_run(capsule, experiment_id=EXPERIMENT, client=Publishing(), dry_run=False)

    assert held and set(held) == {"false"}
    assert os.environ.get(ASYNC) == before


def test_a_check_with_a_databricks_client_is_refused(capsule: Path) -> None:
    receipt = link_run(capsule, RUN_ID)
    client = LinkClient()
    client.tracking_uri = "databricks"  # type: ignore[attr-defined]

    with pytest.raises(MlflowLinkError, match="Databricks"):
        check_link(receipt, capsule, client=client)

    assert client.held == []


DATABRICKS = ["databricks", "databricks://profile", "DataBricks://scope:key", "databricks-uc"]


def _publish(capsule: Path, **kwargs: Any) -> Any:
    return publish_run(capsule, experiment_id=EXPERIMENT, **kwargs)


def _link(capsule: Path, **kwargs: Any) -> Any:
    return link_run(capsule, RUN_ID, **kwargs)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("act", [_publish, _link])
@pytest.mark.parametrize("uri", DATABRICKS)
def test_a_databricks_address_is_refused_before_a_client_is_made(
    capsule: Path, monkeypatch: pytest.MonkeyPatch, uri: str, act: Any, dry_run: bool
) -> None:
    built: list[str] = []
    monkeypatch.setitem(
        sys.modules,
        "mlflow.tracking",
        SimpleNamespace(MlflowClient=lambda tracking_uri: built.append(tracking_uri)),
    )

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, tracking_uri=uri, dry_run=dry_run)

    assert built == []


@pytest.mark.parametrize("act", [_publish, _link])
def test_a_client_made_for_databricks_is_refused(capsule: Path, act: Any) -> None:
    client = SettingClient()
    client.tracking_uri = "databricks://profile"  # type: ignore[attr-defined]

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, client=client, dry_run=False)

    assert client.held == []


def test_a_client_of_another_server_may_be_labelled_as_databricks(capsule: Path) -> None:
    # With a client, the tracking_uri only names the source in the receipt.
    receipt = _link(capsule, client=LinkClient(), tracking_uri="databricks://profile")

    assert (receipt.status, receipt.mlflow_source) == ("dry_run", "databricks")


# ── With MLflow: a stub server that answers 3xx, and the target it points at ──


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.requests: list[tuple[str, str, str, bytes]] = []
        self.redirect: str | None = None
        #: Hits of the redirected path that are still answered normally.
        self.skip = 0
        self.location = ""
        self.code = 307
        self.body = b""
        self.batches = 0
        self.tags: list[dict[str, str]] = []
        self.status = "RUNNING"

    @property
    def uri(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def run(self) -> dict[str, Any]:
        info = {
            "run_id": RUN_ID,
            "run_uuid": RUN_ID,
            "experiment_id": EXPERIMENT,
            "status": self.status,
            "lifecycle_stage": "active",
            "start_time": 0,
        }
        return {"info": info, "data": {"tags": self.tags}}

    def trace(self) -> dict[str, Any]:
        info = {
            "trace_id": TRACE_ID,
            "trace_location": {
                "type": "MLFLOW_EXPERIMENT",
                "mlflow_experiment": {"experiment_id": EXPERIMENT},
            },
            "request_time": "1970-01-01T00:00:00Z",
            "state": "OK",
            "tags": {"mlflow.trace.spansLocation": "TRACKING_STORE"},
        }
        return {"trace_info": info, "spans": []}


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def _answer(self, code: int, body: bytes, location: str | None = None) -> None:
        self.send_response(code)
        if location is not None:
            self.send_header("Location", location)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()

    def _serve(self) -> None:
        server = self.server
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        path = urlsplit(self.path).path
        auth = self.headers.get("Authorization", "")
        server.requests.append((self.command, self.path, auth, body))
        if path == ENDPOINTS["log_batch"]:
            server.batches += 1
            if server.batches == 1:
                time.sleep(SLOW_S)
                self._answer(200, b"{}")
                return
        if path == server.redirect:
            if not server.skip:
                self._answer(server.code, server.body, server.location + self.path)
                return
            server.skip -= 1
        if path == ENDPOINTS["search_runs"]:
            found = [server.run()] if server.tags else []
            self._answer(200, json.dumps({"runs": found}).encode())
        elif path == ENDPOINTS["create_run"]:
            server.tags = json.loads(body)["tags"]
            self._answer(200, json.dumps({"run": server.run()}).encode())
        elif path == ENDPOINTS["set_terminated"]:
            server.status = json.loads(body)["status"]
            self._answer(200, json.dumps({"run_info": server.run()["info"]}).encode())
        elif path == ENDPOINTS["get_run"]:
            assert parse_qs(urlsplit(self.path).query)["run_id"] == [RUN_ID]
            self._answer(200, json.dumps({"run": server.run()}).encode())
        elif path == ENDPOINTS["set_tag"]:
            tag = json.loads(body)
            server.tags.append({"key": tag["key"], "value": tag["value"]})
            self._answer(200, b"{}")
        elif path in (ENDPOINTS["trace_info"], ENDPOINTS["trace"]):
            self._answer(200, json.dumps({"trace": server.trace()}).encode())
        elif path == ENDPOINTS["server_info"]:
            self._answer(200, b'{"workspaces_enabled": true}')
        else:
            self._answer(404, b"{}")

    def do_CONNECT(self) -> None:
        server = self.server
        server.requests.append((self.command, self.path, "", b""))
        self._answer(server.code, b"", server.location)


@pytest.fixture
def servers(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[_Server, _Server]]:
    """``(tracking server, redirect target)``, both on the loopback address."""
    for key in (
        REDIRECTS,
        "MLFLOW_WORKSPACE",
        "MLFLOW_TRACKING_USERNAME",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    monkeypatch.setenv("MLFLOW_DISABLE_TELEMETRY", "true")
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    monkeypatch.setenv("MLFLOW_TRACKING_TOKEN", TOKEN)
    started = (_Server(), _Server())
    for server in started:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    started[0].location = started[1].uri
    yield started
    for server in started:
        server.shutdown()
        server.server_close()


def _to_stub(capsule: Path, server: _Server, *, dry_run: bool = False) -> Any:
    return publish_run(
        capsule,
        experiment_id=EXPERIMENT,
        tracking_uri=server.uri,
        dry_run=dry_run,
    )


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("call", CALLS)
def test_a_redirect_target_gets_nothing_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server], call: str, code: int
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    tracking.redirect, tracking.code = ENDPOINTS[call], code

    refused: MlflowLinkError | None = None
    try:
        _to_stub(capsule, tracking)
    except MlflowLinkError as exc:
        refused = exc

    assert target.requests == []
    assert f"redirect (HTTP {code})" in str(refused)
    # The call under test was reached, with the credential, so it is what was refused.
    method, path, auth, _ = tracking.requests[-1]
    assert urlsplit(path).path == ENDPOINTS[call], method
    assert auth == f"Bearer {TOKEN}"
    assert TOKEN not in str(refused)


def test_a_redirected_dry_run_sends_nothing_on_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server]
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    tracking.redirect = ENDPOINTS["search_runs"]

    with pytest.raises(MlflowLinkError, match="redirect"):
        _to_stub(capsule, tracking, dry_run=True)

    assert target.requests == []


def test_a_redirect_with_a_json_body_is_not_followed_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server]
) -> None:
    # MLflow drops the status of such an answer, so only the receipt can report it.
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    tracking.redirect, tracking.body = ENDPOINTS["create_run"], b"{}"

    assert _to_stub(capsule, tracking).status == "write_failed"
    assert target.requests == []


def test_a_publish_without_redirects_works_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server]
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers

    first = _to_stub(capsule, tracking)
    again = _to_stub(capsule, tracking)

    assert (first.status, again.status) == ("published", "already_published")
    assert (first.mlflow_run_id, tracking.status) == (RUN_ID, "FINISHED")
    assert {"key": "novafabric.capsule.run_id", "value": CAPSULE_RUN_ID} in tracking.tags
    assert target.requests == []
    assert REDIRECTS not in os.environ


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("call", LINK_CALLS)
def test_a_link_redirect_target_gets_nothing_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server], call: str, code: int
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    method, tracking.skip = LINK_CALLS[call]
    tracking.redirect, tracking.code = ENDPOINTS[method], code

    refused: MlflowLinkError | None = None
    try:
        link_run(capsule, RUN_ID, tracking_uri=tracking.uri, dry_run=False)
    except MlflowLinkError as exc:
        refused = exc

    assert target.requests == []
    assert f"redirect (HTTP {code})" in str(refused)
    assert urlsplit(tracking.requests[-1][1]).path == ENDPOINTS[method]
    assert TOKEN not in str(refused)


def test_neither_a_netrc_login_nor_the_workspace_reaches_a_target_against_a_real_local_mlflow(
    capsule: Path,
    servers: tuple[_Server, _Server],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    netrc = tmp_path / "netrc"
    netrc.write_text(f"default login someone password {TOKEN}\n", encoding="utf-8")
    netrc.chmod(0o600)
    monkeypatch.setenv("NETRC", str(netrc))
    monkeypatch.delenv("MLFLOW_TRACKING_TOKEN")
    monkeypatch.setenv("MLFLOW_WORKSPACE", "team-a")
    tracking.redirect = ENDPOINTS["get_run"]

    with pytest.raises(MlflowLinkError, match="redirect"):
        link_run(capsule, RUN_ID, tracking_uri=tracking.uri)

    assert target.requests == []


def test_a_redirected_workspace_probe_is_not_followed_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    # MLflow reports this one without the status, so the receipt has to.
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    monkeypatch.setenv("MLFLOW_WORKSPACE", "team-a")
    tracking.redirect = ENDPOINTS["server_info"]

    receipt = link_run(capsule, RUN_ID, tracking_uri=tracking.uri, dry_run=False)

    assert receipt.status == "run_unavailable"
    assert target.requests == []


def test_a_redirected_proxy_tunnel_is_not_followed_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mlflow.tracking")
    proxy, target = servers
    monkeypatch.setenv("https_proxy", proxy.uri)
    proxy.code = 302

    receipt = link_run(capsule, RUN_ID, tracking_uri="https://mlflow.invalid", dry_run=False)

    assert receipt.status == "run_unavailable"
    assert proxy.requests and target.requests == []


@pytest.mark.parametrize("act", [_publish, _link])
def test_a_databricks_address_contacts_nothing_against_a_real_local_mlflow(
    capsule: Path,
    servers: tuple[_Server, _Server],
    monkeypatch: pytest.MonkeyPatch,
    act: Any,
) -> None:
    pytest.importorskip("mlflow.tracking")
    host, target = servers
    monkeypatch.setenv("DATABRICKS_HOST", host.uri)
    monkeypatch.setenv("DATABRICKS_TOKEN", TOKEN)
    host.redirect = ENDPOINTS["create_run"]

    with pytest.raises(MlflowLinkError, match="Databricks"):
        act(capsule, tracking_uri="databricks", dry_run=False)

    assert (host.requests, target.requests) == ([], [])


def test_a_link_without_redirects_works_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server]
) -> None:
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers

    first = link_run(capsule, RUN_ID, tracking_uri=tracking.uri, dry_run=False)
    again = link_run(capsule, RUN_ID, tracking_uri=tracking.uri, dry_run=False)

    assert (first.status, again.status) == ("published", "already_linked")
    assert {tag["key"] for tag in tracking.tags} == {TAG_CAPSULE_DIGEST, TAG_CAPSULE_RUN_ID}
    assert target.requests == []
    assert REDIRECTS not in os.environ


def test_a_link_with_async_logging_queues_nothing_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A queued write would be sent after the call, when redirects are followed again.
    pytest.importorskip("mlflow.tracking")
    tracking, target = servers
    monkeypatch.setenv(ASYNC, "true")
    tracking.redirect, tracking.skip = ENDPOINTS["log_batch"], 0

    receipt = link_run(capsule, RUN_ID, tracking_uri=tracking.uri, dry_run=False)
    time.sleep(3 * SLOW_S)  # long enough for anything queued to have been sent

    assert target.requests == []
    assert receipt.status == "published"
    assert [urlsplit(path).path for _, path, _, _ in tracking.requests].count(
        ENDPOINTS["log_batch"]
    ) == 0
    assert os.environ[ASYNC] == "true"


def test_a_check_with_a_databricks_client_contacts_nothing_against_a_real_local_mlflow(
    capsule: Path, servers: tuple[_Server, _Server], monkeypatch: pytest.MonkeyPatch
) -> None:
    tracking = pytest.importorskip("mlflow.tracking")
    host, target = servers
    monkeypatch.setenv("DATABRICKS_HOST", host.uri)
    monkeypatch.setenv("DATABRICKS_TOKEN", TOKEN)
    host.redirect = ENDPOINTS["get_run"]
    receipt = link_run(capsule, RUN_ID)
    client = tracking.MlflowClient(tracking_uri="databricks")

    with pytest.raises(MlflowLinkError, match="Databricks"):
        check_link(receipt, capsule, client=client)

    assert (host.requests, target.requests) == ([], [])
