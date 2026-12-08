"""The offline advisory snapshot (ADR-0249 D4, #234).

A snapshot records, for each pinned package of a closure, the OSV advisories
known when it was built. ``nova doctor --check-cves`` compares it with what is
installed, offline. These tests cover the format, the matcher and the script
that builds a snapshot, with a fake OSV in place of the network.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import stat
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from novafabric.export_blob import advisory_snapshot
from novafabric.export_blob.advisory_snapshot import (
    MAX_SNAPSHOT_BYTES,
    SCHEMA,
    AdvisorySnapshotError,
    check_installed,
    load_snapshot,
    normalize_name,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "build_advisory_snapshot.py"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


snap = _load("advisory_snapshot_script", SCRIPT)

WHEN = "2026-12-01T10:00:00Z"


def _doc(packages: list[dict[str, Any]], **over: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "source": "osv.dev",
        "ecosystem": "PyPI",
        "snapshot_at": WHEN,
        "packages": packages,
    }
    doc.update(over)
    return doc


def _write(tmp_path: Path, doc: Any) -> Path:
    path = tmp_path / "osv-snapshot.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


ADV = {
    "id": "GHSA-aaaa-bbbb-cccc",
    "aliases": ["CVE-2026-0001"],
    "summary": "a bug",
    "severity": "HIGH",
    "fixed_in": ["3.1.5"],
}


# --- the format ---------------------------------------------------------------------------


def test_a_valid_snapshot_loads(tmp_path: Path) -> None:
    path = _write(tmp_path, _doc([{"name": "Jinja2", "version": "3.1.4", "advisories": [ADV]}]))
    loaded = load_snapshot(path)
    assert loaded.snapshot_at == dt.datetime(2026, 12, 1, 10, tzinfo=dt.UTC)
    assert loaded.packages[0].advisories[0].fixed_in == ["3.1.5"]


@pytest.mark.parametrize(
    ("doc", "needle"),
    [
        (_doc([], schema="novafabric-advisory-snapshot/1.0"), "schema"),
        (_doc([], schema="something-else/0.1"), "schema"),
        (_doc([], ecosystem="npm"), "ecosystem"),
        (_doc([], snapshot_at="2026-12-01T10:00:00"), "snapshot_at"),
        (_doc([{"name": "x", "version": "1"}, {"name": "X", "version": "1"}]), "twice"),
        (_doc([{"name": "x", "version": "1", "advisories": [{"id": ""}]}]), "id"),
        ([], "object"),
    ],
)
def test_an_invalid_snapshot_is_refused(tmp_path: Path, doc: Any, needle: str) -> None:
    with pytest.raises(AdvisorySnapshotError, match=needle):
        load_snapshot(_write(tmp_path, doc))


def test_a_later_minor_schema_with_extra_fields_still_loads(tmp_path: Path) -> None:
    doc = _doc([], schema="novafabric-advisory-snapshot/0.7", future_field={"a": 1})
    assert load_snapshot(_write(tmp_path, doc)).packages == []


def test_a_missing_snapshot_is_a_named_error(tmp_path: Path) -> None:
    with pytest.raises(AdvisorySnapshotError, match="no advisory snapshot"):
        load_snapshot(tmp_path / "absent.json")


def test_a_directory_is_not_a_snapshot(tmp_path: Path) -> None:
    with pytest.raises(AdvisorySnapshotError, match="not a regular file"):
        load_snapshot(tmp_path)


def test_bad_json_is_a_named_error(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(AdvisorySnapshotError, match="JSON"):
        load_snapshot(path)


def test_an_oversized_snapshot_is_refused_before_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path, _doc([]))
    monkeypatch.setattr(
        "novafabric.export_blob.advisory_snapshot.MAX_SNAPSHOT_BYTES", path.stat().st_size - 1
    )
    with pytest.raises(AdvisorySnapshotError, match="larger than"):
        load_snapshot(path)
    assert MAX_SNAPSHOT_BYTES >= 1024 * 1024


@pytest.mark.parametrize(
    ("raw", "want"),
    [("Jinja2", "jinja2"), ("zope.interface", "zope-interface"), ("a__b-.C", "a-b-c")],
)
def test_names_are_compared_pep503_normalized(raw: str, want: str) -> None:
    assert normalize_name(raw) == want


# --- the matcher --------------------------------------------------------------------------


def _snapshot(tmp_path: Path) -> Any:
    return load_snapshot(
        _write(
            tmp_path,
            _doc(
                [
                    {"name": "Jinja2", "version": "3.1.4", "advisories": [ADV]},
                    {"name": "requests", "version": "2.32.5", "advisories": []},
                    {"name": "urllib3", "version": "2.5.0", "advisories": []},
                ]
            ),
        )
    )


def test_an_installed_package_with_an_advisory_is_affected(tmp_path: Path) -> None:
    report = check_installed(_snapshot(tmp_path), [("jinja2", "3.1.4"), ("requests", "2.32.5")])
    assert [(a.name, a.version) for a in report.affected] == [("jinja2", "3.1.4")]
    assert report.affected[0].advisories[0].id == "GHSA-aaaa-bbbb-cccc"
    assert report.clean == 1
    assert report.uncovered == ()


def test_another_installed_version_is_uncovered_not_clean(tmp_path: Path) -> None:
    report = check_installed(_snapshot(tmp_path), [("jinja2", "3.1.6"), ("urllib3", "2.5.0")])
    assert report.affected == ()
    assert report.clean == 1
    assert [(u.name, u.version, u.snapshot_versions) for u in report.uncovered] == [
        ("jinja2", "3.1.6", ("3.1.4",))
    ]


def test_a_package_the_snapshot_never_saw_is_uncovered(tmp_path: Path) -> None:
    report = check_installed(_snapshot(tmp_path), [("left-pad", "1.0")])
    assert [(u.name, u.snapshot_versions) for u in report.uncovered] == [("left-pad", ())]
    assert report.clean == 0


def test_the_report_carries_the_snapshot_date(tmp_path: Path) -> None:
    report = check_installed(_snapshot(tmp_path), [])
    assert report.snapshot_at.date() == dt.date(2026, 12, 1)


# --- the builder script: pins -------------------------------------------------------------

UV_EXPORT = """\
# via something
jinja2==3.1.4 \\
    --hash=sha256:aaaa \\
    --hash=sha256:bbbb
    # via novafabric
