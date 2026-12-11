"""A credential in a request URL's userinfo is never copied into a capsule.

``https://user:secret@gateway/v1`` keeps the password in the URL a client sends
(``requests`` keeps it in ``PreparedRequest.url``). ``network_events.jsonl`` and
the SDK error extension recorded that URL verbatim, and no secret-scanner rule
matches a low-entropy password there, so it reached the finished capsule.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder
from novafabric.capture.events import NetworkEvent, url_without_userinfo
from novafabric.capture.hooks import _requests
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.capture.hooks._sdk_errors import describe_sdk_error
from novafabric.capture.ui import UiRecorder

_SECRET = "hunter2pw"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (f"https://alice:{_SECRET}@gw.example/v1/chat", "https://gw.example/v1/chat"),
        (f"https://{_SECRET}@gw.example:8443/v1", "https://gw.example:8443/v1"),
        (f"http://a:b@c:{_SECRET}@gw.example/x", "http://gw.example/x"),  # last @ wins
        ("https://alice:pw@[::1]:8080/v1?k=v", "https://[::1]:8080/v1?k=v"),
    ],
)
def test_userinfo_is_removed(url: str, expected: str) -> None:
    assert url_without_userinfo(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "https://api.openai.com/v1/chat/completions",
        "https://gw.example/v1?email=a@b.example",  # an @ in the query is not userinfo
        "https://gw.example/users/a@b.example/x",  # nor one in the path
        "https://gw.example#frag@x",
        "mailto:someone@example.com",  # no authority at all
        "",
        "not a url @ all",
    ],
)
def test_a_url_without_userinfo_is_unchanged(url: str) -> None:
    assert url_without_userinfo(url) == url


def _event(url: str) -> NetworkEvent:
    return NetworkEvent(
        run_id="r", capsule_id="r", timestamp_utc="2026-12-11T00:00:00Z",
        method="POST", url=url, host="gw.example", library="requests",
    )


def test_network_event_never_holds_the_credential() -> None:
    event = _event(f"https://alice:{_SECRET}@gw.example/v1/chat?api-version=1")
    assert event.url == "https://gw.example/v1/chat?api-version=1"
    assert _SECRET not in json.dumps(event.model_dump())


def test_recorded_network_event_line_never_holds_the_credential(tmp_path: Path) -> None:
    recorder = EventRecorder(capsule_dir=tmp_path, run_id="r-1", capsule_id="r-1")
    recorder.record_network_event(
        method="POST",
        url=f"https://alice:{_SECRET}@gw.example/v1/chat",
        host="gw.example",
        library="requests",
    )
    text = (tmp_path / "network_events.jsonl").read_text()
    assert _SECRET not in text and "alice" not in text
    assert json.loads(text.splitlines()[0])["url"] == "https://gw.example/v1/chat"
    assert recorder.drop_counts == {}


class _GatewayError(Exception):
    def __init__(self, url: str) -> None:
        super().__init__("bad gateway")
        self.request = SimpleNamespace(method="POST", url=url)


def test_sdk_error_request_url_drops_userinfo_and_query() -> None:
    info = describe_sdk_error(
        _GatewayError(f"https://alice:{_SECRET}@gw.example/v1/chat?key=abc#f"), "openai"
    )
    assert info["request_url"] == "https://gw.example/v1/chat"
    assert _SECRET not in json.dumps(info)


def test_sdk_error_request_url_without_userinfo_is_unchanged_but_for_the_query() -> None:
    info = describe_sdk_error(_GatewayError("https://gw.example:8443/v1/chat?x=1"), "openai")
    assert info["request_url"] == "https://gw.example:8443/v1/chat"


_GATEWAY = f"https://alice:{_SECRET}@api.openai.com/v1/chat/completions"
_PLAIN = "https://api.openai.com/v1/chat/completions"


def test_model_call_endpoint_leaves_out_userinfo() -> None:
    attrs = extract_request_attributes({}, url=_GATEWAY, gen_ai_system="openai")
    assert attrs["endpoint"] == _PLAIN


def test_requests_hook_model_call_record_leaves_out_userinfo(tmp_path: Path) -> None:
    writer = CapsuleWriter(run_id="01HXURLUSERINFO00000000000", base_dir=tmp_path)
    writer.open()
    hook = _requests.RequestsHook(writer, "0" * 16)
    prepared = SimpleNamespace(url=_GATEWAY, body=b"{}", method="POST", headers={})
    response = MagicMock(status_code=200)
    hook._wrapped_send(prepared, original=MagicMock(return_value=response))

    lines = (writer.capsule_dir / "model-calls.jsonl").read_text()
    assert _SECRET not in lines and "alice" not in lines
    assert json.loads(lines.splitlines()[0])["endpoint"] == _PLAIN


def test_ui_action_url_leaves_out_userinfo() -> None:
    action = UiRecorder().record_action("navigate", url=_GATEWAY)
    assert action is not None
    assert action.url == _PLAIN
