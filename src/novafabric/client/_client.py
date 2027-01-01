"""``NovaFabricClient`` — typed, sync httpx client for the ``/v0`` REST API.

ADR-0202 P1 (experimental). Server-mode tooling: local-first core features
need none of this. The client sends no request other than the ones the caller
invokes — nothing at import or construction time, no telemetry.
"""

from __future__ import annotations

import importlib.metadata
import io
import logging
import os
import warnings
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterator, TypeVar
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel

from novafabric._capsule_fs import list_capsule, read_capsule_file
from novafabric._token_env import UnusableTokenError, read_token_env
from novafabric.client._errors import (
    NovaFabricAPIError,
    NovaFabricConfigError,
    NovaFabricTimeout,
    NovaFabricTransportError,
    ServerBusyError,
    error_from_response,
    is_admission_busy,
)
from novafabric.client._models import (
    ApiResult,
    AssetDetail,
    AssetSummary,
    CapsuleDetail,
    CapsuleSummary,
    Page,
    ResponseMeta,
    ScoreSubmission,
    ScoreSubmissionResult,
    ServerHealth,
)
from novafabric.client._retry import (
    POST_BUSY_MAX_ATTEMPTS,
    RetryConfig,
    _sleep,
    busy_delay,
    compute_backoff,
    parse_retry_after,
)

TokenProvider = Callable[[], str]
"""Zero-arg bearer-token provider — the host application owns refresh."""

_ENV_SERVER_URL = "NOVAFABRIC_SERVER_URL"
_ENV_API_KEY = "NOVAFABRIC_API_KEY"
_ENV_TOKEN = "NOVAFABRIC_TOKEN"

_QUOTA_WARNING_HEADER = "X-NovaFabric-Quota-Warning"

_DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)

# Warn-once-per-endpoint registry for Deprecation/Sunset headers (ADR-0188),
# mirroring the TS SDK's process-wide `warnedEndpoints` set.
_warned_endpoints: set[str] = set()

_LOG = logging.getLogger(__name__)


def reset_deprecation_warnings() -> None:
    """Test helper: clear the process-wide deprecation warn-once registry."""
    _warned_endpoints.clear()


def _log_if_unencrypted(base_url: str) -> None:
    """Log a warning when a credential will leave this machine over plain HTTP.

    A log record, not a :mod:`warnings` warning: a caller that turns warnings into
    errors must keep a client that worked before.
    """
    try:
        parts = urlsplit(base_url)
        host = parts.hostname
    except ValueError:
        # Not a URL at all: the first request refuses it, as it did before this check.
        return
    if parts.scheme != "http" or not host:
        return
    from novafabric.replay._child_observer import is_loopback_host  # noqa: PLC0415

    if not is_loopback_host(host):
        _LOG.warning(
            "the credential is sent unencrypted over HTTP to %s; use an https:// URL",
            host,
        )


def _client_version() -> str:
    try:
        return importlib.metadata.version("novafabric")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _meta_from_response(response: httpx.Response) -> ResponseMeta:
    return ResponseMeta(
        status=response.status_code,
        deprecation=response.headers.get("Deprecation"),
        sunset=response.headers.get("Sunset"),
        quota_warning=response.headers.get(_QUOTA_WARNING_HEADER),
        request_id=response.headers.get("X-Request-ID"),
    )


_M = TypeVar("_M", bound=BaseModel)


def _decode(model: type[_M], response: httpx.Response, meta: ResponseMeta) -> _M:
    """Validate a success body; a captive portal or wrong URL is a client error."""
    try:
        return model.model_validate(response.json())
    except ValueError as exc:  # bad JSON, bad encoding, or the wrong shape
        raise NovaFabricAPIError(
            status=meta.status,
            code="invalid_response",
            message=(
                f"HTTP {meta.status} body is not a {model.__name__} "
                "(check that base_url points at a NovaFabric /v0 API)"
            ),
            meta=meta,
        ) from exc


def _next_cursor(page: Page[Any], seen: set[str], meta: ResponseMeta) -> str | None:
    """The cursor to fetch next, or ``None`` at the end.

    A server that hands out a cursor twice would keep an iterator going forever.
    """
    cursor = page.next_cursor
    if not cursor:
        return None
    if cursor in seen:
        raise NovaFabricAPIError(
            status=meta.status,
            code="pagination_loop",
            message="the server repeated a pagination cursor; stopped iterating",
            meta=meta,
        )
    seen.add(cursor)
    return cursor