pywin32==311 ; sys_platform == 'win32' \\
    --hash=sha256:cccc
zope-interface==8.0 \\
    --hash=sha256:dddd
novafabric[server,query]==0.110.0 \\
    --hash=sha256:eeee
"""


def test_pins_are_read_from_a_hashed_uv_export() -> None:
    assert snap.parse_pins(UV_EXPORT) == [
        ("jinja2", "3.1.4"),
        ("novafabric", "0.110.0"),
        ("pywin32", "311"),
        ("zope-interface", "8.0"),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "jinja2>=3.1",
        "jinja2",
        "jinja2===3.1.4",
        "jinja2==3.1.*",
        "jinja2==3.1,<4",
        "-e .",
        "foo @ https://example.invalid/foo.whl",
        "git+https://example.invalid/foo.git",
        "--index-url https://example.invalid/simple",
    ],
)
def test_anything_but_an_exact_pin_is_refused(line: str) -> None:
    with pytest.raises(snap.SnapshotError, match="exact"):
        snap.parse_pins(line + "\n")


@pytest.mark.parametrize(
    ("text", "want"),
    [
        # a backslash inside a comment does not continue the line (pip reads it so)
        ("# note \\\nevil==1.0\nok==2.0\n", [("evil", "1.0"), ("ok", "2.0")]),
        ("foo==1.0 # c \\\nbar==2.0\n", [("bar", "2.0"), ("foo", "1.0")]),
        ("foo==1.0+local.1 \\\n  --hash=sha256:00\n", [("foo", "1.0+local.1")]),
        ("foo==1!2.0\n", [("foo", "1!2.0")]),
    ],
)
def test_comments_end_a_line_before_continuations_join(
    text: str, want: list[tuple[str, str]]
) -> None:
    assert snap.parse_pins(text) == want


def test_no_pins_at_all_is_refused() -> None:
    with pytest.raises(snap.SnapshotError, match="no pinned"):
        snap.parse_pins("# only a comment\n")


def test_the_script_reads_pins_with_the_library_parser() -> None:
    """One parser: the air-gap builder checks coverage with the same reading of a pin."""
    assert snap.parse_pins(UV_EXPORT) == advisory_snapshot.exact_pins(UV_EXPORT)
    with pytest.raises(advisory_snapshot.AdvisorySnapshotError, match="exact"):
        advisory_snapshot.exact_pins("jinja2>=3.1\n")
    with pytest.raises(advisory_snapshot.AdvisorySnapshotError, match="no pinned"):
        advisory_snapshot.exact_pins("\n")


# --- the builder script: OSV --------------------------------------------------------------


class FakeOsv:
    """Answers querybatch and vulns/<id> from a table; records every call."""

    def __init__(self, vulns: dict[tuple[str, str], list[str]], records: dict[str, Any]):
        self.vulns = vulns
        self.records = records
        self.posts: list[dict[str, Any]] = []
        self.gets: list[str] = []
        self.page_size = 1000

    def post(self, url: str, payload: dict[str, Any]) -> Any:
        assert url == "https://osv.invalid/v1/querybatch"
        self.posts.append(payload)
        results = []
        for q in payload["queries"]:
            ids = self.vulns.get((q["package"]["name"], q["version"]), [])
            start = int(q.get("page_token", "0"))
            page = ids[start : start + self.page_size]
            result: dict[str, Any] = {}
            if page:
                result["vulns"] = [{"id": i, "modified": WHEN} for i in page]
            if start + self.page_size < len(ids):
                result["next_page_token"] = str(start + self.page_size)
            results.append(result)
        return {"results": results}

    def get(self, url: str) -> Any:
        self.gets.append(url)
        vuln_id = url.rsplit("/", 1)[1]
        return self.records[vuln_id]


def _record(vuln_id: str, package: str, fixed: list[str], **extra: Any) -> dict[str, Any]:
    return {
        "id": vuln_id,
        "summary": f"summary of {vuln_id}",
        "affected": [
            {
                "package": {"ecosystem": "PyPI", "name": package},
                "ranges": [
                    {"type": "ECOSYSTEM", "events": [{"introduced": "0"}, {"fixed": f}]}
                    for f in fixed
                ],
            },
            {  # another package in the same record: its fixes are not this package's
                "package": {"ecosystem": "PyPI", "name": "unrelated"},
                "ranges": [{"type": "ECOSYSTEM", "events": [{"fixed": "99.0"}]}],
            },
        ],
        **extra,
    }


NOW = dt.datetime(2026, 12, 8, 1, 2, 3, tzinfo=dt.UTC)


def _build(osv: FakeOsv, pins: list[tuple[str, str]]) -> dict[str, Any]:
    return snap.build_snapshot(
        pins, post=osv.post, get=osv.get, now=NOW, osv_url="https://osv.invalid"
    )


def test_a_snapshot_records_each_pin_and_its_advisories() -> None:
    osv = FakeOsv(
        {("jinja2", "3.1.4"): ["GHSA-x", "PYSEC-y"]},
        {
            "GHSA-x": _record(
                "GHSA-x",
                "Jinja2",
                ["3.1.5"],
                aliases=["CVE-1", "PYSEC-y"],
                database_specific={"severity": "moderate"},
            ),
            "PYSEC-y": _record("PYSEC-y", "jinja2", ["3.1.5", "3.0.9"]),
        },
    )
    doc = _build(osv, [("jinja2", "3.1.4"), ("requests", "2.32.5")])
    assert doc["schema"] == SCHEMA
    assert doc["snapshot_at"] == "2026-12-08T01:02:03Z"
    assert doc["source"] == "https://osv.invalid"
    by_name = {p["name"]: p for p in doc["packages"]}
    assert by_name["requests"]["advisories"] == []
    advisories = {a["id"]: a for a in by_name["jinja2"]["advisories"]}
    assert advisories["GHSA-x"]["severity"] == "MODERATE"
    assert advisories["GHSA-x"]["aliases"] == ["CVE-1", "PYSEC-y"]
    assert advisories["GHSA-x"]["fixed_in"] == ["3.1.5"]
    assert advisories["PYSEC-y"]["severity"] == "UNKNOWN"
    assert advisories["PYSEC-y"]["fixed_in"] == ["3.0.9", "3.1.5"]
    assert advisories["PYSEC-y"]["summary"] == "summary of PYSEC-y"


def test_the_snapshot_round_trips_through_the_loader(tmp_path: Path) -> None:
    osv = FakeOsv({("jinja2", "3.1.4"): ["GHSA-x"]}, {"GHSA-x": _record("GHSA-x", "jinja2", [])})
    loaded = load_snapshot(_write(tmp_path, _build(osv, [("jinja2", "3.1.4")])))
    report = check_installed(loaded, [("Jinja2", "3.1.4")])
    assert [a.id for a in report.affected[0].advisories] == ["GHSA-x"]


def test_queries_are_batched_by_a_thousand() -> None:
    osv = FakeOsv({}, {})
    _build(osv, [(f"p{i}", "1.0") for i in range(2001)])
    assert [len(p["queries"]) for p in osv.posts] == [1000, 1000, 1]
    assert osv.posts[0]["queries"][0] == {
        "package": {"name": "p0", "ecosystem": "PyPI"},
        "version": "1.0",
    }


def test_a_paged_result_is_followed_to_its_end() -> None:
    ids = [f"GHSA-{i}" for i in range(5)]
    osv = FakeOsv({("a", "1"): ids}, {i: _record(i, "a", []) for i in ids})
    osv.page_size = 2
    doc = _build(osv, [("a", "1")])
    assert [a["id"] for a in doc["packages"][0]["advisories"]] == ids
    assert [p["queries"][0].get("page_token") for p in osv.posts] == [None, "2", "4"]


def test_a_record_shared_by_two_pins_is_fetched_once() -> None:
    osv = FakeOsv(
        {("a", "1"): ["GHSA-s"], ("b", "2"): ["GHSA-s"]},
        {"GHSA-s": _record("GHSA-s", "a", ["1.1"])},
    )
    doc = _build(osv, [("a", "1"), ("b", "2")])
    assert osv.gets == ["https://osv.invalid/v1/vulns/GHSA-s"]
    assert all(p["advisories"][0]["id"] == "GHSA-s" for p in doc["packages"])


def test_a_long_summary_is_cut_and_a_missing_one_falls_back_to_details() -> None:
    long = _record("GHSA-l", "a", [], summary="x" * 1000)
    bare = _record("GHSA-b", "a", [], details="first line\nsecond line")
    del bare["summary"]
    osv = FakeOsv({("a", "1"): ["GHSA-l", "GHSA-b"]}, {"GHSA-l": long, "GHSA-b": bare})
    advisories = {a["id"]: a for a in _build(osv, [("a", "1")])["packages"][0]["advisories"]}
    assert len(advisories["GHSA-l"]["summary"]) <= snap.MAX_SUMMARY
    assert advisories["GHSA-b"]["summary"] == "first line"


@pytest.mark.parametrize(
    "broken",
    [
        {"results": []},  # fewer results than queries
        {"nothing": 1},
        [],
        {"results": [{"vulns": [{"no-id": 1}]}]},
    ],
)
def test_a_malformed_batch_answer_fails_closed(broken: Any) -> None:
    with pytest.raises(snap.SnapshotError):
        snap.build_snapshot(
            [("a", "1")],
            post=lambda _u, _p: broken,
            get=lambda _u: {},
            now=NOW,
            osv_url="https://osv.invalid",
        )


def test_a_record_that_cannot_be_fetched_fails_closed() -> None:
    def get(_url: str) -> Any:
        raise snap.SnapshotError("HTTP 503")

    osv = FakeOsv({("a", "1"): ["GHSA-x"]}, {})
    with pytest.raises(snap.SnapshotError, match="503"):
        snap.build_snapshot(
            [("a", "1")], post=osv.post, get=get, now=NOW, osv_url="https://osv.invalid"
        )


def test_a_record_whose_id_differs_from_the_query_fails_closed() -> None:
    osv = FakeOsv({("a", "1"): ["GHSA-x"]}, {"GHSA-x": _record("GHSA-other", "a", [])})
    with pytest.raises(snap.SnapshotError, match="GHSA-other"):
        _build(osv, [("a", "1")])


def test_main_writes_nothing_when_osv_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    req = tmp_path / "requirements.txt"
    req.write_text("a==1 \\\n    --hash=sha256:00\n", encoding="utf-8")
    out = tmp_path / "out" / "osv-snapshot.json"
    out.parent.mkdir()

    def refuse(_url: str, _payload: Any) -> Any:
        raise snap.SnapshotError("network is unreachable")

    monkeypatch.setattr(snap, "http_post_json", refuse)
    rc = snap.main(["--requirements", str(req), "--out", str(out)])
    assert rc == 1
    assert "network is unreachable" in capsys.readouterr().err
    assert list(out.parent.iterdir()) == []


def test_main_writes_a_loadable_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    req = tmp_path / "requirements.txt"
    req.write_text("a==1 \\\n    --hash=sha256:00\n", encoding="utf-8")
    out = tmp_path / "osv-snapshot.json"
    osv = FakeOsv({("a", "1"): ["GHSA-x"]}, {"GHSA-x": _record("GHSA-x", "a", ["1.1"])})
    monkeypatch.setattr(snap, "http_post_json", osv.post)
    monkeypatch.setattr(snap, "http_get_json", osv.get)
    monkeypatch.setattr(snap, "DEFAULT_OSV_URL", "https://osv.invalid")
    old = os.umask(0o022)
    try:
        assert snap.main(["--requirements", str(req), "--out", str(out)]) == 0
    finally:
        os.umask(old)
    assert stat.S_IMODE(out.stat().st_mode) == 0o644  # not mkstemp's 0600
    # no temporary file left behind
    assert sorted(p.name for p in tmp_path.iterdir()) == ["osv-snapshot.json", "requirements.txt"]
    loaded = load_snapshot(out)
    assert [p.name for p in loaded.packages] == ["a"]
    assert loaded.packages[0].advisories[0].fixed_in == ["1.1"]


def test_main_refuses_a_requirements_file_with_an_unpinned_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    req = tmp_path / "requirements.txt"
    req.write_text("a>=1\n", encoding="utf-8")
    out = tmp_path / "osv-snapshot.json"
    assert snap.main(["--requirements", str(req), "--out", str(out)]) == 1
    assert "exact" in capsys.readouterr().err
    assert not out.exists()


def test_fixed_versions_come_from_ecosystem_ranges_only() -> None:
    record = _record("PYSEC-g", "a", ["1.2"])
    record["affected"][0]["ranges"].append(
        {"type": "GIT", "repo": "https://example.invalid/a", "events": [{"fixed": "deadbeef" * 5}]}
    )
    osv = FakeOsv({("a", "1"): ["PYSEC-g"]}, {"PYSEC-g": record})
    assert _build(osv, [("a", "1")])["packages"][0]["advisories"][0]["fixed_in"] == ["1.2"]


def test_odd_record_fields_do_not_crash_the_build() -> None:
    blank = _record("GHSA-w", "a", [], details="   \n  ", aliases="CVE-1")
    del blank["summary"]
    osv = FakeOsv({("a", "1"): ["GHSA-w"]}, {"GHSA-w": blank})
    advisory = _build(osv, [("a", "1")])["packages"][0]["advisories"][0]
    assert advisory["summary"] == ""
    assert advisory["aliases"] == []  # a string is not a list of aliases


def test_a_record_id_is_quoted_into_its_url() -> None:
    osv = FakeOsv({("a", "1"): ["GHSA-x/../y"]}, {"GHSA-x%2F..%2Fy": {"id": "GHSA-x/../y"}})
    osv.get = lambda url: osv.gets.append(url) or {"id": "GHSA-x/../y"}  # type: ignore[method-assign]
    _build(osv, [("a", "1")])
    assert osv.gets == ["https://osv.invalid/v1/vulns/GHSA-x%2F..%2Fy"]


def test_a_page_with_a_token_but_no_vulns_is_followed() -> None:
    answers = iter(
        [
            {"results": [{"next_page_token": "t1"}]},
            {"results": [{"vulns": [{"id": "GHSA-late"}]}]},
        ]
    )
    doc = snap.build_snapshot(
        [("a", "1")],
        post=lambda _u, _p: next(answers),
        get=lambda _u: _record("GHSA-late", "a", []),
        now=NOW,
        osv_url="https://osv.invalid",
    )
    assert [a["id"] for a in doc["packages"][0]["advisories"]] == ["GHSA-late"]


# --- the builder script: HTTP -------------------------------------------------------------


class _Response:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self, _n: int) -> bytes:
        return self.body


def _http_error(code: int, retry_after: str | None = None) -> Any:
    import email.message
    import urllib.error

    headers = email.message.Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://osv.invalid/x", code, "err", headers, None)


def _requesting(outcomes: list[Any]) -> tuple[Any, list[float], list[int]]:
    import urllib.request

    waits: list[float] = []
    calls: list[int] = []
    queue = list(outcomes)

    def urlopen(_request: Any, timeout: float) -> Any:
        calls.append(1)
        outcome = queue.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return _Response(outcome)

    request = urllib.request.Request("https://osv.invalid/x")
    return (lambda: snap._request(request, urlopen=urlopen, sleep=waits.append)), waits, calls


def test_a_server_error_is_retried_with_backoff() -> None:
    call, waits, calls = _requesting([_http_error(503), _http_error(502), b'{"ok": 1}'])
    assert call() == {"ok": 1}
    assert len(calls) == 3
    assert waits == [1.0, 2.0]


def test_retry_after_is_honoured_and_capped() -> None:
    call, waits, _ = _requesting([_http_error(429, "7"), _http_error(429, "9999"), b"{}"])
    assert call() == {}
    assert waits == [7.0, snap.MAX_BACKOFF]


def test_a_client_error_is_not_retried() -> None:
    call, waits, calls = _requesting([_http_error(404)])
    with pytest.raises(snap.SnapshotError, match="HTTP 404"):
        call()
    assert len(calls) == 1
    assert waits == []


@pytest.mark.parametrize(
    "bad",
    [b"{not json", b"\xff\xfe\x00", "incomplete"],
)
def test_an_unreadable_answer_fails_after_its_retries(bad: Any) -> None:
    import http.client

    outcome = http.client.IncompleteRead(b"") if bad == "incomplete" else bad
    call, waits, calls = _requesting([outcome] * snap.ATTEMPTS)
    with pytest.raises(snap.SnapshotError):
        call()
    assert len(calls) == snap.ATTEMPTS
    assert len(waits) == snap.ATTEMPTS - 1
