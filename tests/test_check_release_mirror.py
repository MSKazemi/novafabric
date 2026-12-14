# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""``scripts/check_release_mirror.py``: the Docker Hub mirror serves the GHCR image (#221).

GHCR is canonical; Docker Hub is an optional mirror. A tag on the mirror must carry the same
OCI index digest. An absent tag is acceptable only when the release run itself shows the
mirror was switched off; missing, different and undeterminable are three different failures,
and a registry that cannot be read is none of them.

The only thing faked is HTTP: registry and GitHub API answers. No network, no credential.
"""

from __future__ import annotations

import email.message
import hashlib
import http.client
import importlib.util
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "check_release_mirror.py"
RELEASE_IMAGE = REPO / ".github" / "workflows" / "release-image.yml"

INDEX = json.dumps({"mediaType": "application/vnd.oci.image.index.v1+json"}).encode()
OTHER = json.dumps({"mediaType": "application/vnd.oci.image.index.v1+json", "x": 1}).encode()
DIGEST = "sha256:" + hashlib.sha256(INDEX).hexdigest()
SHA = "a" * 40
TAG = "v1.2.3"
LOGIN = "Log in to Docker Hub"
PROMOTE = "Promote the scanned digest to Docker Hub (optional mirror)"
MOVE = "Move release tags on Docker Hub (optional mirror)"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_release_mirror", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _job(conclusion: str, login: str, promote: str, move: str) -> dict[str, Any]:
    steps = [
        {"name": "Checkout", "conclusion": "success"},
        {"name": LOGIN, "conclusion": login},
        {"name": PROMOTE, "conclusion": promote},
        {"name": MOVE, "conclusion": move},
    ]
    return {"name": "image", "conclusion": conclusion, "steps": steps}


ENABLED = _job("success", "success", "success", "success")
DISABLED = _job("success", "skipped", "skipped", "skipped")
LOGIN_FAILED = _job("failure", "failure", "skipped", "skipped")
FAILED_EARLIER = _job("failure", "skipped", "skipped", "skipped")


HUB_HOSTS = {"auth.docker.io", "registry-1.docker.io"}


def _host(url: str) -> str | None:
    return urllib.parse.urlsplit(url).hostname


class FakeHttp:
    """Docker Hub and the GitHub API, as far as the script asks them."""

    def __init__(
        self,
        manifest: tuple[int, bytes] = (200, INDEX),
        jobs: list[dict[str, Any]] | None = None,
        runs: list[dict[str, Any]] | None = None,
        api_status: int = 200,
    ) -> None:
        self.manifest = manifest
        self.jobs = [ENABLED] if jobs is None else jobs
        self.runs = [_run()] if runs is None else runs
        self.api_status = api_status
        self.calls: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
        self.calls.append((url, dict(headers)))
        if url.startswith("https://auth.docker.io/token?"):
            return 200, b'{"token": "anonymous-pull"}'
        if url.startswith("https://registry-1.docker.io/v2/kazemi/novafabric/manifests/"):
            return self.manifest
        if url.startswith("https://api.github.com/repos/o/r/actions/runs?"):
            return self._page("workflow_runs", self.runs, url)
        if url.startswith("https://api.github.com/repos/o/r/actions/runs/7/jobs?"):
            # The API serves only the latest attempt unless asked for all of them.
            jobs = self.jobs if "filter=all" in url else self.jobs[-1:]
            return self._page("jobs", jobs, url)
        raise AssertionError(f"unexpected request: {url}")

    def _page(self, key: str, items: list[dict[str, Any]], url: str) -> tuple[int, bytes]:
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        size, page = int(query.get("per_page", 30)), int(query.get("page", 1))
        chunk = items[(page - 1) * size : page * size]
        return self.api_status, json.dumps({"total_count": len(items), key: chunk}).encode()


def _run(**over: Any) -> dict[str, Any]:
    run = {
        "id": 7,
        "path": ".github/workflows/release-image.yml",
        "head_branch": TAG,
        "head_sha": SHA,
        "event": "push",
    }
    return {**run, **over}


def _check(
    http: FakeHttp, monkeypatch: pytest.MonkeyPatch, **over: str
) -> int:
    monkeypatch.setenv("GH_TOKEN", "read-only-token")
    args = {
        "--repo": "o/r",
        "--tag": TAG,
        "--git-sha": SHA,
        "--signer": "release-image.yml",
        "--mirror": "docker.io/kazemi/novafabric",
        "--digest": DIGEST,
        **{f"--{k.replace('_', '-')}": v for k, v in over.items()},
    }
    argv = [part for pair in args.items() for part in pair]
    code = _load().main(argv, fetch=http, sleep=lambda _s: None)
    assert isinstance(code, int)
    return code


def test_a_mirror_with_the_same_index_digest_passes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    http = FakeHttp()
    assert _check(http, monkeypatch) == 0
    assert "match" in capsys.readouterr().out
    urls = [url for url, _ in http.calls]
    assert urls[-1].endswith("/manifests/1.2.3"), "the immutable X.Y.Z, not latest or X.Y"
    assert "api.github.com" not in {_host(u) for u in urls}, "a match needs no run history"


def test_an_absent_tag_fails_when_the_release_run_published_the_mirror(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _check(FakeHttp(manifest=(404, b"")), monkeypatch) == 1
    assert "missing" in capsys.readouterr().out


def test_an_absent_tag_fails_when_the_mirror_login_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    http = FakeHttp(manifest=(404, b""), jobs=[LOGIN_FAILED])
    assert _check(http, monkeypatch) == 1
    assert "missing" in capsys.readouterr().out


def test_an_absent_tag_passes_when_the_release_run_had_the_mirror_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _check(FakeHttp(manifest=(404, b""), jobs=[DISABLED]), monkeypatch) == 0
    assert "disabled" in capsys.readouterr().out


def test_a_later_attempt_without_the_mirror_does_not_hide_an_enabled_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    http = FakeHttp(manifest=(404, b""), jobs=[LOGIN_FAILED, DISABLED])
    assert _check(http, monkeypatch) == 1


def test_the_release_run_is_found_behind_a_hundred_later_runs(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Scheduled runs pile up on the release commit for as long as it is main."""
    later = [_run(id=100 + n, path=".github/workflows/verify-release.yml") for n in range(150)]
    http = FakeHttp(manifest=(404, b""), jobs=[DISABLED], runs=[*later, _run()])
    assert _check(http, monkeypatch) == 0
    assert "disabled" in capsys.readouterr().out


