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
other method, the rest of the Hub's API, and the anonymous ``GET /api/agent-harnesses`` that
2.x clients make at most once a day to tell whether an AI agent runs them (best-effort, errors
swallowed by the client, skipped with ``HF_HUB_OFFLINE=1``). They stay what the
unserved-network rule already says about a connection to another host.

Pure functions; no import-time IO.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from novafabric.replay._unrecorded_model_call import model_host

__all__ = ["HUB_HOST", "HUB_LOOKUP_TARGET", "is_hub_model_lookup"]

#: The Hub, as ``host:port`` in :func:`model_host`'s spelling.
HUB_HOST = "huggingface.co:443"

#: What the transport seam's ``transport_target`` returns for such a request: not a replay
#: queue, a marker that the dispatcher refuses it (:class:`ReplayHubLookupUnservedError`).
HUB_LOOKUP_TARGET = "hub-lookup"

_MODELS_PREFIX = "/api/models/"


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
