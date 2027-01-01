"""Build the Space fixtures from REAL NovaFabric commands, then render ``space/index.html``.

    python tools/build.py fixtures   # real CLI in an isolated sandbox -> fixtures/fixtures.json
    python tools/build.py space      # fixtures + template/index.template.html -> space/index.html
    python tools/build.py all

Nothing here touches the network, a Hugging Face token, or the operator's NovaFabric
home: the sandbox gets a minimal environment of its own (``HOME``, ``XDG_*``,
``NOVAFABRIC_HOME`` and the audit log all point into a temp directory), so a
developer's real capsule store and audit log are never read or written.

What the fixtures are: two capsules produced by ``nova capture`` of the toy agent in
``synthetic_agent.py``, sealed with a throw-away local key (``nova seal init``), plus the
verbatim output of ``nova verify`` (pristine copy, byte-edited copy) and ``nova diff``.
Only the evidence streams are embedded (``tool-calls.jsonl``, ``trace.jsonl``,
``outputs/stdout.txt``) -- never ``env.lock``, ``capsule.yaml`` or any key material,
which carry host and path detail.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURES = ROOT / "fixtures" / "fixtures.json"
TEMPLATE = ROOT / "template" / "index.template.html"
INDEX = ROOT / "space" / "index.html"
PLACEHOLDER = "__FIXTURES_JSON__"

#: Files embedded so the browser can recompute their SHA-256. Chosen because none of
#: them carries a host name, user name, working directory or key.
EMBEDDED = ("tool-calls.jsonl", "trace.jsonl", "outputs/stdout.txt")
#: The one edit the tamper lab (and the CLI tamper transcript) makes: a stock count.
TAMPER_FIND, TAMPER_REPLACE = '"on_hand":0', '"on_hand":9'


class BuildError(RuntimeError):
    """A real command did not behave as the demo claims it does."""


def _sandbox_env(sandbox: Path) -> dict[str, str]:
    # A minimal environment on purpose: ambient NOVAFABRIC_*, HF_TOKEN and friends
    # must not reach the toy agent or the capsule.
    home = sandbox / "home"
    # NOVA_SPACE_BIN_DIR (optional) names a directory holding the `nova` to use, for example
    # a shim that runs the CLI from a source checkout. Default: the one beside this Python.
    first = os.environ.get("NOVA_SPACE_BIN_DIR") or str(Path(sys.executable).parent)
    return {
        "PATH": os.pathsep.join([first, str(Path(sys.executable).parent), "/usr/bin", "/bin"]),
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
        "NOVAFABRIC_HOME": str(sandbox / "nf"),
        "NOVAFABRIC_AUDIT_LOG_PATH": str(sandbox / "audit.log"),
        "NOVAFABRIC_SUGGEST": "0",
        "NOVA_CAPTURE_LEVEL": "forensic",
        "COLUMNS": "100",
        "NO_COLOR": "1",
        "TERM": "dumb",
        "LANG": "C.UTF-8",
    }


def _run(argv: list[str], *, env: dict[str, str], cwd: Path) -> tuple[int, str]:
    proc = subprocess.run(  # noqa: S603 - argv is a fixed list built in this file
        argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=180, check=False
    )
    return proc.returncode, proc.stdout + proc.stderr


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _clean(text: str, sandbox: Path) -> str:
    """Strip sandbox paths and trailing whitespace from a CLI transcript."""
    text = text.replace(str(sandbox), "<sandbox>")
    return "\n".join(line.rstrip() for line in text.strip().splitlines())


def _capture(name: str, source: str, env: dict[str, str], sandbox: Path) -> Path:
    out = sandbox / "caps" / name
    # Relative `python synthetic_agent.py`: the capsule records the command line, and an
    # absolute interpreter or script path would put this machine's layout in the fixture.
    work = sandbox / "agent"
    work.mkdir(exist_ok=True)
    shutil.copy(HERE / "synthetic_agent.py", work / "synthetic_agent.py")
    code, text = _run(
        ["nova", "capture", "-o", str(out), "--", "python", "synthetic_agent.py"],
        env={**env, "DEMO_SOURCE": source},
        cwd=work,
    )
    runs = [p for p in out.iterdir() if p.is_dir()] if out.is_dir() else []
    if code != 0 or len(runs) != 1 or not (runs[0] / ".seal" / "manifest.dsse").is_file():
        raise BuildError(f"capture of run {name} did not produce one sealed capsule:\n{text}")
    return runs[0]


def _payload(capsule: Path) -> dict[str, Any]:
    """The signed statement inside the capsule's DSSE envelope (read, not verified here)."""
    envelope = json.loads((capsule / ".seal" / "manifest.dsse").read_text())
    payload: dict[str, Any] = json.loads(base64.b64decode(envelope["payload"]))
    return payload


