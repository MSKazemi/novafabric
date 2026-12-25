"""``POST /api/otlp/v1/traces`` says how many attributes it left out, and which keys."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

AUTH = "serve-token-" + "for-left-out-tests"
#: Built from two pieces: push protection reads a literal as a real token.
SECRET = "ghp_" + "a1B2" * 9
SPLIT = "NOVA_OTLP_SPLIT_TRACES"


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.delenv(SPLIT, raising=False)
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    path = tmp_path / "runs"
    path.mkdir()
    return path


def _span(trace: str, *keys: str) -> dict[str, Any]:
    return {
        "name": "chat",
        "traceId": trace * 16,
        "spanId": "0a" * 8,
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            {"key": key, "value": {"stringValue": "v"}}
            for key in ("gen_ai.request.model", *keys)
        ],
    }


def _post(base: Path, tmp_path: Path, *spans: dict[str, Any]) -> dict[str, Any]:
    client = TestClient(
        create_app(token=AUTH, capsule_dir=base, db_path=tmp_path / "r.db"),
        raise_server_exceptions=False,
    )
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}
    response = client.post(
        "/api/otlp/v1/traces",
        content=json.dumps(payload).encode(),
        headers={
            "Host": "127.0.0.1:4321",
            "Authorization": f"Bearer {AUTH}",
            "Content-Type": "application/json",
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_the_response_and_the_capsule_say_the_same(base: Path, tmp_path: Path) -> None:
    body = _post(base, tmp_path, _span("ab", "server.address", f"header.{SECRET}"))

    manifest = yaml.safe_load(
        (base / body["capsule_id"] / "capsule.yaml").read_text(encoding="utf-8")
    )
    assert body["attributes_dropped"] == 2
    assert len(body["dropped_attribute_keys"]) == 2
    assert SECRET not in json.dumps(body)
    assert manifest["metadata"]["otlp.attributes_dropped"] == "2"
    assert (
        json.loads(manifest["metadata"]["otlp.dropped_attribute_keys"])
        == body["dropped_attribute_keys"]
    )


def test_a_response_with_nothing_left_out_has_neither_field(base: Path, tmp_path: Path) -> None:
    body = _post(base, tmp_path, _span("ab"))

    assert "attributes_dropped" not in body
    assert "dropped_attribute_keys" not in body


def test_the_response_covers_every_capsule_of_a_split_request(
    base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SPLIT, "1")

    body = _post(
        base, tmp_path, _span("ab", "a.one", "a.shared"), _span("cd", "a.shared", "a.two")
    )

    assert len(body["capsules"]) == 2
    assert body["attributes_dropped"] == 4
    assert body["dropped_attribute_keys"] == ["a.one", "a.shared", "a.two"]


# ── the other key lists of the response ──────────────────────────────────────


def _span_with(trace: str, attributes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    span = _span(trace)
    span["attributes"] += [{"key": key, "value": value} for key, value in attributes.items()]
    return span


#: A number is kept under ``otlp.unmapped``; a string of an unknown key is withheld.
KEY_LISTS = {
    "unmapped_attribute_keys": {"intValue": "1"},
    "content_fields_withheld": {"stringValue": "v"},
}


@pytest.mark.parametrize("field", KEY_LISTS)
def test_a_secret_in_a_key_is_not_in_the_response(
    field: str, base: Path, tmp_path: Path
) -> None:
    body = _post(base, tmp_path, _span_with("ab", {f"gen_ai.{SECRET}": KEY_LISTS[field]}))

    assert SECRET not in json.dumps(body)
    assert len(body[field]) == 1 and body[field][0].startswith("gen_ai.")


@pytest.mark.parametrize("field", KEY_LISTS)
def test_the_key_lists_of_the_response_are_bounded(
    field: str, base: Path, tmp_path: Path
) -> None:
    keys = {f"gen_ai.k{number:03d}": KEY_LISTS[field] for number in range(99)}
    keys["gen_ai.a" + "k" * 400] = KEY_LISTS[field]

    body = _post(base, tmp_path, _span_with("ab", keys))

    assert len(body[field]) == 32
    assert len(body[field][0]) == 256 and body[field][0].endswith("…")
    assert body[field][1] == "gen_ai.k000"
    assert body[field][-1] == "and 69 more"


@pytest.mark.parametrize("field", KEY_LISTS)
def test_a_key_of_two_capsules_is_listed_once(
    field: str, base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SPLIT, "1")
    value = KEY_LISTS[field]

    body = _post(
        base,
        tmp_path,
        _span_with("ab", {"gen_ai.one": value, "gen_ai.shared": value}),
        _span_with("cd", {"gen_ai.shared": value, "gen_ai.two": value}),
    )

    assert body[field] == ["gen_ai.one", "gen_ai.shared", "gen_ai.two"]
