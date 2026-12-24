"""Langfuse + NovaFabric offline demo (experimental). No Langfuse, no key, no network.

    python examples/langfuse-demo/run.py OUTPUT_DIR

Captures ``agent.py`` twice (a run that works and one that fails) against a stand-in
model, checks both capsules locally, and exports them to a stand-in trace receiver:
while it is down, once it is back, with a lost answer and with a wrong key. Then it
goes the other way, with files shaped like Langfuse's: a span of its SDK, and scores.

Prints ``PASS`` or ``FAIL`` per check, writes ``OUTPUT_DIR/report.json`` and exits 1 on
any ``FAIL``. Everything is made up and stays on this machine. The receiver is NOT
Langfuse: ``NOT_SHOWN`` says what a pass does not tell you.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from novafabric.interop.langfuse_scores import LangfuseScoreResult
    from novafabric.interop.otlp_delivery import DeliveryResult

HERE = Path(__file__).resolve().parent
# Made up, and in two pieces so that no secret scanner reports this file.
KEY = "sk-" + "lf-" + "demo" * 8
FAKE_TOKEN = "sk-" + "ant-" + "A1b2C3d4" * 5
MARK = "CONTENT-MUST-STAY-LOCAL"
COMMENT = "a made-up comment that must not be kept"
NOT_SHOWN = (
    "that a real Langfuse accepts, stores or shows these requests",
    "how Langfuse nests, times, prices or merges the spans",
    "that Langfuse's own SDK and its score export write what these made-up files hold",
    "Langfuse Cloud, access rights, speed, or a run with a real model",
)
EVALUATORS = {"helpful": "API", "correct": "ANNOTATION"}  # score name: Langfuse source

CHECKS: list[tuple[str, str, Callable[[Demo], None]]] = []


def check(name: str, text: str) -> Callable[[Callable[[Demo], None]], Callable[[Demo], None]]:
    def add(function: Callable[[Demo], None]) -> Callable[[Demo], None]:
        CHECKS.append((name, text, function))
        return function

    return add


def expect(actual: object, wanted: object, what: str) -> None:
    if actual != wanted:
        raise AssertionError(f"{what}: expected {wanted!r}, got {actual!r}")


def _nova(*args: object, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *map(str, args)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def _novafabric() -> dict[str, str]:
    """The version that ran, and whether it was installed or read from a source tree."""
    import novafabric

    package = Path(novafabric.__file__).resolve()
    installed = package.is_relative_to(Path(sysconfig.get_path("purelib")).resolve())
    return {"version": novafabric.__version__, "from": "installed" if installed else "source tree"}


def _records(capsule: Path, stream: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule / stream).read_text("utf-8").splitlines()]


def _files(folder: Path) -> dict[str, str]:
    """The SHA-256 of every file below *folder*."""
    return {
        str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


def _attributes(span: dict[str, Any]) -> dict[str, Any]:
    """The span's scalar attributes; an OTLP/JSON integer is a string."""
    found: dict[str, Any] = {}
    for item in span["attributes"]:
        value = item["value"]
        if "intValue" in value:
            found[item["key"]] = int(value["intValue"])
        else:
            found[item["key"]] = value.get("stringValue")
    return found