@pytest.mark.parametrize("job", [ENABLED, DISABLED], ids=["enabled", "disabled"])
def test_a_different_digest_on_the_mirror_always_fails(
    job: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _check(FakeHttp(manifest=(200, OTHER), jobs=[job]), monkeypatch) == 1
    out = capsys.readouterr().out
    assert "mismatch" in out and DIGEST in out
    assert "sha256:" + hashlib.sha256(OTHER).hexdigest() in out


@pytest.mark.parametrize(
    "history",
    [
        {"jobs": [FAILED_EARLIER]},
        {"runs": []},
        {"runs": [_run(head_branch="main")]},
        {"runs": [_run(path=".github/workflows/publish-chart.yml")]},
        {"jobs": [{"name": "image", "conclusion": "success", "steps": []}]},
    ],
    ids=["failed-before-mirror", "no-run", "not-the-tag-run", "other-workflow", "no-mirror-steps"],
)
def test_an_absent_tag_fails_when_the_run_history_cannot_show_it_was_off(
    history: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _check(FakeHttp(manifest=(404, b""), **history), monkeypatch) == 1
    assert "undetermined" in capsys.readouterr().out


@pytest.mark.parametrize("status", [401, 429, 500])
def test_a_registry_that_cannot_be_read_is_not_reported_as_missing(
    status: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _check(FakeHttp(manifest=(status, b""), jobs=[DISABLED]), monkeypatch) == 2
    out = capsys.readouterr()
    assert "could not check" in out.err
    assert "disabled" not in out.out and "missing" not in out.out


def test_a_dropped_connection_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    class Flaky(FakeHttp):
        failures = [ConnectionResetError("reset"), http.client.IncompleteRead(b"")]

        def __call__(self, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
            if self.failures:
                raise self.failures.pop(0)
            return super().__call__(url, headers)

    assert _check(Flaky(), monkeypatch) == 0


def test_the_http_adapter_keeps_the_status_of_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A 401 turned into a 404 would report an unreadable mirror as absent."""

    def refuse(request: urllib.request.Request, timeout: float) -> Any:
        raise urllib.error.HTTPError(request.full_url, 401, "no", email.message.Message(), None)

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    assert _load().urllib_http("https://registry-1.docker.io/v2/", {}) == (401, b"")


def test_an_unreadable_run_history_is_an_error_not_a_verdict(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _check(FakeHttp(manifest=(404, b""), api_status=403), monkeypatch) == 2
    assert "could not check" in capsys.readouterr().err


def test_the_registry_is_read_anonymously(monkeypatch: pytest.MonkeyPatch) -> None:
    http = FakeHttp(manifest=(404, b""), jobs=[DISABLED])
    assert _check(http, monkeypatch) == 0
    for url, headers in http.calls:
        if url.startswith("https://auth.docker.io/"):
            assert "Authorization" not in headers, "no publishing credential"
        if _host(url) in HUB_HOSTS:
            assert "read-only-token" not in headers.get("Authorization", "")


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("mirror", "quay.io/kazemi/novafabric"),
        ("mirror", "docker.io/kazemi/novafabric/../other"),
        ("digest", "sha256:short"),
        ("tag", "latest"),
        ("git_sha", "HEAD"),
    ],
)
def test_malformed_input_is_refused_before_any_request(
    option: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = FakeHttp()
    assert _check(http, monkeypatch, **{option: value}) == 2
    assert http.calls == []


def test_the_step_names_the_check_reads_exist_in_the_release_workflow() -> None:
    """A renamed step would turn every absent mirror tag into 'undetermined'."""
    steps = yaml.safe_load(RELEASE_IMAGE.read_text(encoding="utf-8"))["jobs"]["image"]["steps"]
    names = {step.get("name") for step in steps}
    assert set(_load().MIRROR_STEPS) == {LOGIN, PROMOTE, MOVE} <= names
