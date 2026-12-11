"""Bedrock body adapters recognise inference-profile ids and ARNs.

Calling a current model on Bedrock usually goes through a cross-region
inference profile (``us.anthropic.claude-...``, ``global.``, ``us-gov.``) or
an ARN in the URL path. The adapter lookup matched only bare provider-prefixed
ids, so those requests got no adapter: the wire record said
``gen_ai.request.model: "unknown"`` and a Llama ``prompt`` was not recorded as
a message. Amazon Nova bodies (routed to the Titan adapter) also lost their
``messages``, because that adapter only read Titan's ``inputText``.
"""

from __future__ import annotations

from urllib.parse import quote

import pytest

from novafabric.capture.body_adapters import _resolve_adapter_name_for_url, adapt_body

_HOST = "https://bedrock-runtime.us-east-1.amazonaws.com"


def _url(model_id: str, action: str = "invoke") -> str:
    return f"{_HOST}/model/{quote(model_id, safe='')}/{action}"


@pytest.mark.parametrize(
    ("model_id", "adapter"),
    [
        ("us.anthropic.claude-sonnet-4-20250514-v1:0", "aws.bedrock.anthropic"),
        ("eu.anthropic.claude-3-7-sonnet-20250219-v1:0", "aws.bedrock.anthropic"),
        ("apac.anthropic.claude-3-5-sonnet-20241022-v2:0", "aws.bedrock.anthropic"),
        ("global.anthropic.claude-sonnet-4-5-20250929-v1:0", "aws.bedrock.anthropic"),
        ("us-gov.anthropic.claude-3-5-sonnet-20240620-v1:0", "aws.bedrock.anthropic"),
        ("us.meta.llama3-2-90b-instruct-v1:0", "aws.bedrock.llama"),
        ("us.amazon.nova-pro-v1:0", "aws.bedrock.titan"),
        (
            "arn:aws:bedrock:us-east-1::foundation-model/anthropic.claude-3-haiku-20240307-v1:0",
            "aws.bedrock.anthropic",
        ),
        (
            "arn:aws:bedrock:us-east-1:111122223333:inference-profile/"
            "us.anthropic.claude-3-5-haiku-20241022-v1:0",
            "aws.bedrock.anthropic",
        ),
    ],
)
def test_profile_ids_and_arns_route_to_the_provider_adapter(model_id: str, adapter: str) -> None:
    assert _resolve_adapter_name_for_url(_url(model_id)) == adapter
    assert _resolve_adapter_name_for_url(_url(model_id, "converse")) == adapter


@pytest.mark.parametrize(
    "model_id",
    [
        "us.unknown.brand-foo-v1",
        "arn:aws:bedrock:us-east-1:111122223333:application-inference-profile/a1b2c3",
        "toolongprefix.anthropic.claude-3",
    ],
)
def test_no_adapter_without_a_known_provider_behind_the_prefix(model_id: str) -> None:
    assert _resolve_adapter_name_for_url(_url(model_id)) is None


def test_an_inference_profile_request_records_its_model_id() -> None:
    model_id = "us.anthropic.claude-sonnet-4-20250514-v1:0"
    body = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 64}
    adapted = adapt_body(body, url=_url(model_id))
    assert adapted["model"] == model_id
    assert adapted["messages"] == body["messages"]
    assert adapted["max_tokens"] == 64


def test_a_llama_prompt_through_a_profile_becomes_a_message() -> None:
    adapted = adapt_body({"prompt": "hello"}, url=_url("us.meta.llama3-2-90b-instruct-v1:0"))
    assert adapted["messages"] == [{"role": "user", "content": "hello"}]


def test_nova_messages_are_kept() -> None:
    messages = [{"role": "user", "content": [{"text": "hi"}]}]
    adapted = adapt_body(
        {"schemaVersion": "messages-v1", "messages": messages},
        url=_url("amazon.nova-pro-v1:0"),
    )
    assert adapted["model"] == "amazon.nova-pro-v1:0"
    assert adapted["messages"] == messages


def test_titan_input_text_still_wins() -> None:
    adapted = adapt_body({"inputText": "hi"}, url=_url("amazon.titan-text-express-v1"))
    assert adapted["messages"] == [{"role": "user", "content": "hi"}]
