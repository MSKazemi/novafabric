"""A model call the capture never recorded is never a faithful replay (experimental).

Mocked replay serves the recorded model calls it can match, at the SDK method or the
``httpx`` transport. A request that no seam claims passes to the workload's own
transport, and a request that opens no socket -- an ``httpx.MockTransport``, an
in-process stand-in server -- or that goes to a loopback model server is not
``unserved_network`` either. So a workload that made every recorded call and one more
``POST`` to the same model host could replay with every recorded call served, the
outcome reproduced, ``model_calls_live: 0`` and the verdict ``faithful``.

The rule, at the ``httpx`` / ``httpx2`` transport seams:

* a ``POST`` that no seam served and that was not already counted above the seam
  (``handled_upstream``) is counted as a live model call (``model_calls_live``, event
  ``model_live`` with ``unrecorded: true``), whatever the policy, when it goes to a
  ``host:port`` the capsule recorded a model call to (its ``endpoint``), or when the URL
  registry classifies it as a ``gen_ai.system`` the capsule recorded calls for (the
  Anthropic hook records no ``endpoint``, so its host is known only this way);
* under the strict policy (``fail``, the default) it is also the divergence
  :data:`UNRECORDED_MODEL_CALL`, so the replay fails; the request still runs, as an
  ``unserved_network`` attempt does, so the workload is not changed by the check;
* under ``--permissive`` (``warn``) it is counted and reported, never a divergence;
* a metadata request (Ollama ``/api/tags`` and friends, the Bedrock control plane) runs
  no model and is not counted; neither is any method but ``POST``.

Limits: a request to a host neither the capsule nor the registry ties to a recorded
provider (an Anthropic client with a custom ``base_url``, say) is not a model call here
(``unserved_network`` still sees it when it opens a non-loopback socket). A call through
``requests`` / ``urllib3`` / ``aiohttp`` that never reaches an ``httpx`` transport is not
seen, nor is a request made straight into an SDK below the method replay replaced (an
in-process stand-in), which reaches no transport at all. Pure functions; no import-time
IO.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "UNRECORDED_MODEL_CALL",
    "UNRECORDED_MODEL_SURFACE",
    "model_host",
    "recorded_model_hosts",
    "recorded_model_systems",
    "unrecorded_model_call_divergence",
]

#: The divergence kind.
UNRECORDED_MODEL_CALL = "unrecorded_model_call"

#: The ``surface`` of a ``model_live`` event for such a call.
UNRECORDED_MODEL_SURFACE = "HTTP request to a recorded model host"

_DEFAULT_PORTS = {"http": 80, "https": 443}


def model_host(url: Any) -> str | None:
    """``host:port`` of *url* (the scheme's default port when none is given), lower
    case -- never its userinfo, path or query. ``None`` when it has no host."""
    if not isinstance(url, str) or not url:
        return None
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host:
        return None
    if port is None:
        port = _DEFAULT_PORTS.get(parts.scheme.lower())
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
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
