# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Read-only import of one Langfuse trace's observations (experimental).

:func:`read_observations` sends ``GET /api/public/v2/observations`` requests for one
trace, within :class:`ReadLimits`, and :func:`map_observations` hands what it read to
the OTLP importer (:mod:`novafabric.otel.genai_ingest`), which builds the records.
Nothing else calls either function and no environment variable names a server.

Only call metadata is asked for (:data:`_FIELDS`) and only the fields of
:class:`LangfuseObservation` are read from a reply, so inputs, outputs, status
messages, metadata and user or session ids never reach a capsule.

The result is what the server said when it was asked. Langfuse can still be
receiving a trace, so a read that reached the end of the pages is not proof that the
trace is whole.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import math
import socket
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Final, NoReturn

import httpx

from novafabric.otel.content_gate import bound_name
from novafabric.otel.genai_ingest import GenAIIngestResult, ingest_otlp_json

_PATH: Final = "/api/public/v2/observations"
#: The field groups asked for. ``io`` and ``metadata`` hold content and are not.
_FIELDS: Final = "core,basic,model,usage"
#: The largest page the API accepts.
MAX_PAGE_SIZE: Final = 1000
_MAX_CURSOR_CHARS: Final = 4096
_MAX_ID_CHARS: Final = 512

#: Addresses a self-hosted server may have when the caller allows private ones.
_PRIVATE_NETWORKS: Final = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "fc00::/7")
)
#: Cloud metadata and platform services inside otherwise usable ranges.
_METADATA_ADDRESSES: Final = frozenset(
    ipaddress.ip_address(a) for a in ("100.100.100.200", "168.63.129.16", "fd00:ec2::254")
)
_NAT64: Final = ipaddress.ip_network("64:ff9b::/96")

#: Observation type → ``gen_ai.operation.name``. Other types say nothing the
#: importer records, so their spans are only counted.
_OPERATIONS: Final = {
    "GENERATION": "chat",
    "EMBEDDING": "embeddings",
    "TOOL": "execute_tool",
    "AGENT": "invoke_agent",
}
#: Levels that do not say the operation failed.
_NOT_FAILED: Final = frozenset({"DEBUG", "DEFAULT", "WARNING"})
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=timezone.utc)


class LangfuseImportError(Exception):
    """A read or mapping that was refused or failed.

    ``code`` is one of a fixed set. The message never holds a key, a reply body or
    anything else the server sent.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass(frozen=True)
class ReadLimits:
    """Bounds of one read. Reaching one returns what was read, marked incomplete."""

    max_pages: int = 100
    page_size: int = 100
    max_observations: int = 10_000
    #: Reply bytes, all pages together.
    max_bytes: int = 16 * 1024 * 1024
    #: Checked before each request and as reply bytes arrive.
    max_seconds: float = 60.0
    #: For each network step of a request.
    request_timeout_s: float = 10.0

    def __post_init__(self) -> None:
        for name in ("max_pages", "page_size", "max_observations", "max_bytes"):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.page_size > MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be at most {MAX_PAGE_SIZE}")
        for name in ("max_seconds", "request_timeout_s"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} must be a positive number")


@dataclass(frozen=True)
class LangfuseObservation:
    """The call metadata of one observation; nothing else of a reply is kept."""

    observation_id: str
    parent_id: str | None
    kind: str
    name: str | None
    level: str | None
    start_time: str | None
    end_time: str | None
    model: str | None
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class ObservationRead:
    """What one read of one trace returned."""

    trace_id: str
    project_id: str | None
    observations: tuple[LangfuseObservation, ...]
    pages: int
    #: Observations the server sent twice, identical in every kept field.
    duplicates: int
    #: Fixed codes for why this may not be all the server holds; empty when the
    #: server ended the pages and repeated nothing differently.
    incomplete: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return not self.incomplete


# ── where the request may go ─────────────────────────────────────────────────


def _unsafe_url(message: str) -> LangfuseImportError:
    return LangfuseImportError("unsafe_url", message)


def _is_loopback_name(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _check_base_url(base_url: str) -> httpx.URL:
    # One parser for the checks and the request, so they cannot disagree on the host.
    try:
        url = httpx.URL(base_url)
    except (httpx.InvalidURL, TypeError):
        raise _unsafe_url("the base URL is not a valid URL") from None
    if url.scheme not in ("http", "https") or not url.host:
        raise _unsafe_url("the base URL must be an http or https URL with a host")
    if url.userinfo or url.query or url.fragment:
        raise _unsafe_url("the base URL must not hold credentials, a query or a fragment")
    if url.scheme == "http" and not _is_loopback_name(url.host):
        raise _unsafe_url("the base URL must use https unless it is on this machine")
    return url


def _address_allowed(address: str, *, loopback: bool, allow_private: bool) -> bool:
    ip = ipaddress.ip_address(address)
    # An IPv6 form that carries an IPv4 address is judged as that address.
    if isinstance(ip, ipaddress.IPv6Address):
        carried = ip.ipv4_mapped or ip.sixtofour
        if carried is None and ip in _NAT64:
            carried = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        ip = carried or ip
    if loopback:
        return ip.is_loopback
    if ip in _METADATA_ADDRESSES:
        return False
    if ip.is_global and not (ip.is_multicast or ip.is_reserved):
        return True
    return allow_private and any(ip in network for network in _PRIVATE_NETWORKS)


def _checked_addresses(url: httpx.URL, *, allow_private: bool) -> tuple[str, ...]:
    """The addresses of *url*'s host, resolved once; refused if any is not allowed."""
    host = url.raw_host.decode("ascii")  # the name Host and SNI will carry
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, url.port, type=socket.SOCK_STREAM)
        except (OSError, UnicodeError) as exc:
            raise LangfuseImportError("unsafe_host", "the host does not resolve") from exc
        addresses = list(dict.fromkeys(str(info[4][0]) for info in infos))
    loopback = _is_loopback_name(host)
    if not addresses or not all(
        _address_allowed(a, loopback=loopback, allow_private=allow_private) for a in addresses
    ):
        raise LangfuseImportError("unsafe_host", "the host resolves to a refused address")
    return tuple(addresses)


