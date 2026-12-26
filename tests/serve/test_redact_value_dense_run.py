"""``POST /api/runs/{run_id}/redact`` on a run that is nearly all tiny JSON values.

A few megabytes of ``{}`` hold millions of values, and parsing them once took minutes.
The route has no dry run: asking for one is refused before the run is read. A server that
others reach refuses a run over the value limit and names the limit. A local server has no
such limit unless one is set, so there the scan's time must follow the size of the run, not
its values.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture import secrets  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.diff_limits import DEFAULT_MAX_DIFF_VALUES  # noqa: E402

TOKEN = "value-dense-" + "token-0123456789"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
#: A proxied caller is not provably on this machine, so the shared limits apply.
PROXIED = {**HEADERS, "x-forwarded-for": "192.0.2.7"}
ROUTE = "/api/runs/run-1/redact"
SECRET = "AKIA" + "ABCDEFGHIJKLMNOP"


def _dense_run(tmp_path: Path, values: int) -> Path:
    """One record of *values* empty objects (3 bytes each), then one with a secret."""
    cap = tmp_path / "runs" / "run-1"
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: run-1\n")
    dense = '{"v":[' + ",".join(["{}"] * values) + "]}\n"
    (cap / "trace.jsonl").write_text(dense + json.dumps({"k": SECRET}) + "\n")
    return cap


def _client(cap: Path, **limits: int) -> TestClient:
    return TestClient(
        create_app(
            token=TOKEN,
            capsule_dir=cap.parent,
            db_path=cap.parents[1] / "registry.db",
            static_dir=None,
            loopback_bind=True,
            **limits,
        )
    )


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The runs a scan was started on."""
    started: list[str] = []
    real = secrets.SecretScannerV0.scan_and_redact

    def scan(self: Any) -> dict[str, Any]:
        started.append(self._run_id)
        return real(self)

    monkeypatch.setattr(secrets.SecretScannerV0, "scan_and_redact", scan)
    return started


@pytest.mark.parametrize(
    ("headers", "extra", "status", "named"),
    [
        (HEADERS, {"dry_run": True}, 422, ("dry_run",)),
        (
            PROXIED,
            {},
            413,
            ("trace.jsonl", f"{DEFAULT_MAX_DIFF_VALUES:,}", "--max-diff-values"),
        ),
    ],
    ids=["dry-run", "over-the-value-limit"],
)
def test_a_value_dense_run_is_refused_unscanned_and_the_answer_says_why(
    tmp_path: Path,
    scans: list[str],
    headers: dict[str, str],
    extra: dict[str, Any],
    status: int,
    named: tuple[str, ...],
) -> None:
    cap = _dense_run(tmp_path, DEFAULT_MAX_DIFF_VALUES + 1)
    before = {p.name: p.read_bytes() for p in cap.iterdir()}

    with _client(cap) as client:
        answer = client.post(ROUTE, headers=headers, json={"confirmed": True, **extra})

    assert answer.status_code == status, answer.text
    for text in named:
        assert text in answer.text
    assert scans == []
    assert {p.name: p.read_bytes() for p in cap.iterdir()} == before


@pytest.mark.parametrize("source", ["option", "environment"])
def test_a_limit_set_on_a_local_server_is_kept_and_named(
    tmp_path: Path, scans: list[str], monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """A local server has no limit of its own; one that is set holds there too."""
    limits = {"max_diff_values": 1000} if source == "option" else {}
    if source == "environment":
        monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_VALUES", "1000")
    over = _dense_run(tmp_path / "over", 2000)
    before = {p.name: p.read_bytes() for p in over.iterdir()}
    with _client(over, **limits) as client:
        answer = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert answer.status_code == 413, answer.text
    for text in ("trace.jsonl", "1,000", "--max-diff-values", "NOVA_SERVE_MAX_DIFF_VALUES"):
        assert text in answer.text
    assert scans == []
    assert {p.name: p.read_bytes() for p in over.iterdir()} == before

    within = _dense_run(tmp_path / "within", 200)  # an empty object counts as three values
    with _client(within, **limits) as client:
        answer = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
    assert answer.status_code == 200, answer.text
    assert answer.json()["findings_count"] == 1


def test_the_limits_do_not_count_files_under_outputs_which_are_still_redacted(
    tmp_path: Path, scans: list[str]
) -> None:
    """The limits bound one record file at a time, not the run, so not the time."""
    cap = _dense_run(tmp_path, 10)
    (cap / "outputs").mkdir()
    large = cap / "outputs" / "data.json"
    large.write_text('{"v":[' + ",".join(["{}"] * 5000) + '],"k":"' + SECRET + '"}\n')

    with _client(cap, max_diff_bytes=1000, max_diff_values=1000) as client:
        answer = client.post(ROUTE, headers=PROXIED, json={"confirmed": True})

    assert answer.status_code == 200, answer.text
    assert answer.json()["findings_count"] == 2
    assert SECRET not in large.read_text()


def test_a_local_redaction_takes_time_by_size_not_by_values(
    tmp_path: Path, scans: list[str]
) -> None:
    """docs/benchmarks.md records the measured seconds; this holds only the growth."""
    seconds: dict[int, float] = {}
    for values in (100_000, 800_000):  # 0.3 and 2.4 MB
        cap = _dense_run(tmp_path / str(values), values)
        with _client(cap) as client:
            start = time.process_time()
            answer = client.post(ROUTE, headers=HEADERS, json={"confirmed": True})
            seconds[values] = time.process_time() - start
        assert answer.status_code == 200, answer.text
        assert answer.json()["findings_count"] == 1
        assert SECRET not in (cap / "trace.jsonl").read_text()

    assert len(scans) == 2
    assert seconds[800_000] < 30, seconds  # 277 s was reported for 16 MB
    # 8x is linear and 64x quadratic; the floor keeps a short first run from deciding.
    assert seconds[800_000] <= 24 * max(seconds[100_000], 0.1), seconds