class Demo:
    """The two stand-in servers, the capsules and what the exporter makes of them."""

    def __init__(self, out: Path) -> None:
        from stand_ins import ModelStandIn, ReceiverStandIn

        self.out = out
        self.content = f"{MARK} {FAKE_TOKEN}"
        self.model = ModelStandIn(self.content)
        self.receiver = ReceiverStandIn(KEY)
        self.receiver.stop()  # it has a port, but nothing answers there yet
        self.capsules: dict[str, Path] = {}
        self.before: dict[str, dict[str, str]] = {}

    def capture(self, mode: str) -> None:
        env = {
            **os.environ,
            "NOVAFABRIC_URL_REGISTRY": str(self.out / "model-hosts.yaml"),
            "DEMO_MODEL_URL": f"{self.model.url}/v1/chat/completions",
            "DEMO_CONTENT": self.content,
        }
        if mode == "fail":  # one capsule that holds the tool arguments and results too
            env["NOVA_CAPTURE_LEVEL"] = "forensic"
        base = self.out / "capsules" / mode
        agent = (sys.executable, HERE / "agent.py", mode)
        done = _nova("capture", "--output-dir", base, "--", *agent, env=env)
        expect(done.returncode, 0 if mode == "ok" else 3, f"exit code of {mode}; {done.stderr}")
        (manifest,) = base.glob("*/capsule.yaml")
        self.capsules[mode] = manifest.parent
        self.before[mode] = _files(manifest.parent)

    def request(self, mode: str) -> dict[str, Any]:
        """What the exporter sends for this run. No network."""
        from novafabric.interop.otlp_export import build_trace_request

        return build_trace_request(self.capsules[mode])

    def spans(self, mode: str) -> list[dict[str, Any]]:
        spans = self.request(mode)["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert isinstance(spans, list)
        return spans

    def export(self, capsule: Path, key: str = KEY) -> tuple[DeliveryResult, dict[str, Any]]:
        """Send one capsule as the Langfuse guide says; the result and its receipt."""
        from stand_ins import TRACES

        from novafabric.interop.otlp_delivery import deliver_capsule

        result = deliver_capsule(
            capsule,
            self.receiver.url + TRACES,
            allowed_hosts=["127.0.0.1"],
            receipt_dir=self.out / "receipts",
            headers={
                "Authorization": f"Bearer {key}",
                "langfuse-project-id": "made-up-project",
                "x-langfuse-ingestion-version": "4",
            },
        )
        assert result.receipt_path is not None
        receipt: dict[str, Any] = json.loads(result.receipt_path.read_text("utf-8"))
        return result, receipt

    def score(self, name: str, value: float | bool, subject: dict[str, str]) -> dict[str, Any]:
        """One score in the shape of Langfuse's ``GET /api/public/v3/scores``."""
        return {
            "id": f"score-{name}",
            "projectId": "made-up-project",
            "name": name,
            "source": EVALUATORS[name],
            "timestamp": "2026-12-01T10:00:00.000Z",
            "comment": COMMENT,
            "metadata": {},
            "subject": subject,
            "dataType": "BOOLEAN" if isinstance(value, bool) else "NUMERIC",
            "value": value,
        }

    def scores(self) -> list[dict[str, Any]]:
        """A score on the run that works, and one on its tool call."""
        root, *_, tool = self.spans("ok")
        on_tool = {"kind": "observation", "id": tool["spanId"], "traceId": root["traceId"]}
        return [
            self.score("helpful", 0.25, {"kind": "trace", "id": root["traceId"]}),
            self.score("correct", True, on_tool),
        ]

    def read_scores(self, scores: list[dict[str, Any]]) -> LangfuseScoreResult:
        """Read *scores* from a file, with what the user has to state about them."""
        from novafabric.eval.annotation_store import annotation_subject_digest
        from novafabric.eval.scores import ScoreSource
        from novafabric.interop.langfuse_scores import EvaluatorBinding, read_langfuse_scores

        path = self.out / "langfuse-scores.json"
        path.write_text(json.dumps({"data": scores, "meta": {"limit": 100}}), "utf-8")
        (call,) = _records(self.capsules["ok"], "tool-calls.jsonl")
        root, *_, tool = self.spans("ok")
        subjects = {
            ("trace", root["traceId"]): annotation_subject_digest(self.capsules["ok"]),
            ("observation", tool["spanId"]): call["extensions"]["io.novafabric.result_digest"],
        }
        evaluators = {
            (name, source): EvaluatorBinding(
                evaluator_id=f"made-up-{name}",
                eval_card_digest="sha256:" + "c" * 64,
                source=ScoreSource.CODE if source == "API" else None,
            )
            for name, source in EVALUATORS.items()
        }
        return read_langfuse_scores(path, subjects=subjects, evaluators=evaluators)


# -- on this machine, while nothing answers at the receiver's address --------------------


@check("capture", "a run that works and one that fails are captured, with every call")
def _(demo: Demo) -> None:
    # The model is on this machine, so capture has to be told that it is one.
    (demo.out / "model-hosts.yaml").write_text(
        f'patterns:\n  - match: "{demo.model.url}/"\n    gen_ai_system: "demo"\n', "utf-8"
    )
    done = _nova("seal", "init")  # a local, self-asserted key under NOVAFABRIC_HOME
    expect(done.returncode, 0, f"exit code of nova seal init; {done.stderr}")
    with ThreadPoolExecutor() as pool:
        list(pool.map(demo.capture, ("ok", "fail")))
    calls = {
        mode: [
            [call["status"] for call in _records(capsule, stream)]
            for stream in ("model-calls.jsonl", "tool-calls.jsonl")
        ]
        for mode, capsule in demo.capsules.items()
    }
    both = ["success", "error"]
    expect(calls, {"ok": [["success"], ["success"]], "fail": [both, both]}, "recorded calls")


@check("local-checks", "nova verify, validate and replay --mode forensic pass for both runs")
def _(demo: Demo) -> None:
    commands: list[tuple[object, ...]] = []
    for mode, capsule in demo.capsules.items():
        replays = demo.out / "replays" / mode
        commands += [
            ("verify", capsule),
            ("validate", capsule),
            ("replay", capsule, "--mode", "forensic", "--output-dir", replays),
        ]
    expect(len(commands), 6, "commands")
    with ThreadPoolExecutor(max_workers=3) as pool:
        for command, done in zip(commands, pool.map(lambda c: _nova(*c), commands), strict=True):
            expect(done.returncode, 0, f"nova {command[0]}; {done.stdout}{done.stderr}")


@check("receiver-down", "an export that reaches nothing is tried three times; its receipt says so")
def _(demo: Demo) -> None:
    result, receipt = demo.export(demo.capsules["fail"])
    expect([a["status"] for a in receipt["attempts"]], ["unreachable"] * 3, "attempts")
    expect((result.status, result.possibly_delivered), ("unreachable", False), "result")


# -- to the receiver ---------------------------------------------------------------------


@check("retry-after-down", "sent again once the receiver is back, the failed run arrives once")
def _(demo: Demo) -> None:
    demo.receiver.start()
    result, receipt = demo.export(demo.capsules["fail"])
    expect((result.status, result.attempts), ("accepted", 1), "result")
    (body,) = demo.receiver.bodies
    expect(json.loads(body), demo.request("fail"), "the request, compared with the capsule's")
    expect(receipt["request_sha256"], hashlib.sha256(body).hexdigest(), "digest in the receipt")


@check("spans", "it is one trace: the run, its calls, their errors, the model and the tokens")
def _(demo: Demo) -> None:
    from stand_ins import TOKENS

    spans = demo.receiver.spans()
    root, *calls = spans
    parents = {(span["traceId"], span.get("parentSpanId")) for span in calls}
    expect(parents, {(root["traceId"], root["spanId"])}, "trace and parent of the calls")
    expect(_attributes(root)["gen_ai.agent.id"], demo.capsules["fail"].name, "run id")
    found = [(span["name"], span.get("status", {}).get("code") == 2) for span in spans]
    wanted = [
        ("invoke_agent agent", True),
        ("chat demo-model", False),
        ("chat demo-broken-model", True),
        ("execute_tool look_up_order", False),
        ("execute_tool look_up_refund", True),
    ]
    expect(found, wanted, "names, and which are errors")
    first = _attributes(calls[0])
    tokens = (first["gen_ai.usage.input_tokens"], first["gen_ai.usage.output_tokens"])
    expect(tokens, TOKENS, "tokens")


@check("lost-answer", "after a lost answer the same bytes are sent again; the receipt says so")
def _(demo: Demo) -> None:
    demo.receiver.lose_next_answer = True
    result, receipt = demo.export(demo.capsules["ok"])
    expect([a["status"] for a in receipt["attempts"]], ["unconfirmed", "accepted"], "attempts")
    expect((result.possibly_delivered, receipt["possibly_duplicated"]), (True, True), "receipt")
    _, first, second = demo.receiver.bodies
    expect(first == second, True, "the two requests are the same bytes")


@check("wrong-key", "a wrong key is reported as rejected and is not tried again")
def _(demo: Demo) -> None:
    kept = len(demo.receiver.bodies)
    _, receipt = demo.export(demo.capsules["ok"], key="not-" + KEY)
    attempts = [(a["status"], a["http_status"]) for a in receipt["attempts"]]
    expect(attempts, [("rejected", 401)], "attempts")
    expect(len(demo.receiver.bodies), kept, "requests the receiver kept")


@check("no-content", "no prompt, answer, tool data or key is sent; a made-up token is not stored")
def _(demo: Demo) -> None:
    for stream in ("model-calls.jsonl", "tool-calls.jsonl"):
        text = (demo.capsules["fail"] / stream).read_text("utf-8")
        expect(MARK in text, True, f"{stream} holds content, so that something could leak")
    secrets = (FAKE_TOKEN.encode(), KEY.encode())
    expect(len(demo.receiver.bodies), 3, "requests")
    for body in demo.receiver.bodies:
        expect([s for s in (MARK.encode(), *secrets) if s in body], [], "content in a request")
    for path in sorted(demo.out.rglob("*")):
        data = path.read_bytes() if path.is_file() else b""
        expect([s for s in secrets if s in data], [], f"made-up secrets in {path.name}")


@check("tampered", "a capsule whose failed call was made to look good is refused and not sent")
def _(demo: Demo) -> None:
    from novafabric.interop.otlp_export import OtlpExportError

    tampered = demo.out / "tampered"
    shutil.copytree(demo.capsules["fail"], tampered)
    calls = tampered / "tool-calls.jsonl"
    text = calls.read_text("utf-8")
    expect(text.count('"status":"error"'), 1, "failed tool calls to hide")
    calls.write_text(text.replace('"status":"error"', '"status":"success"'), "utf-8")
    kept = len(demo.receiver.bodies)
    try:
        demo.export(tampered)
    except OtlpExportError:
        pass
    else:
        raise AssertionError("the altered capsule was exported")
    expect(len(demo.receiver.bodies), kept, "requests the receiver kept")
    done = _nova("verify", tampered)
    named = "tool-calls.jsonl" in done.stdout + done.stderr
    expect((done.returncode, named), (1, True), "nova verify fails and names the altered file")


# -- the way back: files shaped like Langfuse's ------------------------------------------


@check("prompt-link", "an imported span shaped like the Langfuse SDK's keeps its prompt version")
def _(demo: Demo) -> None:
    from novafabric.otel import ingest_otlp_json, write_ingest_capsule

    spans = json.loads((HERE / "langfuse-sdk-spans.json").read_text("utf-8"))
    capsule = write_ingest_capsule(ingest_otlp_json(spans), demo.out / "capsules" / "imported")
    (call,) = _records(capsule, "model-calls.jsonl")
    prefix = "langfuse.observation.prompt"
    stated = [call["otlp.unmapped"][f"{prefix}.{key}"] for key in ("name", "version")]
    expect(stated, ["movie-critic", 3], "prompt")
    tokens = [call[f"gen_ai.usage.{kind}_tokens"] for kind in ("input", "output")]
    expect(tokens, [12, 7], "tokens")
    for path in sorted(capsule.rglob("*")):
        data = path.read_bytes() if path.is_file() else b""
        expect(b"MUST-BE-WITHHELD" in data, False, f"message content in {path.name}")
    manifest = (capsule / "capsule.yaml").read_text("utf-8")
    expect("ingested-otlp" in manifest, True, "the capsule says that it was imported")


@check("scores", "a score file is imported once, as unverified, without the comments")
def _(demo: Demo) -> None:
    from novafabric.eval.score_store import capsule_scores
    from novafabric.interop.langfuse_scores import import_langfuse_scores

    result = demo.read_scores(demo.scores())
    expect(result.unmapped, (), "scores that were not mapped")
    for status in ("imported", "already_imported"):
        items = import_langfuse_scores(demo.capsules["ok"], result)
        expect([(i.status, i.grade) for i in items], [(status, "imported_unverified")] * 2, "items")
    kept = capsule_scores(demo.capsules["ok"])
    wanted = [
        ("helpful", 0.25, "capsule", "langfuse:score-helpful"),
        ("correct", True, "span", "langfuse:score-correct"),
    ]
    found = [(s.name, s.value, s.subject_kind, s.external_ref) for s in kept]
    expect(found, wanted, "scores of the capsule")
    text = "".join(score.model_dump_json() for score in kept)
    expect(COMMENT in text, False, "a comment was kept")


@check("wrong-scores", "a score of another trace or run, or with a changed value, is not written")
def _(demo: Demo) -> None:
    from novafabric.eval.score_store import capsule_scores
    from novafabric.interop.langfuse_scores import import_langfuse_scores

    ok, fail = demo.capsules["ok"], demo.capsules["fail"]
    before = capsule_scores(ok)
    good, _ = demo.scores()
    result = demo.read_scores([{**good, "subject": {"kind": "trace", "id": "0" * 32}}])
    reasons = [item.reason for item in result.unmapped]
    expect((result.mapped, reasons), ((), ["subject_not_bound"]), "a trace that was not named")
    items = import_langfuse_scores(fail, demo.read_scores([good]))
    expect([i.status for i in items], ["subject_not_in_capsule"], "a score of the other run")
    items = import_langfuse_scores(ok, demo.read_scores([{**good, "value": 0.9}]))
    expect([i.status for i in items], ["conflict"], "the same score with another value")
    expect((capsule_scores(ok), capsule_scores(fail)), (before, []), "scores of the two runs")


@check("unchanged", "after all this both capsules are byte for byte the same and still verify")
def _(demo: Demo) -> None:
    expect({mode: _files(path) for mode, path in demo.capsules.items()}, demo.before, "files")
    for capsule in demo.capsules.values():
        expect(_nova("verify", capsule).returncode, 0, "exit code of nova verify")


def _flow(out: Path) -> dict[str, Any]:
    """Every check in order. Runs in the isolated child process that ``run`` starts."""
    novafabric = _novafabric()
    sys.stdout.write(
        f"NovaFabric {novafabric['version']} ({novafabric['from']}); Langfuse: a stand-in\n"
    )
    demo = Demo(out)
    results: dict[str, str] = {}
    for name, text, function in CHECKS:
        try:
            function(demo)
            results[name] = "PASS"
            line = f"PASS  {name}: {text}\n"
        except Exception as exc:
            results[name] = "FAIL"
            line = f"FAIL  {name}: {text}\n      {type(exc).__name__}: {exc}\n"
        sys.stdout.write(line)
        sys.stdout.flush()
    passed = list(results.values()).count("PASS")
    sys.stdout.write(f"{passed} of {len(results)} checks passed. This does not show:\n")
    sys.stdout.writelines(f"  - {line}\n" for line in NOT_SHOWN)
    return {
        "langfuse": "stand-in",
        "novafabric": novafabric,
        "checks": results,
        "not_shown": list(NOT_SHOWN),
        "capsules": {mode: str(path) for mode, path in demo.capsules.items()},
    }


def run(out: Path) -> dict[str, Any]:
    """Run the demo once in the new directory *out* and return the report."""
    out = out.resolve()
    out.mkdir(parents=True)
    # Nothing of the caller's NovaFabric state, Langfuse settings or proxies.
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("NOVA", "LANGFUSE_", "OTEL_"))
        and not name.upper().endswith("_PROXY")
    }
    env["NOVAFABRIC_HOME"] = str(out / "home")
    done = subprocess.run(
        [sys.executable, Path(__file__).resolve(), "--child", str(out)],
        env=env,
        timeout=900,
        check=False,
    )
    if done.returncode:
        raise RuntimeError(f"the demo stopped with exit code {done.returncode}")
    report: dict[str, Any] = json.loads((out / "report.json").read_text(encoding="utf-8"))
    return report


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "--child":
        out = Path(argv[1])
        text = json.dumps(_flow(out), indent=2) + "\n"
        (out / "report.json").write_text(text, encoding="utf-8")
        return 0
    if len(argv) != 1:
        sys.stderr.write("usage: run.py OUTPUT_DIR (a directory that does not exist)\n")
        return 2
    try:
        report = run(Path(argv[0]))
    except FileExistsError:
        sys.stderr.write(f"{argv[0]} exists already; name a new directory\n")
        return 2
    return 0 if set(report["checks"].values()) == {"PASS"} else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
