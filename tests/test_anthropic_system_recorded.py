"""Anthropic's top-level ``system`` is part of the recorded request.

It becomes a leading ``system`` message in ``gen_ai.request.messages`` on the
SDK hook, the wire extractor and ``nova api-proxy``. Mocked replay answers by
position, so a capsule recorded with or without it serves the same request.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from _mocked_replay_agent import write_fake_anthropic

from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.capture.secrets import SecretScannerV0
from novafabric.proxy.api_proxy import ApiProxy
from novafabric.replay._dispatcher import MockModelDispatcher

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"
URL = "https://api.anthropic.com/v1/messages"
USER = {"role": "user", "content": "hi"}
BLOCKS = [{"type": "text", "text": "Be brief.", "cache_control": {"type": "ephemeral"}}]


def _writer(tmp_path: Path) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    return writer


def _record(tmp_path: Path) -> dict[str, Any]:
    (line,) = (tmp_path / RUN_ID / "model-calls.jsonl").read_text().splitlines()
    return json.loads(line)


@pytest.mark.parametrize("system", ["Be brief.", BLOCKS])
def test_the_wire_extractor_records_system_first(system: Any) -> None:
    attrs = extract_request_attributes(
        {"model": "m", "system": system, "messages": [USER]}, url=URL)

    assert attrs["gen_ai.request.messages"] == [{"role": "system", "content": system}, USER]


@pytest.mark.parametrize("system", ["", [], None, object()])
def test_an_absent_or_unset_system_adds_no_message(system: Any) -> None:
    attrs = extract_request_attributes(
        {"model": "m", "system": system, "messages": [USER]}, url=URL)

    assert attrs["gen_ai.request.messages"] == [USER]


@pytest.mark.parametrize("fail", [False, True])
def test_the_sdk_hook_records_system(tmp_path: Path, fail: bool) -> None:
    hook = AnthropicHook(_writer(tmp_path), "0" * 16)

    def create(**_: Any) -> Any:
        if fail:
            raise RuntimeError("boom")
        return None

    kwargs = {"model": "m", "system": "Be brief.", "messages": [USER], "max_tokens": 5}
    if fail:
        with pytest.raises(RuntimeError):
            hook._intercept(create, **kwargs)
    else:
        hook._intercept(create, **kwargs)

    assert _record(tmp_path)["gen_ai.request.messages"] == [
        {"role": "system", "content": "Be brief."}, USER]


def test_api_proxy_records_system(tmp_path: Path) -> None:
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0,
                     upstream_url="https://api.anthropic.com", writer=_writer(tmp_path),
                     parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=b"{}",
                         headers={"content-type": "application/json"})
    body = {"model": "m", "system": "Be brief.", "messages": [USER]}
    with patch("httpx.Client.post", return_value=response):
        proxy.serve_one_request_for_test(method="POST", path="/v1/messages", headers={},
                                         body=json.dumps(body).encode())

    assert _record(tmp_path)["gen_ai.request.messages"] == [
        {"role": "system", "content": "Be brief."}, USER]


def test_a_secret_in_system_is_redacted_like_one_in_a_message(tmp_path: Path) -> None:
    secret = "sk-ant-api03-" + "Ab1_" * 24
    writer = _writer(tmp_path)
    writer.append_model_call(extract_request_attributes(
        {"model": "m", "system": f"key {secret}", "messages": [USER]}, url=URL))

    SecretScannerV0(tmp_path / RUN_ID, RUN_ID).scan_and_redact()

    stored = _record(tmp_path)["gen_ai.request.messages"][0]
    assert stored["role"] == "system"
    assert secret not in stored["content"]


@pytest.mark.parametrize("recorded", [
    [USER],  # a capsule written before system was recorded
    [{"role": "system", "content": "Be brief."}, USER],
], ids=["old", "new"])
def test_mocked_replay_serves_old_and_new_capsules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded: list[Any]
) -> None:
    monkeypatch.syspath_prepend(str(write_fake_anthropic(tmp_path)))
    for name in [n for n in sys.modules if n.split(".")[0] == "anthropic"]:
        monkeypatch.delitem(sys.modules, name)
    anthropic = importlib.import_module("anthropic")
    record = {
        "model_call_id": "01HXAY7M5JZ8R7K4P9DPBYK2WY",
        "status": "success",
        "gen_ai.system": "anthropic",
        "gen_ai.request.model": "m",
        "gen_ai.request.messages": recorded,
        "gen_ai.response.model": "m",
        "gen_ai.response.choices": [{
            "index": 0, "message": {"role": "assistant", "content": "hello"},
            "finish_reason": "stop"}],
    }
    dispatcher = MockModelDispatcher([record], divergence_policy="fail")
    dispatcher.install()
    try:
        reply = anthropic.resources.messages.Messages().create(
            model="m", max_tokens=5, system="Be brief.", messages=[USER])
    finally:
        dispatcher.uninstall()
        for name in [n for n in sys.modules if n.split(".")[0] == "anthropic"]:
            del sys.modules[name]

    assert reply.content[0].text == "hello"