# ── reading ──────────────────────────────────────────────────────────────────


class _LimitReached(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _fetch(
    client: httpx.Client,
    url: httpx.URL,
    addresses: tuple[str, ...],
    params: dict[str, str],
    authorization: str,
    *,
    max_bytes: int,
    deadline: float,
    timeout_s: float,
) -> bytes:
    """One page. Connects only to a checked address, under the original host name."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _LimitReached("langfuse_time_limit")
    headers = {
        "Authorization": authorization,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Host": url.netloc.decode("ascii"),
    }
    extensions = (
        {"sni_hostname": url.raw_host.decode("ascii")} if url.scheme == "https" else {}
    )
    last_error: httpx.HTTPError | None = None
    for address in addresses:
        request = client.build_request(
            "GET",
            url.copy_with(host=address),
            params=params,
            headers=headers,
            extensions=extensions,
            timeout=min(timeout_s, remaining),
        )
        try:
            response = client.send(request, stream=True)
        except httpx.ConnectError as exc:
            last_error = exc
            continue
        try:
            return _read_body(response, max_bytes=max_bytes, deadline=deadline)
        finally:
            response.close()
    assert last_error is not None  # addresses is never empty
    raise last_error


def _read_body(response: httpx.Response, *, max_bytes: int, deadline: float) -> bytes:
    status = response.status_code
    if status != 200:
        code = {
            401: "auth_refused",
            403: "auth_refused",
            404: "not_found",
            429: "rate_limited",
        }.get(status, "http_status")
        raise LangfuseImportError(code, f"the server answered {status}")
    # Identity was asked for. Anything else could expand past the byte limit.
    if response.headers.get("content-encoding", "identity").lower() != "identity":
        raise LangfuseImportError("invalid_response", "the reply is encoded")
    body = bytearray()
    for chunk in response.iter_bytes():
        if time.monotonic() >= deadline:
            raise _LimitReached("langfuse_time_limit")
        body += chunk
        if len(body) > max_bytes:
            raise _LimitReached("langfuse_byte_limit")
    return bytes(body)


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not JSON")


def _invalid(message: str) -> LangfuseImportError:
    return LangfuseImportError("invalid_response", message)


def _parse_page(body: bytes) -> tuple[list[Any], str | None]:
    """``(items, next cursor)``; the cursor is ``None`` on the last page."""
    try:
        payload = json.loads(body, parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise _invalid("the reply is not JSON") from None
    if not isinstance(payload, dict):
        raise _invalid("the reply is not an object")
    items, meta = payload.get("data"), payload.get("meta")
    if not isinstance(items, list) or not isinstance(meta, dict):
        raise _invalid("the reply has no 'data' array and 'meta' object")
    cursor = meta.get("cursor")
    usable = isinstance(cursor, str) and 0 < len(cursor) <= _MAX_CURSOR_CHARS
    if cursor is not None and not usable:
        raise _invalid("'meta.cursor' is not a usable string")
    return items, cursor


def _is_id(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= _MAX_ID_CHARS


def _text(value: Any) -> str | None:
    return bound_name(value) if isinstance(value, str) and value else None


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value < 2**63 else None


def _observation(item: Any, trace_id: str) -> tuple[LangfuseObservation, str]:
    """One checked observation and the project it says it belongs to."""
    if not isinstance(item, dict) or not _is_id(item.get("id")):
        raise _invalid("an observation has no usable id")
    if item.get("traceId") != trace_id:
        raise LangfuseImportError("trace_mismatch", "an observation of another trace was sent")
    project, kind, parent = item.get("projectId"), item.get("type"), item.get("parentObservationId")
    if not isinstance(project, str) or not _is_id(project):
        raise _invalid("an observation has no usable projectId")
    if not isinstance(kind, str) or not _is_id(kind):
        raise _invalid("an observation has no usable type")
    if parent is not None and not _is_id(parent):
        raise _invalid("an observation has an unusable parentObservationId")
    usage = item.get("usageDetails")
    usage = usage if isinstance(usage, dict) else {}
    observation = LangfuseObservation(
        observation_id=item["id"],
        parent_id=parent,
        kind=kind,
        name=_text(item.get("name")),
        level=_text(item.get("level")),
        start_time=_text(item.get("startTime")),
        end_time=_text(item.get("endTime")),
        model=_text(item.get("model")),
        input_tokens=_count(usage.get("input")),
        output_tokens=_count(usage.get("output")),
    )
    return observation, project


def read_observations(
    base_url: str,
    *,
    public_key: str,
    secret_key: str,
    trace_id: str,
    project_id: str | None = None,
    limits: ReadLimits | None = None,
    allow_private_host: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> ObservationRead:
    """Read the observations of one trace. Sends ``GET`` requests only.

    *base_url* is the Langfuse server, with any base path. It must be ``https``
    unless it is this machine, and its host must resolve to public addresses;
    *allow_private_host* also accepts private network addresses, for a
    self-hosted server. The keys are sent as HTTP Basic authentication to that
    host only: redirects, proxy variables and ``.netrc`` are not used.

    *project_id*, when given, is the only project an observation may belong to;
    without it they must all name the same one. *transport* is for tests.

    Pages are followed until the reply holds no cursor, including empty ones.
    Reaching a limit, or a cursor seen before, returns the observations read so
    far with :attr:`ObservationRead.incomplete` saying why.

    Raises:
        LangfuseImportError: an unsafe URL or host, a failed request, or a reply
            that is malformed or about another trace or project. Nothing is
            returned then, even if earlier pages were read.
        ValueError: *trace_id* is empty or longer than 512 characters.
    """
    if not _is_id(trace_id):
        raise ValueError("trace_id must be 1 to 512 characters")
    limits = limits or ReadLimits()
    base = _check_base_url(base_url)
    addresses = _checked_addresses(base, allow_private=allow_private_host)
    url = base.copy_with(path=base.path.rstrip("/") + _PATH)
    token = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode("ascii")

    found: dict[str, LangfuseObservation] = {}
    cursors: set[str] = set()
    cursor: str | None = None
    project = project_id
    pages = duplicates = total_bytes = 0
    conflicting = False
    stopped: str | None = None
    deadline = time.monotonic() + limits.max_seconds

    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False) as client:
        while stopped is None:
            params = {"traceId": trace_id, "fields": _FIELDS, "limit": str(limits.page_size)}
            if cursor is not None:
                params["cursor"] = cursor
            try:
                body = _fetch(
                    client,
                    url,
                    addresses,
                    params,
                    f"Basic {token}",
                    max_bytes=limits.max_bytes - total_bytes,
                    deadline=deadline,
                    timeout_s=limits.request_timeout_s,
                )
            except _LimitReached as reached:
                stopped = reached.reason
                break
            except httpx.TimeoutException:
                if time.monotonic() >= deadline:
                    stopped = "langfuse_time_limit"
                    break
                raise LangfuseImportError("transport_error", "the request timed out") from None
            except (httpx.HTTPError, httpx.InvalidURL) as exc:
                raise LangfuseImportError(
                    "transport_error", f"the request failed ({type(exc).__name__})"
                ) from None
            total_bytes += len(body)
            items, cursor = _parse_page(body)
            pages += 1
            for item in items:
                observation, owner = _observation(item, trace_id)
                project = project if project is not None else owner
                if owner != project:
                    raise LangfuseImportError(
                        "project_mismatch", "an observation of another project was sent"
                    )
                previous = found.get(observation.observation_id)
                if previous == observation:
                    duplicates += 1
                elif previous is not None:
                    conflicting = True  # the first is kept
                elif len(found) < limits.max_observations:
                    found[observation.observation_id] = observation
                else:
                    stopped = "langfuse_item_limit"
            if stopped is not None or cursor is None:
                break
            if cursor in cursors:
                stopped = "langfuse_cursor_repeated"
            elif len(found) >= limits.max_observations:
                stopped = "langfuse_item_limit"
            elif pages >= limits.max_pages:
                stopped = "langfuse_page_limit"
            cursors.add(cursor)

    incomplete = ["langfuse_conflicting_duplicate"] if conflicting else []
    if stopped is not None:
        incomplete.append(stopped)
    return ObservationRead(
        trace_id=trace_id,
        project_id=project,
        observations=tuple(found.values()),
        pages=pages,
        duplicates=duplicates,
        incomplete=tuple(incomplete),
    )


# ── into the OTLP importer ───────────────────────────────────────────────────


def _unix_nanos(value: str | None) -> int | None:
    """An ISO 8601 time with an offset as Unix nanoseconds; ``None`` otherwise."""
    if value is None:
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    if moment.tzinfo is None:
        return None
    return (moment - _EPOCH) // timedelta(microseconds=1) * 1000


def _span(observation: LangfuseObservation, trace_id: str) -> dict[str, Any]:
    attributes: dict[str, str | int] = {}
    operation = _OPERATIONS.get(observation.kind)
    if operation is not None:
        attributes["gen_ai.operation.name"] = operation
    if operation in ("chat", "embeddings"):
        if observation.model is not None:
            attributes["gen_ai.request.model"] = observation.model
        if observation.input_tokens is not None:
            attributes["gen_ai.usage.input_tokens"] = observation.input_tokens
        if observation.output_tokens is not None:
            attributes["gen_ai.usage.output_tokens"] = observation.output_tokens
    elif operation == "execute_tool" and observation.name is not None:
        attributes["gen_ai.tool.name"] = observation.name
    elif operation == "invoke_agent" and observation.name is not None:
        attributes["gen_ai.agent.name"] = observation.name
    elif observation.kind == "GUARDRAIL":
        # Langfuse states no verdict, so the importer records it as unknown.
        attributes["openinference.span.kind"] = "GUARDRAIL"

    span: dict[str, Any] = {
        "traceId": trace_id,
        "spanId": observation.observation_id,
        "name": observation.name or observation.kind,
        "attributes": [
            {
                "key": key,
                "value": {"intValue": str(value)}
                if isinstance(value, int)
                else {"stringValue": value},
            }
            for key, value in attributes.items()
        ],
    }
    if observation.parent_id is not None:
        span["parentSpanId"] = observation.parent_id
    start = _unix_nanos(observation.start_time)
    end = _unix_nanos(observation.end_time)
    if observation.kind == "EVENT" and observation.end_time is None:
        end = start  # an event is a point in time and never has an end
    if start is not None:
        span["startTimeUnixNano"] = str(start)
    if end is not None:
        span["endTimeUnixNano"] = str(end)
    if observation.level == "ERROR":
        span["status"] = {"code": 2}
    elif observation.level not in _NOT_FAILED:
        # Not a status code OTLP defines: the importer reads the outcome as unknown.
        span["status"] = {"code": "LANGFUSE_LEVEL_UNKNOWN"}
    return span


def to_otlp_json(read: ObservationRead) -> dict[str, Any]:
    """The read as the OTLP/JSON shape the importer takes. No network.

    Trace and span ids are Langfuse's own strings, which need not be valid OTLP
    ids: this is input for the importer, not something to send to a collector.
    """
    spans = [_span(observation, read.trace_id) for observation in read.observations]
    return {"resourceSpans": [{"scopeSpans": [{"spans": spans}]}]}


def map_observations(
    read: ObservationRead, *, digest_key: bytes | None = None
) -> GenAIIngestResult:
    """Map a read to capsule records with the OTLP importer.

    Why the read was incomplete is added to the result's ``status_reasons``, so a
    capsule written from it (``write_ingest_capsule_finalized``) is ``partial``.
    *digest_key* is passed to :func:`ingest_otlp_json`.

    Raises:
        LangfuseImportError: the read holds no observation (``no_observations``).
    """
    if not read.observations:
        raise LangfuseImportError("no_observations", "there is nothing to import")
    result = ingest_otlp_json(to_otlp_json(read), digest_key=digest_key)
    result.status_reasons = sorted({*result.status_reasons, *read.incomplete})
    return result
