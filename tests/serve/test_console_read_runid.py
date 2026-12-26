"""The console's GUI, media, provenance, memory and AI-BOM reads of one run: their limits.

What every operation answers, bounds and leaves unchanged is in ``test_console_read.py``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve import console_read  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "t" * 32
RUN = "01HZZZZZZZZZZZZZZZZZZZZZZA"
#: Never in an answer: it is only in files outside the capsule directory.
SECRET = "outside-9f27c1"
BASE = "/api/console/read/"
UI_SHOW, UI_VERIFY = BASE + "capture-ui-show", BASE + "capture-ui-verify"
MEDIA = BASE + "media-list"
SHOW, VERIFY = BASE + "provenance-show", BASE + "provenance-verify"
WATERMARK = BASE + "provenance-watermark-show"
MEMORY = BASE + "memory-trace"
AIBOM = BASE + "aibom-validate"
ROUTES = (UI_SHOW, UI_VERIFY, MEDIA, SHOW, VERIFY, WATERMARK, MEMORY, AIBOM)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    for name in (
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_SERVE_TENANCY",
        "NOVAFABRIC_DB_PATH",
        "NOVAFABRIC_SERVE_PATH_ROOTS",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / "nova"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "nova" / "audit.jsonl"))
    yield home


def _client(home: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=home / "capsules", console_read_enabled=True)
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": f"Bearer {TOKEN}"},
        raise_server_exceptions=False,
    )


def _post(client: TestClient, route: str, run_id: str = RUN, **params: Any) -> Any:
    if route == MEMORY:
        params.setdefault("key", "k")
    return client.post(route, json={"run_id": run_id, **params})


def _run(home: Path, run_id: str = RUN, **fields: Any) -> Path:
    directory = home / "capsules" / run_id
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "capsule.yaml").write_text(
        json.dumps({"run_id": run_id, **fields}), encoding="utf-8"
    )
    return directory


def _says_nothing_of(response: Any, tmp_path: Path) -> None:
    for secret in (str(tmp_path), SECRET, "Traceback"):
        assert secret not in response.text


@pytest.mark.parametrize("route", ROUTES)
def test_a_name_that_is_not_one_run_is_refused(home: Path, tmp_path: Path, route: str) -> None:
    _run(tmp_path, "elsewhere")
    client = _client(home)

    for run_id, status in (("a/b", 400), ("no-such-run", 404), ("../elsewhere", 422)):
        response = _post(client, route, run_id)
        assert response.status_code == status, f"{run_id}: {response.text}"
        _says_nothing_of(response, tmp_path)


@pytest.mark.parametrize("route", ROUTES)
def test_a_linked_run_directory_outside_the_roots_is_refused(
    home: Path, tmp_path: Path, route: str
) -> None:
    outside = _run(tmp_path, "outside", note=SECRET)
    (home / "capsules" / "linked").symlink_to(outside, target_is_directory=True)

    response = _post(_client(home), route, "linked")

    assert response.status_code == 403, response.text
    _says_nothing_of(response, tmp_path)


def test_another_run_of_a_memory_trace_is_resolved_like_the_first(
    home: Path, tmp_path: Path
) -> None:
    _run(home)
    outside = _run(tmp_path, "outside", note=SECRET)
    (home / "capsules" / "linked").symlink_to(outside, target_is_directory=True)
    client = _client(home)

    for other, status in (("a/b", 400), ("no-such-run", 404), ("../x", 422), ("linked", 403)):
        response = _post(client, MEMORY, also=[other])
        assert response.status_code == status, f"{other}: {response.text}"
        _says_nothing_of(response, tmp_path)


def test_a_memory_trace_takes_a_bounded_number_of_runs(home: Path) -> None:
    _run(home)

    response = _post(_client(home), MEMORY, also=[RUN] * 33)

    assert response.status_code == 422, response.text


def test_a_memory_key_may_look_like_a_path(home: Path, tmp_path: Path) -> None:
    directory = _run(home)
    event = {"run_id": RUN, "capsule_id": RUN, "operation": "write",
             "memory_key": "/memories/a.md", "timestamp_utc": "2026-07-15T09:00:00Z"}  # fmt: skip
    (directory / "memory_operations.jsonl").write_text(json.dumps(event) + "\nnot json\n")

    response = _post(_client(home), MEMORY, key="/memories/a.md")

    assert response.status_code == 200, response.text
    assert response.json()["result"]["writers"] == [RUN]
    assert response.json()["warnings"] == [
        "1 unreadable line(s) of memory_operations.jsonl are not searched"
    ]


@pytest.mark.parametrize(
    ("route", "name"),
    [
        (MEDIA, "model-calls.jsonl"),
        (VERIFY, "model-calls.jsonl"),
        (MEMORY, "memory_operations.jsonl"),
        (AIBOM, "aibom.json"),
    ],
)
def test_a_linked_member_is_never_followed(
    home: Path, tmp_path: Path, route: str, name: str
) -> None:
    directory = _run(home)
    (tmp_path / "outside-file").write_text(json.dumps({"note": SECRET}) + "\n")
    (directory / name).symlink_to(tmp_path / "outside-file")

    response = _post(_client(home), route)

    assert response.status_code == 403, response.text
    _says_nothing_of(response, tmp_path)


def test_a_linked_observation_blob_is_not_read(home: Path, tmp_path: Path) -> None:
    (tmp_path / "outside-file").write_bytes(SECRET.encode())
    digest = "sha256:" + hashlib.sha256(SECRET.encode()).hexdigest()
    observation = {"obs_seq": 0, "kind": "screenshot", "content_hash": digest,
                   "byte_size": 1, "blob_ref": "outputs/blob"}  # fmt: skip
    directory = _run(home, facets={"ui_observations": {"observations": [observation]}})
    (directory / "outputs").mkdir()
    (directory / "outputs" / "blob").symlink_to(tmp_path / "outside-file")

    response = _post(_client(home), UI_VERIFY)

    # The hash would match through the link: the link is not followed.
    assert response.status_code == 200, response.text
    assert response.json()["result"]["unresolved"] == [digest]
    _says_nothing_of(response, tmp_path)


@pytest.mark.parametrize(
    ("route", "name"),
    [
        (MEDIA, "model-calls.jsonl"),
        (VERIFY, "model-calls.jsonl"),
        (MEMORY, "memory_operations.jsonl"),
        (AIBOM, "aibom.json"),
    ],
)
def test_a_file_over_the_read_limit_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str, name: str
) -> None:
    facet = {"entries": [], "media_parts_scanned": 0}
    directory = _run(home, facets={"media_provenance": facet})
    (directory / name).write_text("{}\n" * 100)
    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", 100)

    response = _post(_client(home), route)

    assert response.status_code == 413, response.text


def test_the_memory_files_of_a_trace_are_bounded_together(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for run_id in (RUN, "second"):
        (_run(home, run_id) / "memory_operations.jsonl").write_text("{}\n" * 20)
    monkeypatch.setattr(console_read, "_MAX_LOG_BYTES", 100)
    client = _client(home)

    assert _post(client, MEMORY).status_code == 200
    assert _post(client, MEMORY, also=["second"]).status_code == 413


@pytest.mark.parametrize("route", [UI_VERIFY, VERIFY])
def test_more_checks_than_the_row_limit_are_refused_before_they_run(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    digest = "sha256:" + "0" * 64
    observation = {"obs_seq": 0, "kind": "screenshot", "content_hash": digest,
                   "byte_size": 1, "blob_ref": "outputs/blob"}  # fmt: skip
    entry = {"bound_content_hash": digest, "direction": "input", "manifest_kind": "c2pa",
             "manifest_digest": digest, "bound_against": "recorded_hash",
             "verified": {"active_manifest_ok": True}}  # fmt: skip
    _run(
        home,
        facets={
            "ui_observations": {"observations": [observation] * 3},
            "media_provenance": {"entries": [entry] * 3},
        },
    )
    monkeypatch.setattr(console_read, "_MAX_CHECKED_ITEMS", 2)

    response = _post(_client(home), route)

    assert response.status_code == 413, response.text


@pytest.mark.parametrize(
    "text",
    ["", "not json", json.dumps([SECRET]), "[" * 100_000],
    ids=["empty", "text", "list", "deep"],
)
def test_an_aibom_that_is_not_a_document_is_not_repeated(
    home: Path, tmp_path: Path, text: str
) -> None:
    (_run(home) / "aibom.json").write_text(text)

    response = _post(_client(home), AIBOM)

    assert response.status_code == 422, response.text
    _says_nothing_of(response, tmp_path)


def test_a_run_without_an_aibom_is_not_found(home: Path) -> None:
    _run(home)

    response = _post(_client(home), AIBOM)

    assert response.status_code == 404, response.text
    assert "aibom.json" in response.json()["detail"]


@pytest.mark.parametrize(
    "route", [MEDIA, SHOW, VERIFY, WATERMARK, MEMORY], ids=lambda r: r.rsplit("/", 1)[1]
)
def test_a_seal_that_does_not_verify_is_a_warning(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    from novafabric.eval import score_store

    _run(home)
    monkeypatch.setattr(score_store, "broken_seal_message", lambda cdir: f"{cdir}: {SECRET}")

    response = _post(_client(home), route)

    assert response.status_code == 200, response.text
    assert response.json()["warnings"] == ["the seal of this run does not verify"]


@pytest.mark.parametrize("route", [MEDIA, SHOW, VERIFY, WATERMARK, MEMORY])
def test_a_seal_that_cannot_be_read_is_refused(home: Path, route: str) -> None:
    (_run(home) / ".seal").write_text("not a directory")

    response = _post(_client(home), route)

    assert response.status_code in (403, 422), response.text


@pytest.mark.parametrize("route", [UI_SHOW, UI_VERIFY, SHOW, VERIFY, WATERMARK])
def test_a_run_that_recorded_nothing_says_so(home: Path, route: str) -> None:
    _run(home)

    response = _post(_client(home), route)

    assert response.status_code == 200, response.text
    assert [v for k, v in response.json()["result"].items() if k.startswith(("ui_", "media_", "watermark_"))]\
        in ([None], [None, None])  # fmt: skip


def test_a_damaged_observation_record_is_refused_without_its_value(
    home: Path, tmp_path: Path
) -> None:
    _run(home, facets={"ui_observations": SECRET})

    response = _post(_client(home), UI_VERIFY)

    assert response.status_code == 422, response.text
    _says_nothing_of(response, tmp_path)


def test_a_reader_gets_recorded_gui_text_cleaned(home: Path) -> None:
    from novafabric.serve import token_store

    action = {"action_seq": 0, "kind": "navigate", "url": "https://x.test/?mail=bob@example.com",
              "target_ref": "/home/somebody/private/page.html"}  # fmt: skip
    _run(home, facets={"ui_actions": {"actions": [action]}})
    secret = "issued-read-" + "k" * 20
    token_store.issue("reader", secret, "read")
    client = _client(home)

    response = client.post(
        UI_SHOW, json={"run_id": RUN}, headers={"Authorization": f"Bearer {secret}"}
    )

    assert response.status_code == 200, response.text
    assert "bob@example.com" not in response.text
    assert "/home/somebody" not in response.text
    assert response.json()["warnings"]
    assert "bob@example.com" in _post(client, UI_SHOW).text  # admin gets what is stored


#: The facet each provenance read is of, and the command that prints the same.
PROVENANCE = (
    (SHOW, "media_provenance", ["show"]),
    (VERIFY, "media_provenance", ["verify"]),
    (WATERMARK, "watermark_presence", ["watermark", "show"]),
)


@pytest.mark.parametrize(("route", "facet", "command"), PROVENANCE)
@pytest.mark.parametrize("body", [SECRET, {"entries": SECRET}, None])
def test_a_facet_that_is_there_but_malformed_is_not_read_as_absent(
    home: Path, tmp_path: Path, route: str, facet: str, command: list[str], body: Any
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.provenance import app

    directory = _run(home, facets={facet: body})

    response = _post(_client(home), route)
    ran = CliRunner().invoke(app, [*command, "--capsule", str(directory), "--json"])

    assert response.status_code == 422, response.text
    _says_nothing_of(response, tmp_path)
    assert ran.exit_code == 2, ran.output
    assert f"facets.{facet}" in ran.output
    assert SECRET not in ran.output


@pytest.mark.parametrize("field", ["api_key", "Authorization", "session_token"])
def test_a_reader_gets_no_secret_of_a_key_added_to_a_media_part(home: Path, field: str) -> None:
    from novafabric.serve import token_store

    directory = _run(home)
    part = {"type": "image", "content_hash": "sha256:" + "0" * 64, field: "hunter2-hunter2"}
    call = {"model_call_id": "c1", "gen_ai.request.messages": [{"content": [{"media": part}]}]}
    (directory / "model-calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    secret = "issued-read-" + "k" * 20
    token_store.issue("reader", secret, "read")
    client = _client(home)

    response = client.post(
        MEDIA, json={"run_id": RUN}, headers={"Authorization": f"Bearer {secret}"}
    )

    assert response.status_code == 200, response.text
    (listed,) = response.json()["result"]
    assert listed[field] == "[REDACTED]"
    assert listed["content_hash"] == part["content_hash"]

