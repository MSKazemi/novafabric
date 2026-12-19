"""A Hugging Face Hub model lookup is not made live by a mocked replay (experimental).

A ``huggingface_hub`` client with an explicit provider asks the Hub which provider serves
the model before it sends the model call: an anonymous ``GET https://huggingface.co/api/models/<id>``
(observed with ``huggingface_hub`` 1.8.0, 2.1.0 and 2.5.0 through a mock transport, no
network: ``hf-inference`` on all three, with ``?expand=inferenceProviderMapping`` for
``together`` on 1.8.0 and 2.1.0; 2.5.0 routes ``together`` through the model string and
asks nothing). It is not a model call: capture records none of them, so a capsule holds no
answer for it, and a mocked replay could only let it run live -- a request from inside a run
that says it is mocked, naming the model the workload uses.

This module recognises that request; it decides nothing. The dispatcher refuses it (the
divergence ``hub_lookup_unserved``) instead of opening a connection when the capsule
recorded a Hugging Face model call.

The rule is the request's shape:

* method ``GET``;
* scheme ``https``, host exactly ``huggingface.co`` on the default port (compared as
  ``host:port`` in one spelling, never as a substring: ``huggingface.co.example`` and
  ``router.huggingface.co`` are other hosts);
* a path under ``/api/models/``, naming a model.

Not covered, on purpose: file downloads (``/<repo>/resolve/...``), the model-call hosts, every
other method and the rest of the Hub's API. They stay what the unserved-network rule already
says about a connection to another host.

The second request this module recognises is the anonymous ``GET /api/agent-harnesses`` that
2.x clients make at most once a day (cached in ``HF_HOME``) to tell whether an AI agent runs
them: best-effort, errors swallowed by the client, skipped with ``HF_HUB_OFFLINE=1``. It is no
model lookup and no divergence, but a mocked replay must not send it either: the dispatcher
answers it locally with a ``404`` and reports it as an informational side request
(``side_requests_unserved``), so the replay status is unchanged.

Pure functions; no import-time IO.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from novafabric.replay._unrecorded_model_call import model_host

__all__ = [
    "HUB_HOST",
    "HUB_LOOKUP_TARGET",
    "HUB_SIDE_REQUEST_TARGET",
    "MAX_LISTED_SIDE_REQUESTS",
    "SIDE_REQUEST_BODY",
    "SIDE_REQUEST_STATUS",
    "is_hub_agent_registry_request",
    "is_hub_model_lookup",
]

#: The Hub, as ``host:port`` in :func:`model_host`'s spelling.
HUB_HOST = "huggingface.co:443"

#: What the transport seam's ``transport_target`` returns for such a request: not a replay
#: queue, a marker that the dispatcher refuses it (:class:`ReplayHubLookupUnservedError`).
HUB_LOOKUP_TARGET = "hub-lookup"

#: The marker for the agent-harness registry fetch: answered locally, never refused.
HUB_SIDE_REQUEST_TARGET = "hub-side-request"

#: What the dispatcher answers it with. The 2.x client treats any failure as "no agent".
SIDE_REQUEST_STATUS = 404

#: The body of that answer: says why, for anyone reading the client's debug log.
SIDE_REQUEST_BODY = b'{"error":"not served: a mocked replay sends no request to the Hub"}'

#: How many distinct side requests the replay report lists (the rest are counted).
MAX_LISTED_SIDE_REQUESTS = 20

_MODELS_PREFIX = "/api/models/"
_AGENT_REGISTRY_PATH = "/api/agent-harnesses"


def is_hub_model_lookup(method: Any, url: Any) -> bool:
    """Whether *method* and *url* are a ``GET`` of a model under the Hub's ``/api/models/``."""
    if not isinstance(method, str) or method.upper() != "GET":
        return False
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() != "https" or model_host(url) != HUB_HOST:
        return False
    return parts.path.startswith(_MODELS_PREFIX) and len(parts.path) > len(_MODELS_PREFIX)


def is_hub_agent_registry_request(method: Any, url: Any) -> bool:
    """Whether *method* and *url* are the ``GET`` of the Hub's ``/api/agent-harnesses``
    (any query; no other path, host, port or scheme)."""
    if not isinstance(method, str) or method.upper() != "GET":
        return False
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme.lower() == "https"
        and model_host(url) == HUB_HOST
        and parts.path == _AGENT_REGISTRY_PATH
    )
