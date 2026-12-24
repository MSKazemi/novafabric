"""What the OTLP export makes of Langfuse's own answers, against a local stub.

The answers in ``ANSWERS`` are written from Langfuse's source at a pinned commit, not
recorded, so nothing here shows that a real server gives them. The ``answers`` check of
``integrations/langfuse/live/check.py`` compares the reachable ones with a real server.
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import json
import re
import threading
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from novafabric.interop import otlp_delivery
from novafabric.interop.otlp_delivery import DeliveryResult, deliver_capsule
from novafabric.interop.otlp_export import export_capsule

REPO = Path(__file__).parents[2]
ANSWERS = REPO / "tests/fixtures/otlp/langfuse-4.104.0-answers.json"
GUIDE = REPO / "docs/integrations/langfuse.md"
FIXTURE: dict[str, Any] = json.loads(ANSWERS.read_text(encoding="utf-8"))
CASES: dict[str, dict[str, Any]] = {case["id"]: case for case in FIXTURE["cases"]}
ACCEPTED = CASES["accepted"]
RUN_ID = "01HZY0000000000000000000AA"

# (outcome, sent again, possibly delivered)
WANTED = {
    "accepted": ("accepted", False, True),
    "accepted-nothing": ("accepted", False, True),
    "bad-content-type": ("rejected", False, False),
    "bad-json": ("rejected", False, False),
    "bad-protobuf": ("rejected", False, False),
    "span-without-ids": ("rejected", False, False),
    "newer-ingestion-version": ("rejected", False, False),
    "wrong-key": ("rejected", False, False),
    "other-project": ("rejected", False, False),
    "usage-limit": ("rejected", False, False),
    "project-not-found": ("rejected", False, False),
    "wrong-method": ("rejected", False, False),
    "too-large": ("rejected", False, False),
    "rate-limited": ("retryable", True, False),
    "server-error": ("rejected", False, True),
    "database-down": ("retryable", True, False),
    "storage-throttled": ("retryable", True, False),
}


@dataclass
class Received:
    method: str
    path: str
    headers: dict[str, str]
    body: bytes


@dataclass
class Stub:
    """Answers with what *answer* picks for the request."""

    answer: Callable[[Received], dict[str, Any]]
    port: int = 0
    received: list[Received] = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{FIXTURE['path']}"

    def script(self, *cases: dict[str, Any]) -> None:
        """Answer with each case in turn, then repeat the last one."""
        self.answer = lambda _: cases[min(len(self.received), len(cases)) - 1]


@pytest.fixture
def stub() -> Iterator[Stub]:
    state = Stub(lambda _: ACCEPTED)

    class Handler(BaseHTTPRequestHandler):
        def _reply(self) -> None:
            length = int(self.headers.get("content-length", "0"))
            headers = {key.lower(): value for key, value in self.headers.items()}
            request = Received(self.command, self.path, headers, self.rfile.read(length))
            state.received.append(request)
            case = state.answer(request)
            body = json.dumps(case["body"], ensure_ascii=False).encode()
            self.send_response(case["status"])
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("content-length", str(len(body)))
            for key, value in case["headers"].items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        do_GET = do_POST = _reply  # noqa: N815 -- http.server's names

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state.port = server.server_address[1]
    yield state
    server.shutdown()
    server.server_close()


@pytest.fixture(autouse=True)
def waits(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The delays between attempts, recorded instead of slept."""
    recorded: list[float] = []
    monkeypatch.setattr(otlp_delivery, "_sleep", recorded.append)
    return recorded


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN_ID, "status": "success", "agent_name": "planner"}),
        encoding="utf-8",
    )
    (directory / "model-calls.jsonl").write_text(
        json.dumps({"gen_ai.request.model": "model-a"}) + "\n", encoding="utf-8"
    )
    return directory


def _deliver(capsule: Path, stub: Stub, **kwargs: Any) -> DeliveryResult:
    return deliver_capsule(
        capsule,
        stub.url,
        allowed_hosts=("127.0.0.1",),
        receipt_dir=capsule.parent / "receipts",
        **kwargs,
    )


def _texts(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, str):
        yield value


# -- the exporter ---------------------------------------------------------------


def test_every_answer_has_an_expected_outcome() -> None:
    assert set(CASES) == set(WANTED)


@pytest.mark.parametrize("name", list(WANTED))
def test_each_answer_is_reported_as_what_it_means(
    capsule: Path, stub: Stub, waits: list[float], name: str
) -> None:
    outcome, again, possibly = WANTED[name]
    stub.script(CASES[name])

    result = _deliver(capsule, stub, max_attempts=2)

    attempts = 2 if again else 1
    assert (result.status, result.attempts) == (outcome, attempts)
    assert len(stub.received) == attempts
    assert len(waits) == attempts - 1
    assert result.receipt_path is not None
    text = result.receipt_path.read_text(encoding="utf-8")
    receipt = json.loads(text)
    assert receipt["outcome"] == outcome
    assert receipt["possibly_delivered"] is result.possibly_delivered is possibly
    assert [a["http_status"] for a in receipt["attempts"]] == [CASES[name]["status"]] * attempts
    # An answer can name a project or a key: none of its text is kept.
    for answered in _texts(CASES[name]["body"]):
        if len(answered) > 5:
            assert answered not in text
            assert answered not in repr(result)

    assert export_capsule(capsule, stub.url).status == outcome


