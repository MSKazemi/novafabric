"""Which recorded model calls mocked replay can serve (ADR-0319).

Capture records more model calls than mocked replay serves: the wire hook
classifies an HTTP call to any registry host as a model call (Ollama,
Hugging Face, other providers' raw HTTP) and writes it with ``gen_ai.system``
set, with a response only where a row of :data:`SERVED_SURFACES` records one (a
generic-wire body is ADR-0324). Before ADR-0319 mocked replay ignored a record
it could not serve --
neither served, counted nor refused -- and reported success while the call ran
live. Every recorded model call now falls in exactly one class:

``servable``
    on a surface mocked replay serves, with something to serve (a recorded
    response, or a recorded SDK error that holds a queue position);
``not_servable``
    a logical model call replay cannot serve: an unserved surface, or a served
    surface whose response was never recorded;
``metadata``
    a non-inference call that capture classifies by host only -- an Ollama
    ``/api/tags``, ``/api/show``, ``/api/version`` or ``/api/ps`` request. It
    runs no model, so it is not refused; it runs live like any uncontrolled
    HTTP call and its connection is reported (``network_connections_live``).
    ``/api/embed`` and ``/api/embeddings`` do run a model and stay ``not_servable``.
    Also an AWS Bedrock (``aws.bedrock``) request whose path is not a runtime
    model path (``/model/...``, ``/async-invoke``, ``/guardrail/...``,
    ``/guardrail-checks/...``) -- the ``bedrock`` control plane
    (``ListFoundationModels`` and friends);
``transport``
    an ADR-0305 transport record (an HTTP attempt beneath an SDK call,
    including an orphaned one a count promotes): never a call to serve, so it
    is ignored here, exactly as the dispatcher ignores it.

The served surfaces are a table (:data:`SERVED_SURFACES`): a surface becomes
servable by adding a row that says which records it serves -- nothing else in
this module changes. Pure functions only; no import-time IO.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from novafabric.capture._content_projection import CONTENT_EXT
from novafabric.capture.hooks._bedrock import (
    BEDROCK_CONVERSE_STREAM_SURFACE,
    BEDROCK_CONVERSE_SURFACE,
    BEDROCK_SYSTEM,
)
from novafabric.capture.hooks._ollama import OLLAMA_CHAT_SURFACE, OLLAMA_GENERATE_SURFACE
from novafabric.capture.hooks._sdk_streams import (
    ANTHROPIC_MESSAGES_SURFACE,
    ANTHROPIC_STREAM_HELPER,
    API_SURFACE_EXT,
    OPENAI_CHAT_SURFACE,
    OPENAI_RESPONSES_SURFACE,
    SDK_HELPER_EXT,
)
from novafabric.capture.hooks._wire_body import GENERIC_WIRE_SURFACE, has_wire_response
from novafabric.capture.record_roles import (
    ROLE_TRANSPORT,
    classify_model_calls,
    is_api_proxy_record,
)
from novafabric.replay._contract import (
    NO_COVERAGE,
    NestedCoverage,
    is_replayable_model_call,
    is_replayable_model_error,
    records_async_and_streamed_calls,
    refused_surface,
)

Servability = Literal["servable", "not_servable", "metadata", "transport"]
SERVABLE: Servability = "servable"
NOT_SERVABLE: Servability = "not_servable"
METADATA: Servability = "metadata"
TRANSPORT: Servability = "transport"

#: Ollama endpoints that run no model (listing, model info, version, running models).
OLLAMA_METADATA_PATHS: frozenset[str] = frozenset(
    {"/api/tags", "/api/show", "/api/version", "/api/ps"}
)

#: AWS Bedrock runtime paths that run a model (InvokeModel, Converse, CountTokens,
#: StartAsyncInvoke, ApplyGuardrail, InvokeGuardrailChecks). Any other
#: ``aws.bedrock`` path is the control plane, which runs no model in this process.
BEDROCK_MODEL_PATH_PREFIXES: tuple[str, ...] = (
    "/model/", "/async-invoke", "/guardrail/", "/guardrail-checks/",
)

#: ``gen_ai.system`` reported for a record that carries none (or is not a dict).
UNKNOWN_SYSTEM = "unknown"

#: Most distinct endpoint hosts listed per ``gen_ai.system``.
MAX_LISTED_HOSTS = 10


ServedStatus = Literal["works today", "experimental"]


@dataclass(frozen=True)
class ServedExample:
    """One provider surface ``nova replay --help`` names as served.

    ``label`` is the help text. ``gen_ai_system`` and ``api_surfaces`` say which
    recorded calls it means (the ``gen_ai.system`` and ``io.novafabric.api_surface``
    of a served record), so a test can check that its row really serves each one.
    ``url`` is a request URL the vendored URL registry classifies as
    ``gen_ai_system``, or ``None`` for a host the user adds with a registry
    override (the label must then say so).
    """

    label: str
    status: ServedStatus
    gen_ai_system: str
    api_surfaces: tuple[str, ...]
    url: str | None


@dataclass(frozen=True)
class ServedSurface:
    """One model surface mocked replay serves from the capsule.

    ``serves(record)`` is True when *record* -- a logical model call -- holds a
    position this surface serves (a response, or a recorded error it raises).

    ``examples`` are what ``nova replay --help`` names (see
    :func:`served_surface_help_items`): with ``summary`` empty, each example is its
    own help item; otherwise the row is one item, ``summary`` then its examples.
    """

    name: str
    serves: Callable[[dict[str, Any]], bool]
    examples: tuple[ServedExample, ...]
    summary: str = ""
    status: ServedStatus = "works today"


def _sdk_queue_position(record: dict[str, Any]) -> bool:
    """The OpenAI / Anthropic SDK queues of ``_contract.model_queues``."""
    return is_replayable_model_call(record) or is_replayable_model_error(record)


#: The registry: every model surface mocked replay serves. A record no row
#: serves is ``not_servable``.
SERVED_SURFACES: tuple[ServedSurface, ...] = (
    ServedSurface(
        name=(
            "OpenAI Chat Completions / Responses API, Anthropic Messages "
            "(SDK hooks; ADR-0300, ADR-0304); Ollama /api/chat, /api/generate "
            "(httpx transport; ADR-0320); AWS Bedrock Converse / ConverseStream "
            "(urllib3) -- every queue of _contract.model_queues"
        ),
        serves=_sdk_queue_position,
        examples=(
            ServedExample(
                label="OpenAI chat.completions and responses (sync or async, streamed or not)",
                status="works today",
                gen_ai_system="openai",
                api_surfaces=(OPENAI_CHAT_SURFACE, OPENAI_RESPONSES_SURFACE),
                url="https://api.openai.com/v1/chat/completions",
            ),
            ServedExample(
                label="Anthropic messages (sync or async, streamed or not)",
                status="works today",
                gen_ai_system="anthropic",
                api_surfaces=(ANTHROPIC_MESSAGES_SURFACE,),
                url="https://api.anthropic.com/v1/messages",
            ),
            ServedExample(
                label="Ollama /api/chat and /api/generate",
                status="experimental",
                gen_ai_system="ollama",
                api_surfaces=(OLLAMA_CHAT_SURFACE, OLLAMA_GENERATE_SURFACE),
                url="http://localhost:11434/api/chat",
            ),
            ServedExample(
                label="AWS Bedrock Converse and ConverseStream",
                status="experimental",
                gen_ai_system=BEDROCK_SYSTEM,
                api_surfaces=(BEDROCK_CONVERSE_SURFACE, BEDROCK_CONVERSE_STREAM_SURFACE),
                url="https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse",
            ),
        ),
    ),
    ServedSurface(
        name=(
            "generic wire: any registry model host no dedicated server claims, served "
            "from the recorded response bytes at the httpx transport, urllib3 and aiohttp "
            "(ADR-0324, experimental)"
        ),
        serves=has_wire_response,
        summary=(
            "a call sent through httpx or requests (aiohttp: captured at the forensic "
            "level only) to a model host in the URL "
            "registry, from its recorded response bytes; for example"
        ),
        status="experimental",
        examples=(
            ServedExample(
                label="Hugging Face Inference",
                status="experimental",
                gen_ai_system="huggingface",
                api_surfaces=(GENERIC_WIRE_SURFACE,),
                url="https://router.huggingface.co/v1/chat/completions",
            ),
            ServedExample(
                label="Google Gemini",
                status="experimental",
                gen_ai_system="gcp.gemini",
                api_surfaces=(GENERIC_WIRE_SURFACE,),
                url="https://generativelanguage.googleapis.com/v1beta/models/m:generateContent",
            ),
            ServedExample(
                label="Google Vertex AI",
                status="experimental",
                gen_ai_system="gcp.vertex_ai",
                api_surfaces=(GENERIC_WIRE_SURFACE,),
                url="https://us-central1-aiplatform.googleapis.com/v1/projects/p",
            ),
            ServedExample(
                label="Mistral",
                status="experimental",
                gen_ai_system="mistral",
                api_surfaces=(GENERIC_WIRE_SURFACE,),
                url="https://api.mistral.ai/v1/chat/completions",
            ),
            ServedExample(
                label="raw HTTP to OpenAI or Anthropic",
                status="experimental",
                gen_ai_system="openai",
                api_surfaces=(GENERIC_WIRE_SURFACE,),
                url="https://api.openai.com/v1/chat/completions",
            ),
            ServedExample(
                label="OpenAI-compatible local servers (added with a registry override)",
                status="experimental",
                gen_ai_system="openai",
                api_surfaces=(GENERIC_WIRE_SURFACE,),
                url=None,
            ),
        ),
    ),
)


def _with_status(text: str, status: ServedStatus) -> str:
    return f"experimental: {text}" if status == "experimental" else text


def served_surface_help_items() -> tuple[str, ...]:
    """What ``nova replay --help`` lists as served, built from :data:`SERVED_SURFACES`
    in table order: one item per example of a row without a ``summary``, one item
    per row with one. Experimental entries start with ``experimental:``."""
    items: list[str] = []
    for surface in SERVED_SURFACES:
        if surface.summary:
            labels = ", ".join(e.label for e in surface.examples)
            items.append(_with_status(f"{surface.summary} {labels}", surface.status))
        else:
            items.extend(_with_status(e.label, e.status) for e in surface.examples)
    return tuple(items)


def is_servable(record: Any) -> bool:
    """Some row of :data:`SERVED_SURFACES` serves this (logical) record."""
    return (
        isinstance(record, dict) and refused_surface(record) is None
        and any(s.serves(record) for s in SERVED_SURFACES)
    )


def is_metadata_call(record: Any) -> bool:
    """A request to an endpoint that runs no model: an Ollama
    :data:`OLLAMA_METADATA_PATHS` path, or an AWS Bedrock control-plane path (not
    one of :data:`BEDROCK_MODEL_PATH_PREFIXES`)."""
    system = system_of(record)
    if system not in ("ollama", "aws.bedrock"):
        return False
    endpoint = record.get("endpoint")
    if not isinstance(endpoint, str):
        return False
    try:
        path = urlsplit(endpoint).path
    except ValueError:
        return False
    if system == "aws.bedrock":
        return bool(path) and not path.startswith(BEDROCK_MODEL_PATH_PREFIXES)
    return path.rstrip("/") in OLLAMA_METADATA_PATHS


def classify(records: Sequence[Any]) -> list[Servability]:
    """The servability of every record of a ``model-calls.jsonl``, in order.

    *records* is the whole stream (transport records included): the ADR-0305
    role of a record depends on the records around it.
    """
    out: list[Servability] = []
    for record, role in zip(records, classify_model_calls(list(records))):
        if role.role == ROLE_TRANSPORT:
            out.append(TRANSPORT)
        elif is_servable(record):
            out.append(SERVABLE)
        elif is_metadata_call(record):
            out.append(METADATA)
        else:
            out.append(NOT_SERVABLE)
    return out


def not_servable_records(
    records: Sequence[Any], coverage: NestedCoverage = NO_COVERAGE,
) -> list[Any]:
    """The recorded model calls mocked replay cannot serve, in recorded order.

    A call *coverage* covers is left out: it was made inside a tool call that
    will be served, whose body never runs, so it is never made (ADR-0306 r3c)."""
    return [
        r for r, c in zip(records, classify(records))
        if c == NOT_SERVABLE and not coverage.is_covered(r)
    ]


def covered_not_servable_records(
    records: Sequence[Any], coverage: NestedCoverage,
) -> list[tuple[Any, dict[str, Any]]]:
    """``(record, covering tool record)`` of each unservable model call *coverage*
    covers, in recorded order (the ``--dry-run`` ``[COVERED by ...]`` lines)."""
    out: list[tuple[Any, dict[str, Any]]] = []
    for record, cls in zip(records, classify(records)):
        outer = coverage.covering(record) if cls == NOT_SERVABLE else None
        if outer is not None:
            out.append((record, outer))
    return out


def made_by_stream_helper(record: Any) -> bool:
    """The record says ``messages.stream()`` made the call.

    A record whose content was withheld may instead only name the marker among
    the fields it dropped; ``messages.stream`` is the one value ever written."""
    extensions = record.get("extensions") if isinstance(record, Mapping) else None
    if not isinstance(extensions, Mapping):
        return False
    if extensions.get(SDK_HELPER_EXT) == ANTHROPIC_STREAM_HELPER:
        return True
    block = extensions.get(CONTENT_EXT)
    withheld = block.get("withheld") if isinstance(block, Mapping) else None
    return isinstance(withheld, list) and f"extensions.{SDK_HELPER_EXT}" in withheld


def is_intercepted_unserved(record: Any, records: Sequence[Any]) -> bool:
    """Whether mocked replay answers this unservable call itself, so that it
    never reaches the network even though its recorded reply is not served.

    True only for a call of the capsule's *records* that the OpenAI / Anthropic
    SDK hooks recorded on a method the dispatcher patches. Anything in doubt is
    False, and the caller reports the call as live:

    * no response id: no response was parsed, which is also how a
      ``with_raw_response`` call is recorded, and replay passes that one through;
    * a capsule captured before async and streamed calls were recorded: replay
      passes those calls through;
    * an Anthropic record with withheld content in a capsule that names no
      ``messages.stream()`` call: the record no longer says which method made it,
      and replay passes that helper through unless the capsule names it.
    """
    if not isinstance(record, Mapping) or refused_surface(record) is not None:
        return False
    if is_api_proxy_record(record):  # its client is not the one replay patches
        return False
    extensions = record.get("extensions")
    surface = extensions.get(API_SURFACE_EXT) if isinstance(extensions, Mapping) else None
    if surface not in (
        OPENAI_CHAT_SURFACE, OPENAI_RESPONSES_SURFACE, ANTHROPIC_MESSAGES_SURFACE
    ):
        return False
    if not record.get("gen_ai.response.id"):
        return False
    if not records_async_and_streamed_calls([r for r in records if isinstance(r, dict)]):
        return False
    return not (
        surface == ANTHROPIC_MESSAGES_SURFACE
        and _content_withheld(record)
        and not any(made_by_stream_helper(r) for r in records)
    )


def refused_surfaces(
    records: Sequence[Any], coverage: NestedCoverage = NO_COVERAGE,
) -> dict[str, int]:
    """``{SDK method: count}`` of the unservable calls made through a method the
    dispatcher refuses (:func:`~novafabric.replay._contract.refused_surface`)."""
    out: dict[str, int] = {}
    for record in not_servable_records(records, coverage):
        surface = refused_surface(record)
        if surface is not None:
            out[surface] = out.get(surface, 0) + 1
    return out


def describe_refused(refused: Mapping[str, int]) -> str:
    return f"made through {', '.join(refused)}, which mocked replay does not serve"


def system_of(record: Any) -> str:
    """The record's ``gen_ai.system``, or ``"unknown"``."""
    system = record.get("gen_ai.system") if isinstance(record, Mapping) else None
    return system if isinstance(system, str) and system else UNKNOWN_SYSTEM


