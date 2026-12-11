"""A token-count request is forwarded, but it is not a model call: nothing was generated."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture.capsule import CapsuleWriter
from novafabric.proxy.api_proxy import ApiProxy

RUN_ID = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


@pytest.mark.parametrize(("upstream", "path"), [
    ("https://api.anthropic.com", "/v1/messages/count_tokens"),
    ("https://api.anthropic.com", "/v1/messages/count_tokens?beta=true"),
    ("https://api.openai.com", "/v1/responses/input_tokens"),
])
def test_a_token_count_is_relayed_and_not_recorded(
    tmp_path: Path, upstream: str, path: str,
) -> None:
    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path)
    writer.open()
    proxy = ApiProxy(listen_host="127.0.0.1", listen_port=0, upstream_url=upstream,
                     writer=writer, parent_span_id="0" * 16)
    response = MagicMock(status_code=200, content=b'{"input_tokens": 12}',
                         headers={"content-type": "application/json"})

    with patch("httpx.Client.post", return_value=response) as post:
        status, body, _ = proxy.serve_one_request_for_test(
            method="POST", path=path, headers={}, body=b'{"model": "m", "messages": []}')

    assert post.call_count == 1
    assert (status, body) == (200, b'{"input_tokens": 12}')
    assert (tmp_path / RUN_ID / "model-calls.jsonl").read_text() == ""
