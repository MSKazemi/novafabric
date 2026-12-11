# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The content bridge applies each ADR-0009 rule the way the capsule sealer does.

A rule with ``secret_group`` (``aws-secret-access-key``) redacts only the value;
the key name that anchors it stays. The bridge used to replace the whole match,
so the emitted span lost the key name and its ``hash`` placeholder covered the
key name too, disagreeing with the capsule's redaction proof.
"""

from __future__ import annotations

import hashlib

import pytest

from novafabric.capture.secrets import redact_secrets_in_text
from novafabric.otel.content_bridge import bridge_messages, redact_text

# Built at runtime: 40 characters of the AWS secret-key alphabet, no real key.
_AWS_SECRET = "wJalr" + "x" * 30 + "/K7MD"
_HF_TOKEN = "hf_" + "a" * 40


def test_secret_group_rule_keeps_the_key_name() -> None:
    out = redact_text(f"export AWS_SECRET_ACCESS_KEY={_AWS_SECRET}")
    assert out == "export AWS_SECRET_ACCESS_KEY=[REDACTED:aws-secret-access-key]"
    assert _AWS_SECRET not in out


def test_hash_strategy_hashes_the_secret_alone() -> None:
    out = redact_text(f"aws_secret_access_key: {_AWS_SECRET}", strategy="hash")
    first8 = hashlib.sha256(_AWS_SECRET.encode()).hexdigest()[:8]
    assert out == f"aws_secret_access_key: [REDACTED:aws-secret-access-key:sha256:{first8}]"


def test_bridge_output_matches_the_sealer_mask_on_mixed_text() -> None:
    text = (
        f"key {_HF_TOKEN} and --aws-secret-access-key {_AWS_SECRET} "
        "and sha256:" + "ab" * 32 + " stays"
    )
    assert redact_text(text) == redact_secrets_in_text(text)
    assert _HF_TOKEN not in redact_text(text)
    assert _AWS_SECRET not in redact_text(text)


def test_bridged_message_keeps_context_and_drops_the_secret() -> None:
    out = bridge_messages(
        [{"role": "user", "content": f"AWS_SECRET_ACCESS_KEY={_AWS_SECRET}"}],
        enabled=True,
    )
    assert out == [
        {"role": "user", "content": "AWS_SECRET_ACCESS_KEY=[REDACTED:aws-secret-access-key]"}
    ]


def test_text_without_secrets_is_unchanged() -> None:
    plain = "no secrets here, only a commit " + "0123456789abcdef" * 2 + "01234567"
    assert redact_text(plain) == plain


def test_unknown_strategy_still_raises_on_a_match() -> None:
    with pytest.raises(ValueError, match="unknown strategy"):
        redact_text(_HF_TOKEN, strategy="shred")
