"""``lookup_run`` says a run exists only when a tracking server returned it."""

from __future__ import annotations

import socket
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from typing import Any

import pytest

from novafabric.adapters.mlflow import lookup_run, validate_run_id

# Built from two pieces so no scanner reads it as a real credential.
_SECRET = "hunter2" + "-not-real"
_URI = f"http://user:{_SECRET}@tracking.invalid:5000"


class _Client:
    def __init__(self, returned: str | None = None, error: BaseException | None = None):
        self.returned = returned
        self.error = error
        self.calls: list[str] = []

    def get_run(self, run_id: str) -> Any:
        self.calls.append(run_id)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(info=SimpleNamespace(run_id=self.returned or run_id))


class _ApiError(Exception):
    def __init__(self, message: str, error_code: str = "INTERNAL_ERROR"):
        super().__init__(message)
        self.error_code = error_code


def _wrapped(cause: BaseException) -> _ApiError:
    """The shape MLflow gives a transport failure: the cause is only the context."""
    try:
        try:
            raise cause
        except BaseException as exc:
            raise _ApiError(f"API request to {_URI} failed with exception {exc}")
    except _ApiError as error:
        return error


def _http(status: int) -> _ApiError:
    return _ApiError(f"API request to endpoint x failed with error code {status} != 200. {_URI}")


def test_without_a_destination_nothing_is_checked_or_imported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://localhost:5000")
    # A None entry makes any import of the package fail.
    monkeypatch.setitem(sys.modules, "mlflow", None)
    monkeypatch.setitem(sys.modules, "mlflow.tracking", None)

    result = lookup_run("abc123")

    assert (result.status, result.exists) == ("not_checked", None)


def test_a_returned_run_exists() -> None:
    client = _Client()
    result = lookup_run("abc123", client=client)
    assert (result.status, result.exists) == ("found", True)
    assert client.calls == ["abc123"]


def test_the_server_saying_no_such_run_is_the_only_false() -> None:
    client = _Client(error=_ApiError("no run", "RESOURCE_DOES_NOT_EXIST"))
    result = lookup_run("abc123", client=client)
    assert (result.status, result.exists) == ("not_found", False)


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (_http(401), "unauthorized"),
        (_ApiError("x", "UNAUTHENTICATED"), "unauthorized"),
        (_http(403), "forbidden"),
        (_ApiError("x", "PERMISSION_DENIED"), "forbidden"),
        # A 404 for the endpoint (wrong path, proxy) says nothing about the run.
        (_ApiError("x", "ENDPOINT_NOT_FOUND"), "unavailable"),
        (_http(500), "unavailable"),
        (_wrapped(TimeoutError()), "timeout"),
        (_wrapped(ConnectionRefusedError()), "unreachable"),
        (RuntimeError(_URI), "unavailable"),
    ],
)
def test_a_failed_lookup_is_unknown_and_leaks_nothing(
    error: BaseException, status: str, caplog: pytest.LogCaptureFixture
) -> None:
    result = lookup_run("abc123", client=_Client(error=error))

    assert (result.status, result.exists) == (status, None)
    assert _SECRET not in repr(result)
    assert all(_SECRET not in str(vars(record)) for record in caplog.records)