def endpoint_host(record: Any) -> str | None:
    """``host[:port]`` of the record's ``endpoint`` -- never its userinfo,
    path or query, which may carry credentials. ``None`` when not recorded."""
    endpoint = record.get("endpoint") if isinstance(record, Mapping) else None
    if not isinstance(endpoint, str) or not endpoint:
        return None
    try:
        parts = urlsplit(endpoint)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not host:
        return None
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    return f"{host}:{port}" if port is not None else host


def not_servable_by_system(
    records: Sequence[Any], coverage: NestedCoverage = NO_COVERAGE,
) -> dict[str, dict[str, Any]]:
    """``{gen_ai.system: {"count": n, "hosts": [...]}}`` of the unservable calls
    (those *coverage* covers left out).

    Systems in first-recorded order; up to :data:`MAX_LISTED_HOSTS` distinct
    endpoint hosts per system, in first-recorded order.
    """
    out: dict[str, dict[str, Any]] = {}
    for record in not_servable_records(records, coverage):
        entry = out.setdefault(system_of(record), {"count": 0, "hosts": []})
        entry["count"] += 1
        host = endpoint_host(record)
        if host is not None and host not in entry["hosts"]:
            if len(entry["hosts"]) < MAX_LISTED_HOSTS:
                entry["hosts"].append(host)
    return out


