"""``nova serve`` sends the dashboard's script and style files gzip-compressed.

Only those: they are build output and hold no captured content and no caller's text.
An ``/api`` answer is never compressed (see
``tests/deploy/test_no_compressed_api_answers.py``).
"""

from __future__ import annotations

import gzip
import os
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "static-compression-token-0123456789"
SCRIPT = b"export const answer = 'forty-two';\n" * 2000
STYLE = b".row { display: flex; }\n" * 2000
PAGE = b"<!doctype html><title>console</title>" + b"<p>text</p>" * 500
GZIP = {"accept-encoding": "gzip, deflate, br"}
IDENTITY = {"accept-encoding": "identity"}


@pytest.fixture()
def static(tmp_path: Path) -> Path:
    root = tmp_path / "static"
    (root / "_astro").mkdir(parents=True)
    (root / "_astro/app.abc123.js").write_bytes(SCRIPT)
    (root / "_astro/app.abc123.css").write_bytes(STYLE)
    (root / "_astro/font.woff2").write_bytes(b"\0font" * 1000)
    (root / "index.html").write_bytes(PAGE)
    return root


@pytest.fixture()
def client(tmp_path: Path, static: Path) -> TestClient:
    app = create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "capsules",
        db_path=tmp_path / "r.db",
        static_dir=static,
    )
    return TestClient(app, base_url="http://127.0.0.1")


def _raw(client: TestClient, url: str, headers: dict[str, str], method: str = "GET"):  # type: ignore[no-untyped-def]
    """The answer and the bytes as sent: ``TestClient`` decodes ``content`` itself."""
    with client.stream(method, url, headers=headers) as answer:
        return answer, b"".join(answer.iter_raw())


@pytest.mark.parametrize(
    ("url", "body"), [("/_astro/app.abc123.js", SCRIPT), ("/_astro/app.abc123.css", STYLE)]
)
def test_a_script_or_style_file_is_sent_compressed(
    client: TestClient, url: str, body: bytes
) -> None:
    answer, sent = _raw(client, url, GZIP)
    assert answer.status_code == 200
    assert answer.headers["content-encoding"] == "gzip"
    assert answer.headers["content-length"] == str(len(sent))
    assert answer.headers["vary"] == "Accept-Encoding"
    assert "accept-ranges" not in answer.headers
    assert len(sent) < len(body) // 3
    assert gzip.decompress(sent) == body


def test_the_compressed_answer_keeps_the_type_and_the_security_headers(
    client: TestClient,
) -> None:
    plain, _ = _raw(client, "/_astro/app.abc123.js", IDENTITY)
    packed, _ = _raw(client, "/_astro/app.abc123.js", GZIP)
    for name in (
        "content-type",
        "last-modified",
        "content-security-policy",
        "x-content-type-options",
        "x-frame-options",
        "referrer-policy",
    ):
        assert packed.headers[name] == plain.headers[name], name


@pytest.mark.parametrize(
    "accept", ["", "identity", "br", "gzip;q=0", "gzip; q=0.0, br", "*;q=0", "gzip;q=junk"]
)
def test_a_client_that_does_not_take_gzip_gets_the_file_as_it_is(
    client: TestClient, accept: str
) -> None:
    answer, sent = _raw(client, "/_astro/app.abc123.js", {"accept-encoding": accept})
    assert "content-encoding" not in answer.headers
    assert answer.headers["vary"] == "Accept-Encoding"
    assert sent == SCRIPT


@pytest.mark.parametrize("accept", ["GZIP", "x-gzip", "br, *", "gzip;q=0.5"])
def test_the_other_ways_to_take_gzip_are_read(client: TestClient, accept: str) -> None:
    answer, _ = _raw(client, "/_astro/app.abc123.js", {"accept-encoding": accept})
    assert answer.headers["content-encoding"] == "gzip"


def test_a_range_is_answered_from_the_file_as_it_is(client: TestClient) -> None:
    answer, sent = _raw(client, "/_astro/app.abc123.js", {**GZIP, "range": "bytes=7-11"})
    assert answer.status_code == 206
    assert "content-encoding" not in answer.headers
    assert answer.headers["content-range"] == f"bytes 7-11/{len(SCRIPT)}"
    assert sent == SCRIPT[7:12]