@pytest.fixture
def unresolvable(monkeypatch: pytest.MonkeyPatch) -> str:
    """An address whose host name cannot be resolved; no DNS query is sent."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(socket, "getaddrinfo", refuse)
    return _URI


@pytest.fixture
def silent() -> Iterator[str]:
    """An address that accepts a connection and never answers."""
    with socket.create_server(("127.0.0.1", 0)) as listener:
        yield f"http://127.0.0.1:{listener.getsockname()[1]}"


def _requests_client(uri: str, retries: int) -> Any:
    """``get_run`` over the HTTP library and retry policy that MLflow's client uses.

    MLflow raises its own error ``from`` the library's; ``_wrapped`` has that shape.
    """
    requests = pytest.importorskip("requests")
    retry = pytest.importorskip("urllib3").Retry(total=retries, backoff_factor=0)

    def get_run(run_id: str) -> Any:
        with requests.Session() as session:
            session.trust_env = False
            session.mount("http://", requests.adapters.HTTPAdapter(max_retries=retry))
            try:
                session.get(f"{uri}/api/2.0/mlflow/runs/get", timeout=0.2)
            except requests.RequestException as exc:
                raise _wrapped(exc) from exc
        raise AssertionError("the request was answered")

    return SimpleNamespace(get_run=get_run)


@pytest.mark.parametrize("retries", [0, 1])
def test_a_name_that_does_not_resolve_is_unreachable_not_a_timeout(
    unresolvable: str, retries: int, caplog: pytest.LogCaptureFixture
) -> None:
    result = lookup_run("abc123", client=_requests_client(unresolvable, retries))

    assert (result.status, result.exists) == ("unreachable", None)
    assert all(_SECRET not in str(vars(record)) for record in caplog.records)


@pytest.mark.parametrize("retries", [0, 1])
def test_a_server_that_never_answers_is_a_timeout(silent: str, retries: int) -> None:
    result = lookup_run("abc123", client=_requests_client(silent, retries))

    assert (result.status, result.exists) == ("timeout", None)


def test_a_sqlite_file_that_is_missing_is_not_an_empty_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MLflow would create the file, and then truly have no such run."""
    asked: list[str] = []

    def client(tracking_uri: str) -> _Client:
        asked.append(tracking_uri)
        return _Client(error=_ApiError("no run", "RESOURCE_DOES_NOT_EXIST"))

    tracking = SimpleNamespace(MlflowClient=client)
    monkeypatch.setitem(sys.modules, "mlflow", SimpleNamespace(tracking=tracking))
    monkeypatch.setitem(sys.modules, "mlflow.tracking", tracking)
    store = tmp_path / "mlflow.db"
    uri = f"sqlite:///{store}"

    result = lookup_run("abc123", tracking_uri=uri)
    assert (result.status, result.exists, asked) == ("unavailable", None, [])

    store.touch()
    assert lookup_run("abc123", tracking_uri=uri).status == "not_found"
    assert asked == [uri]


def test_a_different_run_in_the_answer_is_not_the_run() -> None:
    result = lookup_run("abc123", client=_Client(returned="other"))
    assert (result.status, result.exists) == ("identity_mismatch", None)


@pytest.mark.parametrize("run_id", ["", "../../etc", "x" * 10_000])
def test_an_unusable_id_is_never_sent(run_id: str) -> None:
    client = _Client()
    result = lookup_run(run_id, client=client)
    assert (result.status, result.exists) == ("invalid_run_id", None)
    assert client.calls == []


def test_a_missing_package_is_its_own_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "mlflow", None)
    monkeypatch.setitem(sys.modules, "mlflow.tracking", None)
    result = lookup_run("abc123", tracking_uri=_URI)
    assert (result.status, result.exists) == ("client_missing", None)


def test_the_old_function_still_answers_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://localhost:5000")
    assert validate_run_id("abc123") is None


def test_against_a_real_local_mlflow_store(tmp_path: Path) -> None:
    tracking = pytest.importorskip("mlflow.tracking")
    uri = f"sqlite:///{tmp_path / 'mlflow.db'}"
    run = tracking.MlflowClient(tracking_uri=uri).create_run("0")

    assert lookup_run(run.info.run_id, tracking_uri=uri).status == "found"
    assert lookup_run("0" * 32, tracking_uri=uri).status == "not_found"


@pytest.mark.parametrize(
    ("code", "status"), [(401, "unauthorized"), (403, "forbidden"), (404, "unavailable")]
)
def test_real_mlflow_client_http_errors(
    code: int, status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mlflow.tracking")
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server's name
            self.send_response(code)
            self.end_headers()
            self.wfile.write(b"refused")

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        uri = f"http://127.0.0.1:{server.server_address[1]}"
        assert lookup_run("abc123", tracking_uri=uri).status == status
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    ("address", "status"), [("unresolvable", "unreachable"), ("silent", "timeout")]
)
def test_real_mlflow_client_without_an_answer(
    address: str, status: str, request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("mlflow.tracking")
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_MAX_RETRIES", "0")
    monkeypatch.setenv("MLFLOW_HTTP_REQUEST_TIMEOUT", "1")
    uri = request.getfixturevalue(address)

    assert lookup_run("abc123", tracking_uri=uri).status == status
