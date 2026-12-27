"""MLflow run lookup (experimental): a run exists only if a server said so.

``mlflow`` is optional and imported only when :func:`lookup_run` is given a
``tracking_uri``. ``MLFLOW_TRACKING_URI`` is not read and nothing here runs
during capture or import, so there is no implicit network access.
"""

from __future__ import annotations

import importlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from novafabric.capture.hooks._fail_open import exception_text

_log = logging.getLogger(__name__)

_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
# MLflow drops the status of a non-JSON error response; it survives only here.
_HTTP_STATUS_RE = re.compile(r"failed with error code (\d{3}) != ")
_TIMEOUT_ERRORS = frozenset(
    {"Timeout", "ConnectTimeout", "ReadTimeout", "ConnectTimeoutError",
     "ReadTimeoutError", "TimeoutError"}
)
_NETWORK_ERRORS = frozenset(
    {"ConnectionError", "NewConnectionError", "NameResolutionError", "gaierror",
     "ConnectionRefusedError", "ConnectionResetError"}
)

RunLookupStatus = Literal[
    "not_checked",
    "found",
    "not_found",
    "invalid_run_id",
    "client_missing",
    "unauthorized",
    "forbidden",
    "timeout",
    "unreachable",
    "unavailable",
    "identity_mismatch",
]


class RunClient(Protocol):
    """The one ``mlflow.tracking.MlflowClient`` method used here."""

    def get_run(self, run_id: str) -> Any: ...


@dataclass(frozen=True)
class RunLookup:
    """The outcome of one lookup. It holds no URI, credential or error text."""

    status: RunLookupStatus

    @property
    def exists(self) -> bool | None:
        """``True``/``False`` only on a server's answer, otherwise ``None``."""
        if self.status == "found":
            return True
        return False if self.status == "not_found" else None


def names_missing_sqlite_file(uri: str) -> bool:
    """Whether *uri* is a SQLite store whose file is absent: MLflow would create it."""
    scheme, _, rest = uri.strip().partition("://")
    if scheme.lower().partition("+")[0] != "sqlite":
        return False
    return not Path(rest.partition("?")[0].removeprefix("/")).is_file()


def reaches_databricks(client: object, tracking_uri: str | None) -> bool:
    """Whether the requests would be Databricks ones, where a redirect cannot be stopped.

    With a *client* its own address counts; *tracking_uri* then only labels a receipt.
    """
    target = tracking_uri if client is None else getattr(client, "tracking_uri", None)
    if not isinstance(target, str):
        return False
    # A Unity Catalog address names its server after ``uc:``.
    address = target[3:] if target.lower().startswith("uc:") else target
    try:
        scheme = urlsplit(address).scheme
    except ValueError:  # malformed: MLflow refuses it
        scheme = ""
    return scheme.startswith("databricks") or address.startswith("databricks")


def validate_run_id(run_id: str) -> bool | None:
    """Whether *run_id* names an MLflow run: always ``None`` (not checked).

    It names no tracking server, so it cannot look anything up. It used to be
    ``True`` whenever ``MLFLOW_TRACKING_URI`` was set, a claim nothing had
    checked. Use :func:`lookup_run` with an explicit destination instead.
    """
    return None


def lookup_run(
    run_id: str,
    *,
    tracking_uri: str | None = None,
    client: RunClient | None = None,
) -> RunLookup:
    """Ask the tracking server named by *client* or *tracking_uri* for *run_id*.

    With neither, the answer is ``not_checked``. A failure is reported in
    ``status``, never raised. A Databricks address is not asked: the answer is
    ``unavailable``. No redirect is followed. Timeouts and retries are MLflow's own settings
    (``MLFLOW_HTTP_REQUEST_TIMEOUT``, ``MLFLOW_HTTP_REQUEST_MAX_RETRIES``).
    """
    if client is None and tracking_uri is None:
        return RunLookup("not_checked")
    if not _ID_RE.fullmatch(run_id):
        return RunLookup("invalid_run_id")
    if reaches_databricks(client, tracking_uri):
        _log.warning("mlflow_run_lookup_refused", extra={"reason": "databricks"})
        return RunLookup("unavailable")
    # Here, not at the top: mlflow_link imports this module.
    from novafabric.interop.mlflow_link import _quiet_mlflow  # noqa: PLC0415

    try:
        if client is None:
            assert tracking_uri is not None
            if names_missing_sqlite_file(tracking_uri):
                # An empty new store would answer "no such run" for a mistyped path.
                return RunLookup("unavailable")
            try:
                tracking = importlib.import_module("mlflow.tracking")
            except ImportError:
                return RunLookup("client_missing")
            client = tracking.MlflowClient(tracking_uri=tracking_uri)
        with _quiet_mlflow(redirects=False):
            returned = client.get_run(run_id).info.run_id
    except Exception as exc:  # noqa: BLE001 — third-party client; classified, not raised
        status = _classify(exc)
        # The exception text can hold the tracking URI with its credentials.
        _log.warning(
            "mlflow_run_lookup_failed",
            extra={"status": status, "error_type": type(exc).__name__},
        )
        return RunLookup(status)
    return RunLookup("found" if returned == run_id else "identity_mismatch")


def _classify(exc: BaseException) -> RunLookupStatus:
    code = getattr(exc, "error_code", None)
    if code == "RESOURCE_DOES_NOT_EXIST":
        return "not_found"
    match = _HTTP_STATUS_RE.search(exception_text(exc))
    http_status = match.group(1) if match else None
    if code == "UNAUTHENTICATED" or http_status == "401":
        return "unauthorized"
    if code == "PERMISSION_DENIED" or http_status == "403":
        return "forbidden"
    names = _error_names(exc)
    if names & _TIMEOUT_ERRORS:
        return "timeout"
    if names & _NETWORK_ERRORS:
        return "unreachable"
    return "unavailable"


def _error_names(exc: BaseException) -> set[str]:
    """Class names of *exc* and the errors it wraps (requests nests urllib3's).

    Own names only: urllib3's ``NewConnectionError`` subclasses its connect
    timeout, so matching base classes would call a refused connection a timeout.
    """
    names: set[str] = set()
    seen: set[int] = set()
    pending: list[object] = [exc]
    while pending and len(seen) < 32:
        item = pending.pop()
        if not isinstance(item, BaseException) or id(item) in seen:
            continue
        seen.add(id(item))
        names.add(type(item).__name__)
        pending += [item.__cause__, item.__context__, getattr(item, "reason", None), *item.args]
    return names
