"""Run:ai reference workload, offline (experimental). No Run:ai, no cluster, no network.

    python examples/runai-reference/run.py OUTPUT_DIR

Captures ``agent.py`` against a loopback model, compares what the capsule holds
with what the model server and the tool body counted, binds the capsule to the
synthetic Run:ai exports and checks the signed statement against an Evidence
Bundle. The workload and audit records are invented: the link between them and
this run is stated, not observed.

Needs the ``openai`` package; exits 77 without it.
"""

from __future__ import annotations

import http.server
import importlib.util
import json
import os
import platform
import subprocess
import sys
import threading
from importlib import metadata
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
FIXTURES = HERE.parents[1] / "tests" / "fixtures" / "runai"
SCOPE = (
    "--source-version", "3.0",
    "--cluster-id", "c1111111-1111-4111-8111-111111111111",
    "--project-id", "4001",
    "--workload-id", "a1111111-1111-4111-8111-111111111111",
    "--audit-entity-type", "workload",
)  # fmt: skip
SENTINEL = "sentinel-7f3a"
NOT_RUN = (
    "runai_cluster",
    "openshift",
    "plain_kubernetes",
    "gpu_metrics",
    "scale",
    "workload_pod_uid_link",
    "scheduler_replay",
)
_REPLY = json.dumps(
    {
        "id": "chatcmpl-synthetic",
        "object": "chat.completion",
        "created": 0,
        "model": "synthetic-reference-1",
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "ok"},
            }
        ],
    }
).encode()


class _Model(http.server.BaseHTTPRequestHandler):
    """The fixed model. It counts the requests that carry the tool's result."""

    requests = 0

    def do_POST(self) -> None:  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).requests += SENTINEL.encode() in body
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(_REPLY)))
        self.end_headers()
        self.wfile.write(_REPLY)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass


def check_capture(capsule: Path, *, model_calls: int, tool_calls: int) -> dict[str, Any]:
    """Compare the capsule's records with the independently witnessed counts.

    ``unknown`` when nothing was witnessed: an empty capsule then proves nothing.
    """
    report: dict[str, Any] = {}
    for kind, witnessed in (("model_calls", model_calls), ("tool_calls", tool_calls)):
        stream = capsule / f"{kind.replace('_', '-')}.jsonl"
        recorded = len(stream.read_text("utf-8").splitlines()) if stream.is_file() else 0
        state = "unknown" if not witnessed else "match" if recorded == witnessed else "mismatch"
        report[kind] = {"witnessed": witnessed, "recorded": recorded, "state": state}
    return report


def _nova(env: dict[str, str], *args: object) -> str:
    done = subprocess.run(
        [sys.executable, "-m", "novafabric.cli.main", *map(str, args)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    # `verify` exits 1 or 3 with a verdict on stdout; the caller reports it.
    if done.returncode and args[:3] != ("evidence", "runai", "verify"):
        raise RuntimeError(f"nova {args[0]} exited {done.returncode}: {done.stderr[-2000:]}")
    return done.stdout.strip()


def run(out: Path) -> dict[str, Any]:
    """Run the whole flow once in the new directory *out* and return the report."""
    from novafabric.evidence.signing import generate_keypair

    out = out.resolve()
    out.mkdir(parents=True)
    (out / "sentinel.txt").write_text(SENTINEL + "\n", encoding="utf-8")
    key, public_key = generate_keypair(out / "keys")

    # Nothing of the caller's NovaFabric state, proxies or provider keys.
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(("NOVA", "OPENAI_"))
        and not name.upper().endswith("_PROXY")
    }
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    _Model.requests = 0
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env.update(
        NOVAFABRIC_HOME=str(out / "home"),
        OPENAI_BASE_URL=f"http://127.0.0.1:{server.server_port}/v1",
        REFERENCE_SENTINEL=str(out / "sentinel.txt"),
        REFERENCE_WITNESS=str(out / "witness.json"),
    )
    try:
        _nova(env, "capture", "--output-dir", out / "capsules", "--",
              sys.executable, HERE / "agent.py")  # fmt: skip
    finally:
        server.shutdown()
        server.server_close()

    (capsule,) = [p for p in (out / "capsules").iterdir() if (p / "capsule.yaml").is_file()]
    witness = json.loads((out / "witness.json").read_text(encoding="utf-8"))
    checked = check_capture(
        capsule, model_calls=_Model.requests, tool_calls=witness["tool_executions"]
    )

    statement, bundle = out / "runai.intoto.json", out / "bundle.zip"
    exports = (
        "--workloads", FIXTURES / "workloads.json",
        "--audit", FIXTURES / "audit.json",
    )  # fmt: skip
    _nova(env, "evidence", "runai", "import", *exports, *SCOPE,
          "--key", key, "--capsule", capsule, "-o", statement)  # fmt: skip
    _nova(env, "export-evidence", capsule, "--key", key, "--output", bundle)
    verdict = _nova(env, "evidence", "runai", "verify", statement, "--pubkey", public_key,
                    *exports, "--bundle", bundle)  # fmt: skip
    status, _, reasons = verdict.partition(" ")

    report = {
        "run_id": capsule.name,
        "capsule": str(capsule),
        "statement_file": str(statement),
        "bundle": str(bundle),
        "public_key": str(public_key),
        "capture": checked,
        "statement": {"status": status, "reasons": reasons.split()},
        "not_run": list(NOT_RUN),
        "versions": {
            "python": platform.python_version(),
            **{name: metadata.version(name) for name in ("novafabric", "openai")},
        },
    }
    (out / "report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("usage: run.py OUTPUT_DIR (a directory that does not exist)\n")
        return 2
    if importlib.util.find_spec("openai") is None:
        sys.stderr.write("the `openai` package is not installed; skipping\n")
        return 77
    report = run(Path(argv[0]))
    sys.stdout.write(json.dumps(report, indent=2) + "\n")
    states = {entry["state"] for entry in report["capture"].values()}
    return 0 if states == {"match"} and report["statement"]["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
