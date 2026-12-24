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

A call through ``nova api-proxy`` is to such a host too, and the proxy records it. The
count is taken back when the answer shows that a proxy of this same capsule has taken the
call over (:data:`PROXY_ACCOUNT_HEADER`). Nothing less will do: a call to any other
loopback address, or to a proxy that records into another capsule, still counts, and so
does one that got no answer.

Also not counted: a body that cannot be read without consuming it, that is not JSON or that
is over :data:`~novafabric.capture._model_request.MAX_JUDGED_BODY`, on any other path; a
request with no model in its body on a path not listed here; any method but ``POST``; a
websocket or gRPC; ``http.client`` used directly; a program that is not Python.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from novafabric.capture._model_request import (
    asks_a_model,
    model_api_path,
    model_request_in,
)
from novafabric.capture.event_recorder import EventRecorder, get_current_recorder
from novafabric.capture.hooks._fail_open import MODEL_CALLS_STREAM, fail_open
from novafabric.capture.record_roles import current_sdk_call_id
from novafabric.capture.workload_health import answered_by_own_proxy

#: The response header with which ``nova api-proxy`` says that the call is recorded, or
#: counted as missing, in the capsule of the capture it runs in. Its value is the proxy's
#: token (:class:`~novafabric.capture.workload_health.ProxyAccounts`).
PROXY_ACCOUNT_HEADER = "x-novafabric-proxy-account"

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


class UnlistedCall:
    """A request counted as a missing model call, until its answer says otherwise."""

    def __init__(self, recorder: EventRecorder | None) -> None:
        self._recorder = (
            recorder.hold_drop(MODEL_CALLS_STREAM) if recorder is not None else None
        )
        #: The client's response, or the exception it raised.
        self.answer: Any = None

    def settle(self) -> None:
        """Take the count back if our own proxy accounts for the call. Never raises."""
        recorder = self._recorder
        if recorder is None:
            return
        try:
            accounted = answered_by_own_proxy(recorder.capsule_dir, _account(self.answer))
        except Exception:  # noqa: BLE001 -- an odd response object: the count stands
            accounted = False
        if accounted:
            recorder.take_back_drop(MODEL_CALLS_STREAM)
        else:
            recorder.warn_dropped(MODEL_CALLS_STREAM)


def _account(answer: Any) -> Any:
    """The proxy's token on a response, or on the response an exception carries."""
    headers = getattr(answer, "headers", None)
    if headers is None:
        headers = getattr(getattr(answer, "response", None), "headers", None)
    return None if headers is None else headers.get(PROXY_ACCOUNT_HEADER)


@contextmanager
def answering(call: UnlistedCall | None) -> Iterator[UnlistedCall]:
    """Around the send of a request :func:`note_unlisted_model_call` judged: the caller
    puts the response in ``answer``. A call that was not counted needs nothing."""
    sent = call if call is not None else UnlistedCall(None)
    try:
        yield sent
    except BaseException as exc:
        sent.answer = exc
        raise
    finally:
        sent.settle()
        sent.answer = None  # an exception must not keep its own frames alive


def note_unlisted_model_call(
    library: str, method: Any, url: str, read_body: Callable[[], Any]
) -> UnlistedCall | None:
    """Count this request if it is a model call that nothing records, and return it.

    *read_body* returns the body without consuming it (bytes, text, or the object a
    client will send as JSON); it may raise. Never raises. Send the request inside
    :func:`answering`, which takes the count back when our own proxy recorded the call.
    """
    counted = None
    with fail_open(library, MODEL_CALLS_STREAM):
        # Inside an SDK call scope the SDK hook writes the record (ADR-0305).
        if current_sdk_call_id() is None and str(method).upper() == "POST":
            if _names_a_model_method(url) or _body_asks_a_model(url, read_body):
                counted = UnlistedCall(get_current_recorder())
    return counted
