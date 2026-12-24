"""The shared credential names, as the guards that refuse a field by name read them."""

from __future__ import annotations

import pytest

from novafabric.capture._credential_names import credential_name_in
from novafabric.capture._url_params import NESTED_CREDENTIAL_PARAMS


@pytest.mark.parametrize("name", NESTED_CREDENTIAL_PARAMS)
def test_every_shared_name_matches_in_any_spelling(name: str) -> None:
    camel = name.replace("-", "_").title().replace("_", "")
    for spelling in (name, name.upper(), name.replace("_", "-"), camel):
        assert credential_name_in(spelling), spelling


@pytest.mark.parametrize(
    "name", ["db_passphrase", "accessKeyId", "HTTP_X_ACCESS_KEY", "pwd_hint", "ｐｗｄ"]
)
def test_a_shared_name_inside_a_longer_one_matches(name: str) -> None:
    assert credential_name_in(name)


@pytest.mark.parametrize(
    "name",
    ["", "key", "code", "design", "access_keyspace", "access_keys", "signature_algorithm",
     "sig_count", "total_tokens", "prompt_tokens", "status_code", "cache_key"],
)
def test_ordinary_names_do_not_match(name: str) -> None:
    assert credential_name_in(name) is None


def test_a_name_ordinary_for_the_caller_is_skipped() -> None:
    ordinary = frozenset({"token", "sig", "signature"})
    assert credential_name_in("token_id", ordinary=ordinary) is None
    assert credential_name_in("signature", ordinary=ordinary) is None
    assert credential_name_in("access_token", ordinary=ordinary) == "access_token"
    assert credential_name_in("x-amz-signature", ordinary=ordinary) == "x-amz-signature"
