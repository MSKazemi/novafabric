"""Text taken from a request is bounded before the costly part of handling it.

The tests count the characters a step is given, not time.
"""

from __future__ import annotations

import json
import logging
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("fastapi")
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric import _safe_path  # noqa: E402
from novafabric.query.parser import QueryParseError, build_plan  # noqa: E402
from novafabric.serve import paths, safe_errors  # noqa: E402
from novafabric.serve.app import _iso_period, _utc_bound, create_app  # noqa: E402
from novafabric.support_bundle import _redact as ruleset  # noqa: E402

TOKEN = "request-text-bound-token-0123456789abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PASSWORD = "S3cretPw-7731"
LONG = 200_000
MANY_SEGMENTS = "a/" * (paths.MAX_PATH_SEGMENTS + 1)


@pytest.fixture
def redacted_chars(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The length of each line that is handed to the redaction rules."""
    seen: list[int] = []
    redact_line = ruleset.redact_line

    def counting(line: str) -> str:
        seen.append(len(line))
        return redact_line(line)

    monkeypatch.setattr(ruleset, "redact_line", counting)
    return seen


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    (tmp_path / "runs").mkdir()
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    with TestClient(app, base_url="http://127.0.0.1") as c:
        yield c


# --- error text ---------------------------------------------------------------


def test_error_text_of_ordinary_length_is_logged_whole() -> None:
    text = "\n".join(f"line {i}" for i in range(200))
    assert safe_errors._redact(text) == text


def test_long_error_text_is_cut_before_redaction(redacted_chars: list[int]) -> None:
    text = "\n".join(["first", *(["y" * 99] * 5_000), "last"])
    out = safe_errors._redact(text)
    assert sum(redacted_chars) <= safe_errors.MAX_REDACTED_CHARS
    assert out.startswith("first\n") and out.endswith("\nlast")
    assert "characters left out" in out


@pytest.mark.parametrize("ending", ["", "\n", "\nlast"])
def test_a_line_too_long_to_redact_is_left_out_whole(
    ending: str, redacted_chars: list[int]
) -> None:
    out = safe_errors._redact("x" * LONG + ending)
    assert "xx" not in out
    assert f"{LONG:,}" in out or "characters left out" in out
    assert sum(redacted_chars) <= safe_errors.MAX_REDACTED_CHARS


@pytest.mark.parametrize(
    "secret",
    [
        f"postgresql://nova:{PASSWORD}@db.example:5432/nova",
        f'password="{PASSWORD} {PASSWORD}"',
        f"Authorization: Bearer {PASSWORD}{PASSWORD}",
        "ghp_" + "S3cretPw" * 4,
    ],
)
def test_a_cut_never_leaves_part_of_a_secret(
    monkeypatch: pytest.MonkeyPatch, secret: str
) -> None:
    """The secret stands across each place where the text could be cut."""
    monkeypatch.setattr(safe_errors, "MAX_REDACTED_CHARS", 512)
    half = 256
    for shift in range(-len(secret) - 2, 3):
        for lead in ("\n", " "):  # on a line of its own, or inside a long one
            before = "z" * (half + shift) + lead + secret
            after = secret + lead + "z" * (half + shift)
            for text in (before + "\n" + "z" * 600, "z" * 600 + "\n" + after):
                out = safe_errors._redact(text)
                assert "S3cr" not in out and "retPw" not in out, (shift, lead)


def test_a_cut_traceback_still_names_the_exception_type() -> None:
    try:
        raise ValueError("x" * LONG)
    except ValueError as exc:
        out = safe_errors.redacted_exception_text(exc)
    assert "Traceback (most recent call last)" in out
    assert out.endswith("ValueError")
    assert "xxx" not in out


def test_withheld_text_is_cut_too(
    caplog: pytest.LogCaptureFixture, redacted_chars: list[int]
) -> None:
    with caplog.at_level(logging.ERROR, logger="novafabric.serve.safe_errors"):
        safe_errors.withheld_text("x" * LONG, where="x")
    assert "characters left out" in caplog.text
    assert sum(redacted_chars) <= safe_errors.MAX_REDACTED_CHARS


# A made-up key, put together here so that no scanner takes this file for a leak.
BEGIN_KEY = "-----BEGIN " + "PRIVATE KEY-----"
END_KEY = "-----END " + "PRIVATE KEY-----"
KEY_BODY = [f"{'S3cr' * 15}{i:04d}" for i in range(20)]
PEM = "\n".join([BEGIN_KEY, *KEY_BODY, END_KEY])


@pytest.mark.parametrize("pem", [PEM, "\n".join([BEGIN_KEY, *KEY_BODY])], ids=["whole", "no end"])
def test_a_private_key_in_an_error_is_not_logged(pem: str) -> None:
    try:
        raise ValueError(f"cannot load the key:\n{pem}")
    except ValueError as exc:
        out = safe_errors.redacted_exception_text(exc)
    assert "S3cr" not in out
    assert "ValueError: cannot load the key:" in out


def test_a_private_key_without_an_end_does_not_hide_the_exception_type() -> None:
    try:
        try:
            raise ValueError("\n".join([BEGIN_KEY, *KEY_BODY]))
        except ValueError as cause:
            raise KeyError("signing key") from cause
    except KeyError as exc:
        out = safe_errors.redacted_exception_text(exc)
    assert "S3cr" not in out
    assert out.endswith("KeyError")


def test_a_cut_never_leaves_part_of_a_private_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """The key stands across each place where the text could be cut."""
    monkeypatch.setattr(safe_errors, "MAX_REDACTED_CHARS", 4_096)
    half = 2_048
    filler = "\n".join(["z" * 99] * 60)
    for shift in range(-len(PEM) - 70, 71, 7):
        padding = "z" * (half + shift)
        for text in (f"{padding}\n{PEM}\n{filler}", f"{filler}\n{PEM}\n{padding}"):
            out = safe_errors._redact(text)
            assert "S3cr" not in out, shift


# --- dates --------------------------------------------------------------------


@pytest.mark.parametrize("value", ["x" * LONG, "2" * 65, "Z" * LONG])
def test_a_long_date_is_refused_without_repeating_it(value: str) -> None:
    with pytest.raises(ValueError) as refused:
        _utc_bound(value)
    assert len(str(refused.value)) < 100
    with pytest.raises(HTTPException) as answered:
        _iso_period(f"{value}/2026-01-01")
    assert answered.value.status_code == 422


def test_an_ordinary_date_is_still_read() -> None:
    bound = _utc_bound("2026-01-02T03:04:05.123456+05:30")
    assert bound is not None and bound.isoformat() == "2026-01-01T21:34:05.123456+00:00"


@pytest.mark.parametrize("field", ["from_date", "to_date"])
def test_the_ai_act_export_refuses_a_long_date(
    client: TestClient, redacted_chars: list[int], field: str
) -> None:
    answer = client.post(
        "/api/compliance/euaiact/export", headers=AUTH, json={field: "x" * LONG}
    )
    assert answer.status_code == 422
    assert "invalid date format" in answer.json()["detail"]
    assert sum(redacted_chars) <= safe_errors.MAX_REDACTED_CHARS


# --- paths --------------------------------------------------------------------


@pytest.mark.parametrize(
    "candidate",
    [
        "a" * (paths.MAX_PATH_CHARS + 1),
        "a" + "/" * paths.MAX_PATH_CHARS,
        "~" + "a" * paths.MAX_PATH_CHARS,
        MANY_SEGMENTS,
        "/" + MANY_SEGMENTS,
    ],
)
def test_an_overlong_path_is_refused_before_it_is_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, candidate: str
) -> None:
    def unexpected(self: Path, *args: Any, **kwargs: Any) -> Path:
        raise AssertionError("resolved")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "resolve", unexpected)
        with pytest.raises(paths.InvalidRequestPathError) as refused:
            paths.confine(candidate, [tmp_path])
    assert "aaa" not in str(refused.value) and "a/a" not in str(refused.value)


def test_a_path_at_the_limits_is_still_accepted(tmp_path: Path) -> None:
    deep = "/".join(["a"] * paths.MAX_PATH_SEGMENTS)
    assert paths.confine(deep, [tmp_path]) == tmp_path / deep


@pytest.mark.parametrize(
    ("method", "route", "field"),
    [
        ("GET", "/api/compliance/audit/map", "profile"),
        ("GET", "/api/compliance/audit/coverage", "profile"),
        ("POST", "/api/compliance/audit/bundle", "profile"),
        ("GET", "/api/assure/x", "capsule_path"),
        ("POST", "/api/kg/detect", "capsule_path"),
        ("POST", "/api/policy/test", "bundle_path"),
    ],
)
def test_a_read_route_refuses_a_path_with_too_many_segments(
    client: TestClient, method: str, route: str, field: str
) -> None:
    sent: dict[str, Any] = (
        {"params": {field: MANY_SEGMENTS}} if method == "GET" else {"json": {field: MANY_SEGMENTS}}
    )
    answer = client.request(method, route, headers=AUTH, **sent)
    assert answer.status_code == 400, answer.text
    assert "a/a" not in answer.text


@pytest.mark.parametrize("value", ["x" * LONG, "2" * 5_000 + "d", "P" + "2" * 5_000 + "D"])
@pytest.mark.parametrize("clause", ["since", "until"])
def test_a_long_query_date_is_refused_without_repeating_it(clause: str, value: str) -> None:
    with pytest.raises(QueryParseError) as refused:
        build_plan(select="count()", **{clause: value})
    assert clause in str(refused.value) and len(str(refused.value)) < 100


@pytest.mark.parametrize("clause", ["since", "until"])
def test_the_query_route_refuses_a_long_date(client: TestClient, clause: str) -> None:
    query = json.dumps({"select": ["count()"], clause: "x" * LONG})
    answer = client.post("/api/query", headers=AUTH, json={"q": query})
    assert answer.status_code == 422
    assert len(answer.text) < 200


@pytest.mark.parametrize("field", ["severity", "occurred_at", "aware_at"])
def test_opening_an_incident_refuses_a_long_field_without_repeating_it(
    client: TestClient, field: str
) -> None:
    body = {"title": "t", "classification": "c", field: "x" * LONG}
    answer = client.post("/api/incidents", headers=AUTH, json=body)
    assert answer.json() == {"ok": False, "error": f"{field} is longer than 64 characters"}


# --- run ids ------------------------------------------------------------------


@pytest.fixture
def scanned_chars(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each character of a name that is looked up one by one."""
    seen: list[str] = []

    def counting(char: str) -> str:
        seen.append(char)
        return unicodedata.category(char)

    monkeypatch.setattr(_safe_path, "unicodedata", SimpleNamespace(category=counting))
    return seen


@pytest.mark.parametrize(
    ("route", "other"),
    [
        ("/api/kg/detect", {}),
        ("/api/kg/attack-path", {"from_entity": "a", "to_entity": "b"}),
        ("/api/kg/blast-radius", {"entity": "a"}),
    ],
)
def test_a_long_capsule_name_is_refused_before_it_is_scanned(
    client: TestClient, scanned_chars: list[str], route: str, other: dict[str, str]
) -> None:
    answer = client.post(route, headers=AUTH, json={"capsule_path": "x" * LONG, **other})
    assert answer.status_code == 400, answer.text
    assert len(answer.text) < 200
    assert len(scanned_chars) <= _safe_path.MAX_SEGMENT_BYTES


@pytest.mark.parametrize("length", [_safe_path.MAX_SEGMENT_BYTES, _safe_path.MAX_SEGMENT_BYTES + 1])
def test_the_name_limit_is_the_one_before(length: int) -> None:
    accepted = length <= _safe_path.MAX_SEGMENT_BYTES
    assert _safe_path.is_safe_path_segment("x" * length) is accepted
    # Two bytes each: the limit counts bytes, not characters.
    assert not _safe_path.is_safe_path_segment("é" * length)
