"""A model request the capsule holds no answer for is not sent (experimental).

Mocked replay serves the recorded model calls it can match, at the SDK method or the
HTTP seams. A request no seam claims would otherwise pass to the workload's own
transport: an endpoint capture did not recognise (nothing was recorded for it), one
more call than was recorded, a surface replay does not serve. A strict replay and an
intervention replay promise no live model call, so such a request is **refused before
it is sent**; only ``--permissive`` sends it, prints it and records it.

The rule, at the ``httpx`` / ``httpx2`` transport seams, the ``aiohttp``
``ClientSession._request`` seam and the ``urllib3`` ``HTTPConnectionPool.urlopen`` seam
(which is how ``requests`` sends). It applies to a ``POST`` that no seam served and
that was not already counted above the seam (``handled_upstream``), when either

* its path ends in a model-API path (:data:`MODEL_API_PATHS`, or a Bedrock runtime
  ``/model/<modelId>/converse`` or ``invoke`` route), whatever the host --
  so a request sent through a proxy on this machine is judged by the URL it asks for,
  not by the address it connects to; or
* its body is a JSON object that names a model and holds what to ask it
  (:func:`is_model_request_body`), whatever the host and path; or
* it goes to a ``host:port`` the capsule recorded a model call to (its ``endpoint``) or
  names in a network event (a redirect target has only that), or
  to a host a URL-registry entry names for a ``gen_ai.system`` the capsule recorded
  calls for (the Anthropic hook records no ``endpoint``, so its host is known only this
  way). This half is per host, not per path: any ``POST`` to such a host counts (an
  Ollama ``/api/pull``, an OpenAI ``/v1/files`` upload too), except metadata and
  control-plane requests.

A body that is one bare JSON-RPC 2.0 message is left alone on ``/messages``, and on a
recorded host's paths that are not model-API paths (:func:`json_rpc_exempts`): MCP's SSE
transport posts its handshake to ``/messages/``, and a client whose POST is refused there
waits for a reply for good. Every other model-API path is judged whatever the body holds.

Each is the ``unrecorded_model_call`` divergence. Under the strict policy the request
is refused; under ``--permissive`` (``warn``) it runs and is counted in
``model_calls_live``. Hosts are compared exactly, as ``host:port`` in one spelling (lower
case, no trailing dot, punycode, the scheme's default port): never as a substring of the
URL, so a look-alike host (``api.anthropic.com.proxy.example``) or a host named in the
query does not count, see :func:`registry_model_system`.

Limits -- none of these is seen, so such a request is still sent:

* on another path of a host the capsule recorded no call to, a body the rule above does
  not recognise: a stream, a file or a form (never consumed to look), a compressed body,
  one over :data:`MAX_JUDGED_BODY`, and JSON that names no model beside its input (the
  model is in the URL, or a server default); and any ``GET`` or websocket;
* a client other than ``httpx`` / ``httpx2``, ``aiohttp``, ``requests`` and ``urllib3``
  (``urllib.request``, ``http.client``, ``urllib3``'s ``HTTPConnection.request`` without a
  pool, ``pycurl``, ``grpcio``), a program that is not Python, and a child process that
  drops the replay's environment or skips ``sitecustomize`` (``python -S`` / ``-I``);
* an ``aiohttp`` redirect: it is followed below the patched method, so only the first
  URL is judged;
* an in-process stand-in that answers below the SDK method replay replaced reaches no
  transport at all (and sends nothing);
* any method but ``POST``, and a JSON-RPC message that makes a server run a model.

``--hermetic`` blocks the network for all of them. Pure functions; no import-time IO.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import unquote, urlsplit

from novafabric.capture.hooks._url_registry import _env_bedrock_match

__all__ = [
    "MAX_JUDGED_BODY",
    "MODEL_API_PATHS",
    "MODEL_API_SURFACE",
    "MODEL_BODY_SURFACE",
    "UNRECORDED_MODEL_CALL",
    "UNRECORDED_MODEL_SURFACE",
    "is_json_rpc_message",
    "is_model_request_body",
    "json_rpc_exempts",
    "model_api_path",
    "model_host",
    "recorded_model_hosts",
    "recorded_model_systems",
    "registry_model_system",
    "sends_model_request",
    "unrecorded_model_call_divergence",
]

#: The divergence kind.
UNRECORDED_MODEL_CALL = "unrecorded_model_call"

#: The ``surface`` of a ``model_live`` event for such a call to a recorded host.
UNRECORDED_MODEL_SURFACE = "HTTP request to a recorded model host"

#: ... and for one recognised by its path only.
MODEL_API_SURFACE = "HTTP request to a model-API path"

#: ... and for one recognised by its body only.
MODEL_BODY_SURFACE = "HTTP request with a model-request body"

#: The largest body parsed to see whether it is a model request. A larger one is not
#: recognised by its body, so a workload's big upload costs replay no parse.
MAX_JUDGED_BODY = 16 * 1024 * 1024

#: A request path ending in one of these asks a model for something, on any host.
MODEL_API_PATHS = (
    "/chat/completions", "/completions", "/responses", "/embeddings", "/messages",
    ":generateContent", ":streamGenerateContent",
    "/api/chat", "/api/generate",  # Ollama
    "/v2/chat",  # Cohere
)

#: AWS Bedrock runtime ``Converse`` / ``InvokeModel``, streamed too. An action alone is
#: far too common (``/invoke``), so it counts only after ``/model/<modelId>``. A model id
#: is one segment, except an ARN, whose ``/`` arrives percent-encoded and is decoded here.
_BEDROCK_PATH = re.compile(
    r"/model/(?:[^/]+|arn:.+)/"
    r"(converse|converse-stream|invoke|invoke-with-response-stream"
    r"|invoke-with-bidirectional-stream)$"
)

_DEFAULT_PORTS = {"http": 80, "https": 443}

#: All a JSON-RPC 2.0 message holds at its top level. A model request holds something
#: else (``model``, ``messages``, ``input``, ``contents`` ...), so it never passes as one.
_JSON_RPC_MEMBERS = frozenset({"jsonrpc", "id", "method", "params", "result", "error"})


def is_json_rpc_message(body: Any) -> bool:
    """*body* (bytes or text) is one JSON-RPC 2.0 message and nothing else."""
    if isinstance(body, memoryview):
        body = bytes(body)
    if not isinstance(body, (bytes, bytearray, str)):
        return False
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return (
        isinstance(message, dict)
        and message.get("jsonrpc") == "2.0"
        and message.keys() <= _JSON_RPC_MEMBERS
        and any(member in message for member in ("method", "result", "error"))
    )


def json_rpc_exempts(path: str | None, read_body: Callable[[], Any]) -> bool:
    """The rule leaves this request alone: a bare JSON-RPC message on ``/messages`` or
    to a recorded host (*path* ``None``). A body that cannot be read is judged."""
    if path not in (None, "/messages"):
        return False
    try:
        return is_json_rpc_message(read_body())
    except Exception:  # noqa: BLE001 -- e.g. a streaming body nobody has read
        return False


def is_model_request_body(body: Any) -> bool:
    """*body* (bytes or text, already in memory) is a JSON object that names a model and
    holds what to ask it, in the shape a model API takes. ``model`` alone is far too
    common (a device, a car, a database table), and so is ``model`` with a ``message``:
    each input is held to its type, and Cohere v1's ``message`` to a field beside it."""
    if isinstance(body, memoryview):
        body = bytes(body)
    if not isinstance(body, (bytes, bytearray, str)) or len(body) > MAX_JUDGED_BODY:
        return False
    try:
        asked = json.loads(body)
    except (ValueError, RecursionError):
        return False
    if not isinstance(asked, dict):
        return False
    if _is_name(asked.get("modelId")) and isinstance(asked.get("modelInput"), dict):
        return True  # Bedrock async invoke
    if not _is_name(asked.get("model")):
        return False
    given = asked.get("input")
    if isinstance(given, dict):  # DashScope nests the chat under ``input``
        given = given.get("messages", given.get("prompt"))
    text_or_list = (asked.get("prompt"), asked.get("inputs"), given)
    return (
        any(isinstance(asked.get(name), list) for name in ("messages", "contents", "texts"))
        or any(isinstance(value, (str, list)) for value in text_or_list)
        or (isinstance(asked.get("query"), str) and isinstance(asked.get("documents"), list))
        or (
            isinstance(asked.get("message"), str)
            and (
                isinstance(asked.get("stream"), bool)
                or isinstance(asked.get("chat_history"), list)
                or isinstance(asked.get("preamble"), str)
            )
        )
    )


