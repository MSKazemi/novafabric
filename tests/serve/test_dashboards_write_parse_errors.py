"""Bodies the JSON decoder rejects with something other than ``JSONDecodeError``.

``json.loads`` raises a plain ``ValueError`` for an integer past Python's
4300-digit conversion limit and ``RecursionError`` for a nesting too deep to
decode. Both fit under the 256 KiB body cap. The write routes caught only
``JSONDecodeError``/``UnicodeDecodeError``, so either one was a 500 — and on
``POST /api/dashboards/apply`` a 500 with **no audit record**, although the
route promises that every outcome (written, unchanged, refused, failed) is
audited. They are now refusals: ``{ok: false}`` from validate, a 422 from
apply, audited as ``refused``; and any other unexpected failure of apply is
still a 500 but leaves an ``error`` record.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.dashboards import DashboardStore  # noqa: E402
from novafabric.serve import audit  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
VALIDATE = "/api/dashboards/validate"
APPLY = "/api/dashboards/apply"

#: Well past both the C decoder's and the interpreter's recursion limits, and
#: still far under the 256 KiB body cap (2 bytes per level).
DEEP = "[" * 60_000 + "]" * 60_000
#: One digit past the default ``sys.get_int_max_str_digits()`` of 4300.
HUGE_INT_DOC = '{"$novafabricWidget": true, "version": 1' + "0" * 4300 + "}"


def _widget(widget_id: str = "w1", **overrides: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "$novafabricWidget": True,
        "version": 1,
        "id": widget_id,
        "title": f"Widget {widget_id}",
        "query": {"select": ["count()"], "group_by": ["status"], "since": "3650d"},
        "presentation": {"chart": "bar"},
    }
    doc.update(overrides)
    return doc


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / ".novafabric").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    return home


@pytest.fixture
def root(home: Path) -> Path:
    return home / "dashboards"


@pytest.fixture
def client(tmp_path: Path, home: Path) -> Iterator[TestClient]:
    base = tmp_path / "runs"
    base.mkdir()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    # A regression shows up as a 500 the assertions name, not as a test crash.
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _audit() -> list[dict[str, Any]]:
    return [r for r in reversed(audit.read_recent(50)) if r["action"] == "dashboard_apply"]


def _files(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir()) if root.exists() else []


# ---------------------------------------------------------------------------
# validate: a verdict, never a 500
# ---------------------------------------------------------------------------


def test_validate_reports_a_too_deep_pasted_document(client: TestClient) -> None:
    res = client.post(VALIDATE, json={"text": DEEP}, headers=H)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is False
    assert "not valid JSON" in body["error"] and "nested too deeply" in body["error"]


def _widget_of(levels: int) -> dict[str, Any]:
    """A valid widget with an unknown field, nested *levels* deep in all."""
    value: list[Any] = []
    for _ in range(levels - 2):
        value = [value]
    return {**_widget(), "extra": value}


def _body(field: str, levels: int) -> dict[str, Any]:
    doc = _widget_of(levels)
    return {"text": json.dumps(doc)} if field == "text" else {"document": doc}


@pytest.mark.parametrize("field", ["text", "document"])
def test_the_limit_counts_the_document_not_the_request_around_it(
    client: TestClient, field: str
) -> None:
    res = client.post(VALIDATE, json=_body(field, 512), headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is True, res.json()
    applied = client.post(APPLY, json=_body(field, 512), headers=H)
    assert applied.status_code == 200, applied.text


@pytest.mark.parametrize("field", ["text", "document"])
def test_one_level_past_the_limit_is_refused_through_either_field(
    client: TestClient, field: str
) -> None:
    res = client.post(VALIDATE, json=_body(field, 513), headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is False
    assert "nested too deeply (more than 512 levels)" in res.json()["error"]
    applied = client.post(APPLY, json=_body(field, 513), headers=H)
    assert applied.status_code == 422, applied.text
    assert _audit()[-1]["result"] == "refused"


def test_validate_reports_an_integer_past_the_digit_limit(client: TestClient) -> None:
    res = client.post(VALIDATE, json={"text": HUGE_INT_DOC}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is False
    assert "not valid JSON" in res.json()["error"]


def test_validate_reports_a_too_deep_request_body(client: TestClient) -> None:
    res = client.post(
        VALIDATE, content=DEEP.encode(), headers={**H, "content-type": "application/json"}
    )
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is False and "nested too deeply" in res.json()["error"]


def test_validate_reports_a_document_too_deep_for_the_validator(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The C decoder can accept a nesting the Python-level schema validator or
    # the indenting encoder cannot walk; that is a refusal too.
    def too_deep(_document: Any) -> Any:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("novafabric.serve.routers.dashboards.load_widget", too_deep)
    res = client.post(VALIDATE, json={"document": _widget()}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["ok"] is False
    assert "widget is nested too deeply to validate" in res.json()["error"]


# ---------------------------------------------------------------------------
# apply: a 422 refusal, audited, nothing written
# ---------------------------------------------------------------------------


def test_apply_refuses_a_too_deep_body_and_audits_it(client: TestClient, root: Path) -> None:
    res = client.post(
        APPLY, content=DEEP.encode(), headers={**H, "content-type": "application/json"}
    )
    assert res.status_code == 422, res.text
    assert "nested too deeply" in res.json()["detail"]
    assert _files(root) == []
    (rec,) = _audit()
    assert rec["result"] == "refused" and "nested too deeply" in rec["error"]


def test_apply_refuses_an_integer_past_the_digit_limit_and_audits_it(
    client: TestClient, root: Path
) -> None:
    res = client.post(APPLY, json={"text": HUGE_INT_DOC}, headers=H)
    assert res.status_code == 422, res.text
    assert "not valid JSON" in res.json()["detail"]
    assert _files(root) == []
    (rec,) = _audit()
    assert rec["result"] == "refused"


def test_apply_overwrites_an_on_disk_file_the_decoder_rejects(
    client: TestClient, root: Path
) -> None:
    # A corrupt stored file is fixed by applying over it — including one whose
    # corruption is a number too long to convert, not only a syntax error.
    root.mkdir(parents=True)
    target = root / "w1.widget.json"
    target.write_text('{"builtin": 1' + "0" * 4300 + "}", encoding="utf-8")
    res = client.post(APPLY, json={"document": _widget()}, headers=H)
    assert res.status_code == 200, res.text
    assert res.json()["changed"] is True
    assert json.loads(target.read_text(encoding="utf-8"))["id"] == "w1"
    assert _audit()[-1]["result"] == "ok"


def test_apply_still_accepts_a_reasonably_nested_unknown_field(
    client: TestClient, root: Path
) -> None:
    nested: Any = "leaf"
    for _ in range(40):
        nested = {"n": nested}
    res = client.post(
        APPLY,
        json={"document": _widget(presentation={"chart": "bar", "future_field": nested})},
        headers=H,
    )
    assert res.status_code == 200, res.text
    assert "future_field" in (root / "w1.widget.json").read_text(encoding="utf-8")


def test_an_unexpected_apply_failure_is_a_500_and_still_audited(
    client: TestClient, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(self: DashboardStore, widget: Any) -> Any:
        raise RuntimeError("/secret/path/in/message")

    monkeypatch.setattr(DashboardStore, "save_widget", boom)
    res = client.post(APPLY, json={"document": _widget()}, headers=H)
    assert res.status_code == 500
    (rec,) = _audit()
    assert rec["result"] == "error"
    assert rec["error"] == "apply failed: RuntimeError"
    assert "/secret/path" not in json.dumps(rec), "the exception text may hold paths"