@pytest.mark.parametrize("name", [name for name, wanted in WANTED.items() if wanted[1]])
def test_a_passing_refusal_is_sent_again_after_the_time_langfuse_asks_for(
    capsule: Path, stub: Stub, waits: list[float], name: str
) -> None:
    stub.script(CASES[name], ACCEPTED)

    result = _deliver(capsule, stub)

    assert (result.status, result.attempts) == ("accepted", 2)
    first, second = stub.received
    assert first.body == second.body
    (wait,) = waits
    assert float(CASES[name]["headers"].get("Retry-After", 0)) <= wait <= 30


def test_only_the_status_makes_an_answer_accepted() -> None:
    """No refusal or failure of Langfuse may read as a delivery."""
    for name, case in CASES.items():
        assert (WANTED[name][0] == "accepted") is (case["status"] == 200), name


# -- the file ---------------------------------------------------------------------


def test_the_answers_name_their_source_and_hold_no_key() -> None:
    assert re.fullmatch(r"[0-9a-f]{40}", FIXTURE["commit"])
    assert "not recorded" in FIXTURE["about"]
    for name, case in CASES.items():
        assert case["source"], name
        # The self-hosted server of the live check cannot give these.
        assert not (case["cloud_only"] and case["request"]), name
    text = ANSWERS.read_text(encoding="utf-8")
    assert not re.search(r"[sp]k-lf-|Bearer |Basic |://(?!github\.com/langfuse/langfuse\")", text)


# -- the live check -----------------------------------------------------------------


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "langfuse_live_check", REPO / "integrations/langfuse/live/check.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _like_langfuse(request: Received) -> dict[str, Any]:
    """The case whose request this is."""
    user, key = (
        base64.b64decode(request.headers["authorization"].removeprefix("Basic "))
        .decode()
        .split(":")
    )
    if request.method != "POST":
        return CASES["wrong-method"]
    if key == "sk-lf-" + "0" * 32:
        return CASES["wrong-key"]
    if user == "a-project-of-someone-else":
        return CASES["other-project"]
    for case in CASES.values():
        sent = case["request"]
        if sent and sent["sign_in"] == "own" and sent["method"] == "POST":
            if sent["body"].encode() == request.body and all(
                request.headers.get(k) == v for k, v in sent["headers"].items()
            ):
                return case
    raise AssertionError(f"no case sends {request}")


def test_the_live_check_compares_the_answers_it_can_get(
    check: ModuleType, stub: Stub, tmp_path: Path
) -> None:
    stub.answer = _like_langfuse
    live = check.Live(tmp_path)
    live.port = stub.port

    check.compare_answers(live, json.loads(check.ANSWERS.read_text(encoding="utf-8")))

    assert check.ANSWERS == ANSWERS
    assert len(stub.received) == sum(1 for case in CASES.values() if case["request"]) == 9
    assert {request.path for request in stub.received} == {FIXTURE["path"]}


@pytest.mark.parametrize(
    ("name", "changed", "message"),
    [
        ("wrong-key", {"status": 200}, "status of wrong-key"),
        ("bad-json", {"body": {"error": "other words"}}, "body of bad-json"),
        ("wrong-method", {"headers": {"Allow": "POST"}}, "Allow of wrong-method"),
    ],
)
def test_the_live_check_fails_when_an_answer_differs(
    check: ModuleType,
    stub: Stub,
    tmp_path: Path,
    name: str,
    changed: dict[str, Any],
    message: str,
) -> None:
    stub.answer = _like_langfuse
    live = check.Live(tmp_path)
    live.port = stub.port
    fixture = copy.deepcopy(FIXTURE)
    next(case for case in fixture["cases"] if case["id"] == name).update(changed)

    with pytest.raises(AssertionError, match=message):
        check.compare_answers(live, fixture)


def test_the_live_check_does_not_pass_on_nothing_or_on_another_version(
    check: ModuleType, tmp_path: Path
) -> None:
    live = check.Live(tmp_path)

    with pytest.raises(AssertionError, match="checks nothing"):
        check.compare_answers(live, {**FIXTURE, "cases": [ACCEPTED]})
    with pytest.raises(AssertionError, match="the file"):
        check.compare_answers(live, {**FIXTURE, "langfuse_version": "4.0.0"})


# -- the guide ----------------------------------------------------------------------


def test_the_guide_names_the_versions_that_the_live_check_uses(check: ModuleType) -> None:
    guide = GUIDE.read_text(encoding="utf-8")

    assert f"| Langfuse, self-hosted | {check.LANGFUSE_VERSION} |" in guide
    assert f"| Langfuse's Python SDK | {check.SDK_VERSION} |" in guide
    assert check.LANGFUSE_VERSION == FIXTURE["langfuse_version"]
