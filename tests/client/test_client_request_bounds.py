"""An id stays inside its own path segment, and every failure is a client error."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
import pytest

from novafabric.client import (
    NovaFabricClient,
    NovaFabricConfigError,
    NovaFabricTransportError,
)
from novafabric.client._client import _zip_directory


@pytest.mark.parametrize("bad", ["", ".", ".."])
def test_an_id_that_is_no_path_segment_sends_nothing(bad: str) -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    client = NovaFabricClient("http://x/v0", transport=httpx.MockTransport(handler))
    for call in (
        lambda: client.get_capsule(bad),
        lambda: client.get_asset(bad),
        lambda: client.submit_score(bad, {}),
    ):
        with pytest.raises(NovaFabricConfigError):
            call()
    assert sent == []


def test_an_id_with_dots_and_slashes_stays_one_segment() -> None:
    paths: list[bytes] = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.raw_path)
        return httpx.Response(200, json={"run_id": "..."})

    client = NovaFabricClient("http://x/v0", transport=httpx.MockTransport(handler))
    client.get_capsule("...")
    client.get_capsule("../a")
    assert paths == [b"/v0/capsules/...", b"/v0/capsules/..%2Fa"]


def test_an_undecodable_body_is_a_transport_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"Content-Encoding": "gzip"}, content=iter([b"not gzip"])
        )

    client = NovaFabricClient("http://x/v0", transport=httpx.MockTransport(handler))
    with pytest.raises(NovaFabricTransportError) as caught:
        client.health()
    assert isinstance(caught.value.cause, httpx.DecodingError)


def test_an_unparsable_base_url_is_a_config_error() -> None:
    with pytest.raises(NovaFabricConfigError):
        NovaFabricClient("http://x:abc/v0").list_capsules()


@pytest.mark.parametrize("spelling", [".", ".."])
def test_a_dot_directory_is_packed_under_its_real_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: str
) -> None:
    capsule = tmp_path / "cap"
    (capsule / "sub").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: cap\n")
    monkeypatch.chdir(capsule if spelling == "." else capsule / "sub")
    names = zipfile.ZipFile(io.BytesIO(_zip_directory(Path(spelling)))).namelist()
    assert names == ["cap/capsule.yaml"]