def _signed_digests(capsule: Path) -> dict[str, str]:
    return {
        rel: meta["sha256"].removeprefix("sha256:")
        for rel, meta in _payload(capsule)["evidence_digests"].items()
    }


def _events(capsule: Path) -> list[dict[str, Any]]:
    events = []
    lines = (capsule / "tool-calls.jsonl").read_text().splitlines()
    for number, line in enumerate((ln for ln in lines if ln.strip()), start=1):
        rec = json.loads(line)
        events.append({
            "step": number,
            "tool": rec["tool_name"],
            "arguments": rec.get("arguments"),
            "result": (rec.get("result") or {}).get("value"),
            "status": rec["status"],
            "duration_ms": rec["duration_ms"],
            "started_at": rec["started_at"],
        })
    return events


def _first_divergence(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> dict[str, Any] | None:
    def key(e: dict[str, Any]) -> str:
        return json.dumps([e["tool"], e["arguments"], e["result"]], sort_keys=True)

    for i in range(max(len(a), len(b))):
        ea = a[i] if i < len(a) else None
        eb = b[i] if i < len(b) else None
        if ea is None or eb is None or key(ea) != key(eb):
            return {"index": i, "step": i + 1, "a": ea and ea["tool"], "b": eb and eb["tool"]}
    return None


def build_fixtures() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="nf-space-") as tmp:
        sandbox = Path(tmp).resolve()
        (sandbox / "home").mkdir()
        env = _sandbox_env(sandbox)

        _, version = _run(["nova", "--version"], env=env, cwd=sandbox)
        code, text = _run(["nova", "seal", "init"], env=env, cwd=sandbox)
        if code != 0:
            raise BuildError(f"nova seal init failed:\n{text}")

        caps = {
            "a": _capture("a", "fresh", env, sandbox),
            "b": _capture("b", "stale", env, sandbox),
        }

        runs_dir = sandbox / "runs"
        runs_dir.mkdir()
        # Stable directory names so transcripts show `run-a`, not a sandbox path.
        for key, path in caps.items():
            shutil.copytree(path, runs_dir / f"run-{key}")
        shutil.copytree(caps["a"], runs_dir / "run-a-tampered")
        tampered_file = runs_dir / "run-a-tampered" / "tool-calls.jsonl"
        original = tampered_file.read_text()
        if TAMPER_FIND not in original:
            raise BuildError("tamper target not found in tool-calls.jsonl")
        tampered_file.write_text(original.replace(TAMPER_FIND, TAMPER_REPLACE, 1))

        verify_ok = _run(["nova", "verify", "run-a"], env=env, cwd=runs_dir)
        verify_bad = _run(["nova", "verify", "run-a-tampered"], env=env, cwd=runs_dir)
        verify_b = _run(["nova", "verify", "run-b"], env=env, cwd=runs_dir)
        diff = _run(["nova", "diff", "run-a", "run-b"], env=env, cwd=runs_dir)
        if verify_ok[0] != 0 or verify_b[0] != 0:
            raise BuildError(
                f"pristine capsule failed verification:\n{verify_ok[1]}\n{verify_b[1]}"
            )
        if verify_bad[0] != 1:
            raise BuildError(f"tampered capsule did not fail with exit 1:\n{verify_bad[1]}")

        runs: dict[str, Any] = {}
        labels = {"a": "Run A: fresh inventory snapshot", "b": "Run B: stale inventory snapshot"}
        for key, label in labels.items():
            capsule = runs_dir / f"run-{key}"
            digests = _signed_digests(capsule)
            files = {}
            for rel in EMBEDDED:
                raw = (capsule / rel).read_bytes()
                if _sha256(raw) != digests[rel]:
                    raise BuildError(f"{rel} of run {key} does not match its signed digest")
                files[rel] = {
                    "text": raw.decode(),
                    "signed_sha256": digests[rel],
                    "bytes": len(raw),
                }
            runs[key] = {
                "label": label,
                "run_id": _payload(capsule)["run_id"],
                "events": _events(capsule),
                "answer": (capsule / "outputs" / "stdout.txt").read_text().strip(),
                "files": files,
                "signed_digests": digests,
                "verify_command": f"nova verify run-{key}",
                "verify_exit_code": 0,
                "verify_transcript": _clean((verify_ok if key == "a" else verify_b)[1], sandbox),
            }

        version_line = (version.strip().splitlines() or ["unknown"])[-1]
        fixtures = {
            "schema": "novafabric-space-fixtures/1",
            "synthetic": True,
            "novafabric_version": version_line,
            "scenario": (
                "A toy support agent is asked whether SKU-1042 is in stock. "
                "All data is invented."
            ),
            "runs": runs,
            "first_divergence": _first_divergence(runs["a"]["events"], runs["b"]["events"]),
            "tamper": {
                "file": "tool-calls.jsonl",
                "find": TAMPER_FIND,
                "replace": TAMPER_REPLACE,
                "verify_command": "nova verify run-a-tampered",
                "verify_exit_code": verify_bad[0],
                "verify_transcript": _clean(verify_bad[1], sandbox),
            },
            "diff": {"command": "nova diff run-a run-b", "exit_code": diff[0],
                     "transcript": _clean(diff[1], sandbox)},
            "reproduce": [
                "pip install novafabric",
                "export NOVA_CAPTURE_LEVEL=forensic  # record tool arguments and results",
                "nova seal init",
                "DEMO_SOURCE=fresh nova capture -o caps/a -- python synthetic_agent.py",
                "DEMO_SOURCE=stale nova capture -o caps/b -- python synthetic_agent.py",
                "nova verify caps/a/<run-id>",
                "nova diff caps/a/<run-id> caps/b/<run-id>",
                "nova init",
                "nova export-evidence caps/a/<run-id> --key ~/.novafabric/keys/signing_key.pem "
                "--output run-a.zip",
                "nova verify run-a.zip",
            ],
        }
    blob = json.dumps(fixtures, indent=2, sort_keys=True)
    for needle in ("/tmp/", "/home/", "<sandbox>"):
        if needle in blob:
            at = blob.index(needle)
            context = blob[max(0, at - 80):at + 80]
            raise BuildError(f"fixtures leak a sandbox/host path ({needle!r}): ...{context}...")
    FIXTURES.parent.mkdir(parents=True, exist_ok=True)
    FIXTURES.write_text(blob + "\n")
    return fixtures


def render_space() -> str:
    fixtures = json.loads(FIXTURES.read_text())
    # `</` would end the inline <script>; JSON allows the escaped form.
    payload = json.dumps(fixtures, sort_keys=True).replace("</", "<\\/")
    template = TEMPLATE.read_text()
    if template.count(PLACEHOLDER) != 1:
        raise BuildError(f"template must contain {PLACEHOLDER} exactly once")
    html = template.replace(PLACEHOLDER, payload)
    INDEX.parent.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(html)
    return html


def main(argv: list[str]) -> int:
    what = argv[1] if len(argv) > 1 else "all"
    if what not in {"fixtures", "space", "all"}:
        print(__doc__)
        return 2
    if what in {"fixtures", "all"}:
        build_fixtures()
        print(f"wrote {FIXTURES.relative_to(ROOT)}")
    if what in {"space", "all"}:
        render_space()
        print(f"wrote {INDEX.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