def _surface_deprecation(endpoint: str, meta: ResponseMeta) -> None:
    if meta.deprecation is None and meta.sunset is None:
        return
    if endpoint in _warned_endpoints:
        return
    _warned_endpoints.add(endpoint)
    parts = [f"NovaFabric: endpoint {endpoint} is deprecated"]
    if meta.deprecation is not None:
        parts.append(f"Deprecation: {meta.deprecation}")
    if meta.sunset is not None:
        parts.append(f"Sunset: {meta.sunset}")
    parts.append("See the API deprecation register (ADR-0188).")
    warnings.warn(" — ".join(parts), DeprecationWarning, stacklevel=4)


def _segment(value: str, name: str) -> str:
    """*value* percent-encoded as exactly one URL path segment.

    ``""``, ``"."`` and ``".."`` cannot be one: they are not encoded, and are
    then collapsed out of the path, so the request reached the collection or the
    API root and its answer read as the record that was asked for.
    """
    if value in ("", ".", ".."):
        raise NovaFabricConfigError(f"{name} {value!r} does not name a record; no request made")
    return quote(value, safe="")


def _zip_directory(directory: Path) -> bytes:
    """Pack *directory* into a deterministic in-memory ZIP.

    Entries are sorted and rooted at the directory name (the server strips one
    leading path component on extract); timestamps are pinned so identical
    trees produce identical bytes.

    Raises:
        CapsuleLinkError: the directory holds a symbolic link. An upload never
            follows one: ``rglob`` + ``read_bytes`` used to send the link's
            target (e.g. ``~/.ssh/id_rsa``) to the server as capsule content.
    """
    listing = list_capsule(directory, operation="a capsule upload")
    # "." has no name and ".." is one the server refuses in a member path.
    root_name = directory.name
    if root_name in ("", ".."):
        root_name = directory.resolve().name
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in listing.files:
            arcname = f"{root_name}/{rel}"
            info = zipfile.ZipInfo(arcname, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            zf.writestr(info, read_capsule_file(listing.root, rel, operation="a capsule upload"))
    return buffer.getvalue()


class NovaFabricClient:
    """Typed, sync client for the NovaFabric ``/v0`` REST API (experimental).

    There is **no default server URL**: pass ``base_url`` (including the
    ``/v0`` prefix, e.g. ``"https://nova.example.com/v0"``) or set
    ``NOVAFABRIC_SERVER_URL``. Credentials travel as a single
    ``Authorization: Bearer`` header: pass ``api_key`` (an ``nvfk_`` key,
    ADR-0193) **or** ``token`` (OIDC access / offline / local token — a string
    or a zero-arg callable), never both.
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        api_key: str | None = None,
        token: str | TokenProvider | None = None,
        timeout: httpx.Timeout | float | None = None,
        retries: RetryConfig | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        resolved_url = base_url if base_url is not None else os.environ.get(_ENV_SERVER_URL)
        if not resolved_url:
            raise NovaFabricConfigError(
                "NovaFabricClient requires a base_url (there is no default server "
                "URL). Pass base_url or set NOVAFABRIC_SERVER_URL. Example: "
                'NovaFabricClient("https://nova.example.com/v0")'
            )
        if api_key is not None and token is not None:
            raise NovaFabricConfigError(
                "api_key and token are mutually exclusive — pass exactly one."
            )
        if api_key is None and token is None:
            # Env credential lookup only when neither argument was given.
            try:
                env_api_key = read_token_env(_ENV_API_KEY, header=True)
                env_token = read_token_env(_ENV_TOKEN, header=True)
            except UnusableTokenError as exc:
                raise NovaFabricConfigError(str(exc)) from None
            if env_api_key and env_token:
                warnings.warn(
                    "Both NOVAFABRIC_API_KEY and NOVAFABRIC_TOKEN are set; "
                    "NOVAFABRIC_API_KEY wins and NOVAFABRIC_TOKEN is ignored.",
                    UserWarning,
                    stacklevel=2,
                )
                env_token = ""
            api_key = env_api_key or None
            if api_key is None:
                token = env_token or None

        self._base_url = resolved_url.rstrip("/")
        self._api_key = api_key
        self._token = token
        if api_key or token:
            _log_if_unencrypted(self._base_url)
        self._retries = retries if retries is not None else RetryConfig()

        if timeout is None:
            resolved_timeout: httpx.Timeout = _DEFAULT_TIMEOUT
        elif isinstance(timeout, httpx.Timeout):
            resolved_timeout = timeout
        else:
            resolved_timeout = httpx.Timeout(timeout)

        # Constructing the pool performs no I/O; no request leaves before a
        # method is invoked (spec acceptance criterion 1).
        self._http = httpx.Client(timeout=resolved_timeout, transport=transport)

    # ------------------------------ server --------------------------------

    def health(self) -> ApiResult[ServerHealth]:
        """``GET <root>/health`` — unauthenticated liveness + server version."""
        root = self._base_url.removesuffix("/v0")
        response, meta = self._send(
            "GET", "/health", "GET /health", absolute_url=f"{root}/health"
        )
        return ApiResult(_decode(ServerHealth, response, meta), meta)

    # ----------------------------- capsules -------------------------------

    def get_capsule(self, run_id: str) -> ApiResult[CapsuleDetail]:
        """``GET /capsules/{run_id}`` — capsule detail by run ID."""
        response, meta = self._send(
            "GET",
            f"/capsules/{_segment(run_id, 'run_id')}",
            "GET /capsules/{run_id}",
        )
        return ApiResult(_decode(CapsuleDetail, response, meta), meta)

    def list_capsules(
        self, *, limit: int | None = None, cursor: str | None = None
    ) -> ApiResult[Page[CapsuleSummary]]:
        """``GET /capsules`` — one page of capsule summaries."""
        response, meta = self._send(
            "GET",
            "/capsules",
            "GET /capsules",
            params={"limit": limit, "cursor": cursor},
        )
        return ApiResult(_decode(Page[CapsuleSummary], response, meta), meta)

    def iter_capsules(self, *, limit: int | None = None) -> Iterator[CapsuleSummary]:
        """Lazily iterate ALL capsules, walking ``next_cursor`` pages.

        Fetches page *n+1* only when iteration exhausts page *n*; never
        buffers more than one page; treats cursors as opaque.

        Raises:
            NovaFabricAPIError: ``code="pagination_loop"`` when the server
                repeats a cursor, after that page's items have been yielded.
        """
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            result = self.list_capsules(limit=limit, cursor=cursor)
            yield from result.data.items
            cursor = _next_cursor(result.data, seen, result.meta)
            if cursor is None:
                return

    def upload_capsule(self, source: Path | bytes) -> ApiResult[CapsuleSummary]:
        """``POST /capsules`` — upload a capsule ZIP (multipart).

        *source* is a directory (packed to a deterministic in-memory ZIP), a
        path to an existing ``.zip`` file, or raw ZIP ``bytes``. The archive is
        held in memory, so a retry sends it again in full.

        Retried only when the server had no room and says no handler saw the
        request.

        Raises:
            ServerBusyError: it stayed that way for every attempt.
        """
        if isinstance(source, bytes):
            payload = source
        elif source.is_dir():
            payload = _zip_directory(source)
        else:
            payload = source.read_bytes()
        response, meta = self._send(
            "POST",
            "/capsules",
            "POST /capsules",
            files={"capsule": ("capsule.zip", payload, "application/zip")},
        )
        return ApiResult(_decode(CapsuleSummary, response, meta), meta)

    # ------------------------------ assets --------------------------------

    def get_asset(self, asset_id: str) -> ApiResult[AssetDetail]:
        """``GET /assets/{id}`` — asset detail by registry UUID."""
        response, meta = self._send(
            "GET",
            f"/assets/{_segment(asset_id, 'asset_id')}",
            "GET /assets/{id}",
        )
        return ApiResult(_decode(AssetDetail, response, meta), meta)

    def list_assets(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        asset_type: str | None = None,
        status: str | None = None,
    ) -> ApiResult[Page[AssetSummary]]:
        """``GET /assets`` — one page of asset summaries."""
        response, meta = self._send(
            "GET",
            "/assets",
            "GET /assets",
            params={
                "limit": limit,
                "cursor": cursor,
                "asset_type": asset_type,
                "status": status,
            },
        )
        return ApiResult(_decode(Page[AssetSummary], response, meta), meta)

    def iter_assets(
        self,
        *,
        limit: int | None = None,
        asset_type: str | None = None,
        status: str | None = None,
    ) -> Iterator[AssetSummary]:
        """Lazily iterate ALL assets matching the filters (see iter_capsules)."""
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            result = self.list_assets(
                limit=limit, cursor=cursor, asset_type=asset_type, status=status
            )
            yield from result.data.items
            cursor = _next_cursor(result.data, seen, result.meta)
            if cursor is None:
                return

    # ------------------------------ scores --------------------------------

    def submit_score(
        self,
        run_id: str,
        score: ScoreSubmission | dict[str, Any],
    ) -> ApiResult[ScoreSubmissionResult | None]:
        """``POST /capsules/{run_id}/scores`` — submit an external score.

        ``201`` ⇒ ``data`` is the stored record; a ``200`` idempotent replay
        ⇒ ``data is None`` (inspect ``meta.status``). A ``200`` whose body is
        neither empty nor a score record raises ``code="invalid_response"``.
        Retried only when the server had no room and says no handler saw the
        request (see :meth:`upload_capsule`).
        """
        body = (
            score.model_dump(exclude_none=True)
            if isinstance(score, ScoreSubmission)
            else score
        )
        response, meta = self._send(
            "POST",
            f"/capsules/{_segment(run_id, 'run_id')}/scores",
            "POST /capsules/{run_id}/scores",
            json_body=body,
        )
        if meta.status == 200 and not response.content:
            return ApiResult(None, meta)
        # A replay is still checked: a sign-in page answers 200 too, and
        # nothing was stored then.
        result = _decode(ScoreSubmissionResult, response, meta)
        return ApiResult(None if meta.status == 200 else result, meta)

    # ----------------------------- lifecycle ------------------------------

    def close(self) -> None:
        """Close the underlying connection pool."""
        self._http.close()

    def __enter__(self) -> NovaFabricClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ----------------------------- internals ------------------------------

    def _auth_header(self) -> str | None:
        if self._api_key is not None:
            return f"Bearer {self._api_key}"
        if self._token is None:
            return None
        raw = self._token() if callable(self._token) else self._token
        return f"Bearer {raw}"

    def _send(
        self,
        method: str,
        path: str,
        endpoint: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        absolute_url: str | None = None,
    ) -> tuple[httpx.Response, ResponseMeta]:
        """Shared request core: auth, bounded retries, deprecation surfacing,
        typed errors on any non-2xx (redirects are not followed).

        Bodies are ``bytes`` or JSON values, never streams, so each attempt
        sends the whole request.
        """
        url = absolute_url if absolute_url is not None else f"{self._base_url}{path}"
        query = {k: v for k, v in (params or {}).items() if v is not None}
        headers = {
            "Accept": "application/json",
            "User-Agent": f"novafabric-python/{_client_version()}",
        }
        auth = self._auth_header()
        if auth is not None:
            headers["Authorization"] = auth

        config = self._retries
        max_attempts = config.max_attempts if method == "GET" else 1
        # A POST is sent again only when the server says no handler saw it.
        busy_attempts = (
            min(config.max_attempts, POST_BUSY_MAX_ATTEMPTS)
            if method == "POST" and 503 in config.retry_statuses
            else 1
        )
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self._http.request(
                    method,
                    url,
                    params=query or None,
                    json=json_body,
                    files=files,
                    headers=headers,
                )
            except httpx.InvalidURL as exc:
                raise NovaFabricConfigError(f"base_url is not a usable URL: {exc}") from exc
            except httpx.RequestError as exc:  # transport, decoding and redirect errors
                # Only connect-phase failures are retryable (the request never
                # reached the server, so a GET retry is always safe).
                connect_phase = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                if connect_phase and attempt < max_attempts:
                    _sleep(compute_backoff(config, attempt - 1))
                    continue
                message = str(exc) or type(exc).__name__
                if isinstance(exc, httpx.TimeoutException):
                    raise NovaFabricTimeout(message, cause=exc) from exc
                raise NovaFabricTransportError(message, cause=exc) from exc

            if response.status_code in config.retry_statuses and attempt < max_attempts:
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                delay = (
                    retry_after
                    if retry_after is not None
                    else compute_backoff(config, attempt - 1)
                )
                _sleep(delay)
                continue

            if is_admission_busy(response) and attempt < busy_attempts:
                retry_after = parse_retry_after(response.headers.get("Retry-After"))
                _sleep(busy_delay(config, attempt - 1, retry_after))
                continue

            meta = _meta_from_response(response)
            _surface_deprecation(endpoint, meta)
            if not response.is_success:
                error = error_from_response(response, meta)
                if isinstance(error, ServerBusyError):
                    error.attempts = attempt
                raise error
            return response, meta