def test_each_form_of_a_file_has_its_own_tag_and_can_be_revalidated(client: TestClient) -> None:
    plain, _ = _raw(client, "/_astro/app.abc123.js", IDENTITY)
    packed, _ = _raw(client, "/_astro/app.abc123.js", GZIP)
    assert packed.headers["etag"] != plain.headers["etag"]
    for first, asked in ((plain, IDENTITY), (packed, GZIP)):
        again, sent = _raw(
            client,
            "/_astro/app.abc123.js",
            {**asked, "if-none-match": first.headers["etag"]},
        )
        assert again.status_code == 304
        assert again.headers["etag"] == first.headers["etag"]
        assert again.headers["vary"] == "Accept-Encoding"
        assert sent == b""
    # The tag of the compressed form does not say the plain form is current.
    other, sent = _raw(
        client, "/_astro/app.abc123.js", {**IDENTITY, "if-none-match": packed.headers["etag"]}
    )
    assert other.status_code == 200
    assert sent == SCRIPT


def test_a_date_alone_revalidates_too(client: TestClient) -> None:
    packed, _ = _raw(client, "/_astro/app.abc123.js", GZIP)
    again, sent = _raw(
        client,
        "/_astro/app.abc123.js",
        {**GZIP, "if-modified-since": packed.headers["last-modified"]},
    )
    assert again.status_code == 304
    assert sent == b""


def test_a_head_request_names_the_compressed_length_and_sends_nothing(
    client: TestClient,
) -> None:
    got, sent = _raw(client, "/_astro/app.abc123.js", GZIP)
    head, nothing = _raw(client, "/_astro/app.abc123.js", GZIP, method="HEAD")
    assert head.headers["content-encoding"] == "gzip"
    assert head.headers["content-length"] == str(len(sent))
    assert head.headers["etag"] == got.headers["etag"]
    assert nothing == b""


def test_a_replaced_file_is_compressed_again(client: TestClient, static: Path) -> None:
    before, _ = _raw(client, "/_astro/app.abc123.js", GZIP)
    target = static / "_astro/app.abc123.js"
    target.write_bytes(b"export const answer = 'new';\n" * 2000)
    stamp = target.stat()
    os.utime(target, (stamp.st_atime + 5, stamp.st_mtime + 5))
    after, sent = _raw(client, "/_astro/app.abc123.js", GZIP)
    assert after.headers["etag"] != before.headers["etag"]
    assert gzip.decompress(sent) == target.read_bytes()


@pytest.mark.parametrize("url", ["/", "/_astro/font.woff2"])
def test_other_files_are_sent_as_they_are(client: TestClient, url: str) -> None:
    answer, _ = _raw(client, url, GZIP)
    assert answer.status_code == 200
    assert "content-encoding" not in answer.headers


def test_a_missing_script_is_still_not_found(client: TestClient) -> None:
    answer, _ = _raw(client, "/_astro/gone.js", GZIP)
    assert answer.status_code == 404
    assert "content-encoding" not in answer.headers


@pytest.mark.parametrize("url", ["/api/openapi.json", "/api/runs", "/api/version"])
def test_an_api_answer_is_never_compressed(client: TestClient, url: str) -> None:
    answer, _ = _raw(client, url, {**GZIP, "authorization": f"Bearer {TOKEN}"})
    assert answer.status_code == 200
    assert "content-encoding" not in answer.headers


def test_an_api_answer_that_ends_in_js_is_not_compressed(client: TestClient) -> None:
    answer, _ = _raw(client, "/api/runs/x.js", {**GZIP, "authorization": f"Bearer {TOKEN}"})
    assert "content-encoding" not in answer.headers


def test_nova_serve_mounts_the_same_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """``nova serve`` mounts the dashboard itself, after ``create_app``."""
    source = (Path(__file__).resolve().parents[2] / "src/novafabric/cli/serve.py").read_text(
        encoding="utf-8"
    )
    assert "DashboardStaticFiles(" in source
    assert "_StaticFiles(directory" not in source