def _is_name(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def sends_model_request(read_body: Callable[[], Any]) -> bool:
    """:func:`is_model_request_body` of a request; one whose body cannot be read without
    consuming it (*read_body* raises) is not recognised."""
    try:
        return is_model_request_body(read_body())
    except Exception:  # noqa: BLE001 -- e.g. a streaming body nobody has read
        return False


def _canonical_host(host: str) -> str:
    """*host* as one spelling: lower case, no trailing dot, IDNA (punycode) labels. An
    IPv6 literal is bracketed. A name the IDNA codec refuses is kept as lowered."""
    host = host.lower().rstrip(".")
    if ":" in host:  # IPv6 literal
        return f"[{host}]"
    try:
        return host.encode("idna").decode("ascii").lower()
    except UnicodeError:
        return host


def model_api_path(url: Any) -> str | None:
    """The :data:`MODEL_API_PATHS` entry the path of *url* ends in, or the Bedrock runtime
    route it ends in, or ``None``. Case, percent-encoding, dot segments, a ``;`` parameter,
    a trailing slash and a URL ``urlsplit`` refuses do not hide one.
    Only the route is returned, never the request's own text: a path can hold a token."""
    if not isinstance(url, str):
        return None
    try:
        path = urlsplit(url).path
    except ValueError:
        path = url.split("?", 1)[0].split("#", 1)[0]
    # Decoded first, then "." and ".." resolved: what a server that normalises routes.
    segments = (segment.split(";", 1)[0] for segment in unquote(path).split("/"))
    path = posixpath.normpath("/".join(segments)).lower()
    for known in MODEL_API_PATHS:
        if path.endswith(known.lower()):
            return known
    bedrock = _BEDROCK_PATH.search(path)
    return f"/model/{{modelId}}/{bedrock.group(1)}" if bedrock else None


def _host_port(url: Any) -> tuple[str, str, int | None] | None:
    """``(scheme, canonical host, port)`` of *url*, the scheme's default port when none
    is given; ``None`` when it has no host."""
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host or not host.rstrip("."):
        return None
    scheme = parts.scheme.lower()
    if port is None:
        port = _DEFAULT_PORTS.get(scheme)
    return scheme, _canonical_host(host), port


def model_host(url: Any) -> str | None:
    """``host:port`` of *url* (the scheme's default port when none is given) in one
    spelling -- lower case, no trailing dot, punycode -- never its userinfo, path or
    query. ``None`` when it has no host."""
    parsed = _host_port(url)
    if parsed is None:
        return None
    _scheme, host, port = parsed
    return f"{host}:{port}" if port is not None else host


def recorded_model_hosts(records: Iterable[Any]) -> dict[str, str]:
    """``{host:port: gen_ai.system}`` of every endpoint the capsule recorded a model
    call to (the first record's system wins). Records without an endpoint add none."""
    hosts: dict[str, str] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        host = model_host(record.get("endpoint"))
        if host is None or host in hosts:
            continue
        system = record.get("gen_ai.system")
        hosts[host] = system if isinstance(system, str) and system else "unknown"
    return hosts


def recorded_model_systems(records: Iterable[Any]) -> frozenset[str]:
    """The ``gen_ai.system`` of every recorded model call, ``unknown`` left out."""
    return frozenset(
        system
        for record in records
        if isinstance(record, dict)
        and isinstance(system := record.get("gen_ai.system"), str)
        and system
        and system != "unknown"
    )


def _entry_names_host(match: str, host: str, port: int | None, default: int | None) -> bool:
    """A ``substring`` registry entry names this host when it *is* the host (on the
    scheme's default port) or ``host:port``, or -- an entry ending in a dot, such as
    ``bedrock-runtime.`` -- when the host *starts* with it; never when it merely occurs
    elsewhere in the URL. An entry with a path names no host here."""
    target = match.strip()
    if not target or "/" in target:
        return False
    if target.endswith("."):  # a leading-labels prefix: every region of a service
        return host.startswith(_canonical_host(target) + ".") and port == default
    name, sep, raw_port = target.rpartition(":")
    if not sep or not raw_port.isdigit():
        name, raw_port = target, ""
    if _canonical_host(name) != host:
        return False
    return int(raw_port) == port if raw_port else port == default


def registry_model_system(registry: Any, url: Any) -> str | None:
    """The ``gen_ai.system`` of the URL-registry entry whose *host* is the request's
    host, or ``None``. Never raises.

    The registry's own lookup (``UrlRegistry.gen_ai_system``, used by capture and the
    other replay seams, unchanged) matches a ``substring`` entry anywhere in the URL, so
    a look-alike host (``api.anthropic.com.proxy.example``) or the host in a query
    string would match. Here a ``substring`` entry must be the host, a ``regex`` entry
    is matched against ``scheme://host[:port]/`` only (the shipped ones pin the host up
    to ``/``), a ``substring`` entry ending in a dot (``bedrock-runtime.``) must begin
    the host, and the ``OLLAMA_BASE_URL`` / ``OLLAMA_HOST`` and Bedrock endpoint
    variables are compared by host and port, as the registry does. Entries are tried in
    registry order. A ``substring`` entry with a path (``proxy.example/openai``) or a
    leading dot (``.example.com``) names no host, so a request only it classifies is not
    a model call here.
    """
    parsed = _host_port(url)
    if parsed is None:
        return None
    scheme, host, port = parsed
    default = _DEFAULT_PORTS.get(scheme)
    canonical = f"{scheme}://{host}{'' if port in (None, default) else f':{port}'}/"
    try:
        for entry in getattr(registry, "patterns", None) or ():
            if getattr(entry, "match_kind", "substring") == "regex":
                hit = bool(entry.matches(canonical))
            else:
                hit = _entry_names_host(str(entry.match), host, port, default)
            if hit:
                system = str(entry.gen_ai_system)
                return system if system and system != "unknown" else None
        env_ollama = getattr(registry, "_env_ollama_match", None)
        if env_ollama is not None and env_ollama(canonical):
            return "ollama"
        if _env_bedrock_match(canonical):
            return "aws.bedrock"
    except Exception:  # noqa: BLE001 -- an unclassifiable request is not a model call
        return None
    return None


def unrecorded_model_call_divergence(
    *, divergence_policy: str, host: str, method: str, path: str | None = None,
    blocked: bool = False, by_body: bool = False,
) -> dict[str, Any]:
    """The ``unrecorded_model_call`` divergence for one such request: refused unless
    *divergence_policy* is ``warn``. *path* is the matched model-API path, if any;
    *by_body*: neither path nor host matched, only the body (whose text is never quoted).
    *blocked*: the sandbox lets no send out, so a request let through was not sent."""
    what = (
        f"a model-API request ({path})" if path
        else "whose JSON body names a model and its input" if by_body
        else "to a model host of a provider the capsule recorded calls to"
    )
    if divergence_policy != "warn":
        outcome = "was refused and not sent; " + (
            "--permissive lets the workload go on, but --hermetic still blocks the call"
            if blocked else "pass --permissive to send it"
        )
    elif blocked:
        outcome = "was let through (--permissive) but blocked by --hermetic"
    else:
        outcome = "was sent live (--permissive)"
    return {
        "kind": UNRECORDED_MODEL_CALL,
        "message": (
            f"a {method.upper()} request to {host}, {what}, has no recorded answer in "
            f"the capsule and {outcome}"
        ),
        "host": host,
    }