def describe_by_system(by_system: Mapping[str, Mapping[str, Any]]) -> str:
    """``ollama: 1 (127.0.0.1:11434); huggingface: 2 (host not recorded)``."""
    parts = []
    for system, entry in by_system.items():
        hosts = ", ".join(entry.get("hosts") or []) or "host not recorded"
        parts.append(f"{system}: {entry.get('count', 0)} ({hosts})")
    return "; ".join(parts)


def _content_withheld(record: Any) -> bool:
    """The run's content policy stored none of this record's messages or reply.

    The marker is trusted only over absent content: a record that says "not
    stored" while holding messages or choices is not counted."""
    if not isinstance(record, Mapping):
        return False
    extensions = record.get("extensions")
    block = extensions.get(CONTENT_EXT) if isinstance(extensions, Mapping) else None
    return (
        isinstance(block, Mapping)
        and block.get("content_stored") is False
        and record.get("gen_ai.request.messages") == []
        and record.get("gen_ai.response.choices") == []
    )


def count_content_withheld(
    records: Sequence[Any], coverage: NestedCoverage = NO_COVERAGE,
) -> int:
    """How many of the unservable calls have their content withheld."""
    return sum(1 for r in not_servable_records(records, coverage) if _content_withheld(r))


def count_withheld_calls(
    records: Sequence[Any], coverage: NestedCoverage = NO_COVERAGE,
) -> int:
    """Every recorded model call whose content is withheld, a failed one included.

    Unlike :func:`count_content_withheld` this is not limited to unservable calls:
    a withheld failed call is servable as an error, but the error it would raise
    is not the recorded one."""
    return sum(
        1 for r, c in zip(records, classify(records))
        if c not in (TRANSPORT, METADATA) and _content_withheld(r) and not coverage.is_covered(r)
    )


def describe_content_withheld(withheld: int, total: int) -> str:
    """The clause of an unservable-call report that names withheld content; ``""``
    when none of the *total* calls had content withheld."""
    if withheld <= 0:
        return ""
    if withheld < total:
        subject = f"the content of {withheld} of them"
    else:
        subject = "its content" if total == 1 else "their content"
    return f"{subject} was withheld (the capsule does not store it); "


def describe_live_count(live: int) -> str:
    """What the replay counted live, for the report of an unservable call.

    An unservable call is not served from the capsule; whether it reached the
    network depends on the surface, so the report states the count the dispatcher
    made (``model_calls_live``) and does not guess."""
    if live <= 0:
        return "no model call was counted live in this replay (model_calls_live: 0)"
    if live == 1:
        return "1 model call was counted live in this replay (model_calls_live)"
    return f"{live} model calls were counted live in this replay (model_calls_live)"
