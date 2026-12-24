"""Count a model call to a host the URL registry does not list (experimental).

The wire hooks record requests to registry hosts only. A model call to any other
address -- a self-hosted server, a gateway, a custom ``base_url`` -- passes through them,
and unless an SDK hook records it the capsule used to hold no sign of it. Such a call is
counted as a dropped ``model-calls.jsonl`` record, as a ``urllib.request`` one already is
(:mod:`._urllib`): ``capture-health.json``, the replayability summary, ``nova capture``
and ``nova evidence completeness`` then say a call is missing. **Only the count is kept**,
never the host, path, headers or body, and nothing is registered or recorded.

The rule is narrower than the one replay refuses by. Refusing one request too many is
safe; reporting a loss that did not happen is a false statement in the evidence. So a
path counts alone only when nothing but a model API uses it, and one that other services
use too (``/messages``, ``/responses``) counts only with a body that names a model and
its input.

Two kinds of request have such a body and ask no model for an answer, so they are not
counted: one to a token counter or a tokenizer (:data:`_TOKENIZER_PATHS`), and, on a path
no model API uses, an upload of a finished call to a log or an observability service
(:func:`_reports_a_finished_call`). Both rules are narrow on purpose: when in doubt the
request counts.

Also not counted: a body that cannot be read without consuming it, that is not JSON or that
is over :data:`~novafabric.capture._model_request.MAX_JUDGED_BODY`, on any other path; a
request with no model in its body on a path not listed here; any method but ``POST``; a
websocket or gRPC; ``http.client`` used directly; a program that is not Python.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from novafabric.capture._model_request import (
    asks_a_model,
    model_api_path,
    model_request_in,
)
from novafabric.capture.event_recorder import get_current_recorder
from novafabric.capture.hooks._fail_open import MODEL_CALLS_STREAM, fail_open
from novafabric.capture.record_roles import current_sdk_call_id

#: ``model_api_path`` results no other kind of service answers on.
_MODEL_ONLY_PATHS = frozenset(
    {"/chat/completions", ":generateContent", ":streamGenerateContent"}
)
#: More of Google's model methods; the model is in the URL, not in the body.
_GOOGLE_METHODS = (
    ":embedcontent", ":batchembedcontents", ":rawpredict", ":streamrawpredict",
)
#: Endpoints that count or split the tokens of a prompt; nothing is generated. Anthropic's
#: and OpenAI's counters, and the tokenizer routes of vLLM and other model servers.
_TOKENIZER_PATHS = (
    "/messages/count_tokens", "/responses/input_tokens", "/tokenize", "/detokenize",
)
#: Where an upload of a finished call holds the answer, and how long the call took.
#: Its token counts are in ``usage``.
_ANSWER_KEYS = ("output", "completion", "response")
_DURATION_KEYS = ("latency", "latency_ms", "duration_ms")


def _names_a_model_method(url: str) -> bool:
    known = model_api_path(url)
    if known is not None:
        return known in _MODEL_ONLY_PATHS or known.startswith("/model/")
    return _path_ends_in(url, _GOOGLE_METHODS)


def _path_ends_in(url: str, endings: tuple[str, ...]) -> bool:
    path = url.split("?", 1)[0].split("#", 1)[0]
    return path.lower().rstrip("/").endswith(endings)


def _reports_a_finished_call(body: dict[str, Any]) -> bool:
    """*body* holds the answer and a measurement of the call beside the model and its input.

    Both are asked for, and the measurement must be a number: a request may well have an
    ``output`` (a format, say) and a ``usage`` that only asks for the counts
    (``{"include": true}``).
    """
    if not any(body.get(key) for key in _ANSWER_KEYS):
        return False
    usage = body.get("usage")
    measured = [body.get(key) for key in _DURATION_KEYS]
    if isinstance(usage, dict):
        measured.extend(usage.values())
    return any(
        isinstance(value, (int, float)) and not isinstance(value, bool) for value in measured
    )


def _body_asks_a_model(url: str, read_body: Callable[[], Any]) -> bool:
    if _path_ends_in(url, _TOKENIZER_PATHS):
        return False
    asked = _model_request(read_body)
    if asked is None:
        return False
    return model_api_path(url) is not None or not _reports_a_finished_call(asked)


def _model_request(read_body: Callable[[], Any]) -> dict[str, Any] | None:
    """The body as an object when it names a model and its input, else ``None``."""
    try:
        body = read_body()
    except Exception:  # noqa: BLE001 -- e.g. a streaming body, which is never consumed
        return None
    if isinstance(body, dict):
        return body if asks_a_model(body) else None
    if isinstance(body, str):
        maybe = '"model' in body
    elif isinstance(body, (bytes, bytearray)):
        maybe = b'"model' in body
    else:
        return None
    # Most bodies name no model: do not parse them in the workload's own call.
    return model_request_in(body) if maybe else None


def note_unlisted_model_call(
    library: str, method: Any, url: str, read_body: Callable[[], Any]
) -> bool:
    """Count this request if it is a model call that nothing records; True if it was.

    *read_body* returns the body without consuming it (bytes, text, or the object a
    client will send as JSON); it may raise. Never raises.
    """
    counted = False
    with fail_open(library, MODEL_CALLS_STREAM):
        # Inside an SDK call scope the SDK hook writes the record (ADR-0305).
        if current_sdk_call_id() is None and str(method).upper() == "POST":
            if _names_a_model_method(url) or _body_asks_a_model(url, read_body):
                counted = True
                recorder = get_current_recorder()
                if recorder is not None:
                    recorder.note_drop(MODEL_CALLS_STREAM)
    return counted
