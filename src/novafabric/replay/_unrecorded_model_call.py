"""A model call the capture never recorded is never a faithful replay (experimental).

Mocked replay serves the recorded model calls it can match, at the SDK method or the
``httpx`` transport. A request that no seam claims passes to the workload's own
transport, and a request that opens no socket -- an ``httpx.MockTransport``, an
in-process stand-in server -- or that goes to a loopback model server is not
``unserved_network`` either. So a workload that made every recorded call and one more
``POST`` to the same model host could replay with every recorded call served, the
outcome reproduced, ``model_calls_live: 0`` and the verdict ``faithful``.

The rule, at the ``httpx`` / ``httpx2`` transport seams and the ``aiohttp``
``ClientSession._request`` seam:

* a ``POST`` that no seam served and that was not already counted above the seam
  (``handled_upstream``) is counted as a live model call (``model_calls_live``, event
  ``model_live`` with ``unrecorded: true``), whatever the policy, when it goes to a
  ``host:port`` the capsule recorded a model call to (its ``endpoint``), or to a host a
  URL-registry entry names for a ``gen_ai.system`` the capsule recorded calls for (the
  Anthropic hook records no ``endpoint``, so its host is known only this way);
* hosts are compared exactly, as ``host:port`` in one spelling (lower case, no trailing
  dot, punycode, the scheme's default port): never as a substring of the URL, so a
  look-alike host (``api.anthropic.com.proxy.example``) or a host named in the query
  does not count, see :func:`registry_model_system`;
* the rule is per host, not per path: any ``POST`` to such a host counts (an Ollama
  ``/api/pull``, an OpenAI ``/v1/files`` upload too), except the metadata and
  control-plane paths below;
* under the strict policy (``fail``, the default) it is also the divergence
  :data:`UNRECORDED_MODEL_CALL`, so the replay fails; the request still runs, as an
  ``unserved_network`` attempt does, so the workload is not changed by the check;
* under ``--permissive`` (``warn``) it is counted and reported, never a divergence;
* a metadata request (Ollama ``/api/tags`` and friends, the Bedrock control plane) runs
  no model and is not counted; neither is any method but ``POST``.

Limits: a request to a host neither the capsule nor the registry ties to a recorded
provider (an Anthropic client with a custom ``base_url``, or a loopback host the capsule
did not record) is not a model call here (``unserved_network`` still sees it when it opens
a non-loopback socket). Each redirect hop is judged on its own: a first hop to an
unrecorded host is not counted, even when it redirects to a recorded one (that hop is).
A call through ``requests`` / ``urllib3`` that never reaches an ``httpx``
transport or an ``aiohttp`` session is not seen, nor is a request made straight into an
SDK below the method replay replaced (an in-process stand-in), which reaches no transport
at all. Pure functions; no
import-time IO.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

from novafabric.capture.hooks._url_registry import _env_bedrock_match

__all__ = [
    "UNRECORDED_MODEL_CALL",
    "UNRECORDED_MODEL_SURFACE",
    "model_host",
    "recorded_model_hosts",
    "recorded_model_systems",
    "registry_model_system",
    "unrecorded_model_call_divergence",
]

#: The divergence kind.
UNRECORDED_MODEL_CALL = "unrecorded_model_call"

#: The ``surface`` of a ``model_live`` event for such a call.
UNRECORDED_MODEL_SURFACE = "HTTP request to a recorded model host"

_DEFAULT_PORTS = {"http": 80, "https": 443}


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
    *, divergence_policy: str, host: str, method: str
) -> dict[str, Any] | None:
    """The ``unrecorded_model_call`` divergence for one such request, or ``None``
    under ``--permissive`` (``warn``)."""
    if divergence_policy == "warn":
        return None
    return {
        "kind": UNRECORDED_MODEL_CALL,
        "message": (
            f"a {method.upper()} request to {host}, a model host of a provider the "
            "capsule recorded calls to, was not served from the capsule and ran live: "
            "the recording holds no call it could be"
        ),
        "host": host,
    }
