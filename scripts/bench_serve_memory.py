"""Measure the memory one request adds to ``nova serve`` when a run holds a large file.

For each route, file size and repeat this starts the app of ``--tree`` in a fresh
process on a loopback port, sends the same request about a small run (so that imports
and caches are not counted), resets the process's peak, moves the run with the large
file into place, sends one request and reads the peak resident memory (``VmHWM``).
Reported is that peak less the resident memory just before the request.

    python scripts/bench_serve_memory.py --tree . --label after --out after

``--tree`` is a checkout or an unpacked archive: the same script, interpreter and
dependencies then measure an older version. ``--before`` puts an earlier result beside
this one in the table:

    python scripts/bench_serve_memory.py --tree ../old --label before --out before
    python scripts/bench_serve_memory.py --tree . --label after --out after --before before.json

It writes ``<out>.json`` and ``<out>.md`` after every case, so a stopped run keeps what
it measured. The app is built as for a shared server, where the read limits are on by
default; ``--local`` builds it as for a server only this machine reaches, where they
are off. An answer that refuses the file is recorded as ``refused``, never as served.

Needs Linux (``/proc``), and room for the unbounded cases: a parsed file takes many
times its size, so run the 200 MB cases on a machine with at least 16 GB, not on a
laptop. Runs, keys and the server's home are temporary and removed at the end. MB is
1,000,000 bytes. A result is one machine's measurement, not a guarantee.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import http.client
import json
import os
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MB = 1_000_000
SMALL, LARGE = "run-small", "run-large"
#: A run small enough that its request adds nothing worth counting.
SMALL_BYTES = 2_000
_TOKEN = "bench-token-0123456789abcdef"
_START_SECONDS = 180
_REQUEST_SECONDS = 1800
#: An answer up to this size is read as JSON to tell a refusal from a result.
_READ_ANSWER_BYTES = MB

_SERVER = """
import socket, sys, uvicorn
from pathlib import Path
from novafabric.serve.app import create_app
root = Path(sys.argv[1])
app = create_app(token=sys.argv[3], capsule_dir=root / "runs", db_path=root / "r.db",
                 static_dir=None, loopback_bind=sys.argv[4] == "local")
held = socket.socket(fileno=int(sys.argv[2]))
uvicorn.Server(uvicorn.Config(app, log_level="warning")).run(sockets=[held])
"""

_WHERE = """
import json, novafabric
from importlib.metadata import version
print(json.dumps({"file": novafabric.__file__, "fastapi": version("fastapi"),
                  "uvicorn": version("uvicorn")}))
"""

# The capsule is sealed by the measured tree itself, with a key made for this run.
_SEAL = """
import datetime, json, sys, yaml
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from novafabric.capture.finalize import evidence_digests
from novafabric.trust.novaseal import KeyConfig, NovaSeal
cap, work = Path(sys.argv[1]), Path(sys.argv[2])
work.mkdir(parents=True, exist_ok=True)
manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
manifest["evidence_digests"] = evidence_digests(cap)
(cap / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
key = ec.generate_private_key(ec.SECP256R1())
name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "serve-memory-bench")])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=2)).sign(key, hashes.SHA256()))
pem = serialization.Encoding.PEM
(work / "k").write_bytes(key.private_bytes(
    pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
(work / "c").write_bytes(cert.public_bytes(pem))
# Not a "with": NovaSeal of an older tree may not be one. The process ends here anyway.
bundle = NovaSeal(config=KeyConfig(profile="local", key_path=str(work / "k"),
                                   cert_path=str(work / "c")),
                  tsa_url="", db_path=str(work / "merkle.db")).seal(manifest)
(cap / ".seal").mkdir()
(cap / ".seal" / "manifest.dsse").write_bytes(bundle.dsse_envelope)
(cap / ".seal" / "manifest.dsse.tsr").write_bytes(bundle.tsr)
(cap / ".seal" / "log-entry.json").write_text(json.dumps(bundle.log_entry), encoding="utf-8")
"""


# ---- the large files, each written a record at a time -----------------------------------


def _calls(run: str) -> Iterator[bytes]:
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    n = 0
    while True:
        n += 1
        yield json.dumps({
            "span_id": f"{n:016x}",
            "gen_ai.operation.name": "chat",
            "gen_ai.request.model": "gpt-4o-mini",
            "gen_ai.usage.input_tokens": 100 + n % 900,
            "gen_ai.usage.output_tokens": 50 + n % 400,
            "started_at": now,
            "status": "success",
        }).encode() + b"\n"


def _edges(run: str) -> Iterator[bytes]:
    n = 0
    while True:
        n += 1
        yield json.dumps({
            "source_run_id": run, "target_run_id": f"child-{n:012d}",
            "parent_run_id": run, "edge_type": "spawned",
        }).encode() + b"\n"


def _text(run: str) -> Iterator[bytes]:
    while True:  # text that does not compress away
        yield base64.b64encode(os.urandom(48)) + b"\n"


def _write_lines(path: Path, size: int, lines: Iterator[bytes]) -> int:
    """Whole lines up to at least *size* bytes; the bytes written."""
    done = 0
    with path.open("wb") as out:
        while done < size:
            done += out.write(next(lines))
    return done


def _write_proof(path: Path, size: int) -> int:
    """A redaction proof of many small findings, at least *size* bytes."""
    done = n = 0
    with path.open("wb") as out:
        done += out.write(
            b'{"proof_id": "bench", "chain_hash": "bench", "scanner": {"name": "bench"}, '
            b'"findings": ['
        )
        while done < size:
            finding = {
                "rule_id": "generic-api-key", "severity": "high",
                "target_ref": f"model-calls.jsonl:{n}", "redaction_strategy": "mask",
            }
            done += out.write((b", " if n else b"") + json.dumps(finding).encode())
            n += 1
        counts = {"total": n, "by_severity": {"high": n}}
        done += out.write(b'], "findings_count": ' + json.dumps(counts).encode() + b"}\n")
    return done


def _lines(name: str, make: Callable[[str], Iterator[bytes]]) -> Callable[[Path, int], int]:
    return lambda cap, size: _write_lines(cap / name, size, make(cap.name))


@dataclass(frozen=True)
class Case:
    """One route, with the kind of file that grows its answer."""

    method: str
    path: str  # {run} is the run's directory name
    fill: Callable[[Path, int], int]
    body: dict[str, Any] | None = None
    sealed: bool = False
    #: Sizes measured besides those asked for, in bytes.
    also: tuple[int, ...] = ()


CASES: dict[str, Case] = {
    "redaction-proof": Case(
        "GET", "/api/runs/{run}/redaction-proof",
        lambda cap, size: _write_proof(cap / "redaction-proof.json", size),
    ),
    "scan-secrets": Case(
        "GET", "/api/runs/{run}/scan-secrets",
        lambda cap, size: _write_proof(cap / "redaction-proof.json", size),
    ),
    "cost-report": Case(
        "GET", "/api/cost/report?run_id={run}", _lines("model-calls.jsonl", _calls)
    ),
    "outputs-text": Case(
        "GET", "/api/runs/{run}/file/outputs/large.txt", _lines("outputs/large.txt", _text)
    ),
    # Parsed into records, which take more memory than the same bytes of text.
    "outputs-jsonl": Case(
        "GET", "/api/runs/{run}/file/outputs/large.jsonl", _lines("outputs/large.jsonl", _calls)
    ),
    "verify": Case(
        "POST", "/api/runs/{run}/verify", _lines("outputs/large.txt", _text), sealed=True
    ),
    # The bundle holds the run's outputs. The server writes it to its temporary home.
    "evidence-export": Case(
        "POST", "/api/evidence/{run}", _lines("outputs/large.txt", _text),
        body={"confirmed": True},
    ),
    # 7.5 MB is just within the 8,000,000 bytes of edges a shared server answers with.
    "run-lineage": Case(
        "GET", "/api/runs/{run}/run-lineage", _lines("lineage.jsonl", _edges),
        also=(7_500_000,),
    ),
}


def write_capsule(cap: Path, case: Case, size: int) -> int:
    """A run directory *cap* whose large file is at least *size* bytes; its real size."""
    for name in ("inputs", "outputs"):
        (cap / name).mkdir(parents=True)
    (cap / "capsule.yaml").write_text(
        f"run_id: {cap.name}\nstatus: success\nexit_code: 0\n", encoding="utf-8"
    )
    for name in ("env.lock", "trace.jsonl", "model-calls.jsonl", "tool-calls.jsonl",
                 "assets.jsonl"):
        (cap / name).touch()  # what every capsule holds
    _write_proof(cap / "redaction-proof.json", 0)
    return case.fill(cap, size)


# ---- one server, one request ------------------------------------------------------------


def child_env(tree: Path, home: Path) -> dict[str, str]:
    """The environment of the measured process: *tree*'s code and a temporary home."""
    dropped = ("NOVA_", "NOVAFABRIC_", "XDG_", "PYTHON")
    env = {k: v for k, v in os.environ.items() if not k.startswith(dropped)}
    env |= {f"XDG_{name}_HOME": str(home / name.lower()) for name in ("DATA", "CONFIG", "STATE")}
    return env | {
        "HOME": str(home),
        "NOVAFABRIC_HOME": str(home / "nova"),
        "PYTHONPATH": str(tree / "src"),
    }


def describe_tree(tree: Path, env: dict[str, str]) -> dict[str, Any]:
    """What is measured. Refuses a run that would import another copy of the package."""
    asked = subprocess.run(
        [sys.executable, "-c", _WHERE], env=env, capture_output=True, text=True, check=False
    )
    if asked.returncode:
        raise RuntimeError(f"novafabric cannot be imported from {tree}: {asked.stderr[-500:]}")
    found: dict[str, Any] = json.loads(asked.stdout)
    if not Path(found.pop("file")).resolve().is_relative_to((tree / "src").resolve()):
        raise RuntimeError(f"python imports another novafabric than the one in {tree}/src")
    git = subprocess.run(
        ["git", "-C", str(tree), "describe", "--always", "--dirty", "--tags"],
        capture_output=True, text=True, check=False,
    )
    # An unpacked archive inside another checkout would be described as that checkout.
    is_checkout = (tree / ".git").exists() and git.returncode == 0
    # The tree's own: novafabric.__version__ is that of the installed package.
    try:
        project = tomllib.loads((tree / "pyproject.toml").read_text(encoding="utf-8"))
        version = project["project"].get("version")
    except (OSError, ValueError, KeyError):
        version = None
    return {**found, "version": version, "revision": git.stdout.strip() if is_checkout else None}


def _status_bytes(pid: int, field: str) -> int:
    for line in Path(f"/proc/{pid}/status").read_text(encoding="ascii").splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1]) * 1024
    raise RuntimeError(f"no {field} in /proc/{pid}/status")


def _wait_until_up(server: subprocess.Popen[bytes], port: int) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"the server exited with {server.returncode} at its start")
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("the server did not start")


def _request(port: int, case: Case, run: str) -> tuple[int, int, Any]:
    """Status, answer size, and the answer as JSON when it is small."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=_REQUEST_SECONDS)
    try:
        headers = {"Authorization": f"Bearer {_TOKEN}"}
        sent = None
        if case.body is not None:
            sent, headers["Content-Type"] = json.dumps(case.body), "application/json"
        conn.request(case.method, case.path.format(run=run), body=sent, headers=headers)
        answer = conn.getresponse()
        kept, size = b"", 0
        while piece := answer.read(1 << 20):
            size += len(piece)
            if size <= _READ_ANSWER_BYTES:
                kept += piece
        body = None
        if size <= _READ_ANSWER_BYTES:
            try:
                body = json.loads(kept)
            except ValueError:
                body = None
        return answer.status, size, body
    finally:
        conn.close()


def outcome(name: str, status: int, body: Any) -> str:
    """``served``, ``truncated``, ``refused`` or ``failed``: what the answer says."""
    if status == 413:
        return "refused"
    if status != 200:
        return "failed"
    if name == "cost-report" and isinstance(body, dict) and body.get("totals") is None:
        return "refused"  # said in a 200: no total is computed
    if name == "verify" and not (isinstance(body, dict) and body.get("valid") is True):
        return "failed"  # not the check of a sound capsule that was meant to be measured
    return "served"


def measure_once(
    name: str, tree: Path, large: Path, small: Path, work: Path, *, local: bool
) -> dict[str, Any]:
    """The memory one request about *large* adds to a fresh server. *large* is put back."""
    case = CASES[name]
    runs = work / "runs"
    runs.mkdir(parents=True)
    shutil.copytree(small, runs / SMALL)
    with (work / "server.log").open("wb") as log, socket.socket() as held:
        # The server gets the bound socket itself. With a port number only, another program
        # could take the port first and answer in its place.
        held.bind(("127.0.0.1", 0))
        port = int(held.getsockname()[1])
        server = subprocess.Popen(
            [sys.executable, "-c", _SERVER, str(work), str(held.fileno()), _TOKEN,
             "local" if local else "shared"],
            env=child_env(tree, work / "home"), cwd=work, stdout=log, stderr=log,
            pass_fds=(held.fileno(),),
        )
        held.close()
        try:
            _wait_until_up(server, port)
            status, _, body = _request(port, case, SMALL)
            if outcome(name, status, body) != "served":
                said = (work / "server.log").read_text(errors="replace")[-300:]
                raise RuntimeError(f"the request about a small run answered {status}: {said}")
            time.sleep(1.0)
            large.rename(runs / LARGE)
            try:
                # 5 resets the peak to what is resident now (proc_pid_clear_refs(5)).
                Path(f"/proc/{server.pid}/clear_refs").write_text("5", encoding="ascii")
                before = _status_bytes(server.pid, "VmRSS")
                started = time.monotonic()
                status, size, body = _request(port, case, LARGE)
                seconds = time.monotonic() - started
                peak = _status_bytes(server.pid, "VmHWM")
            finally:
                (runs / LARGE).rename(large)
        finally:
            server.terminate()
            try:
                server.wait(30)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
    said = outcome(name, status, body)
    if said == "served" and name.startswith("outputs-") and size < large_size(large):
        said = "truncated"
    return {
        "outcome": said, "status": status, "answer_bytes": size,
        "seconds": round(seconds, 2),
        "rss_before_mb": round(before / MB, 1), "peak_mb": round(peak / MB, 1),
        "added_mb": round(max(0, peak - before) / MB, 1),
    }


def large_size(cap: Path) -> int:
    return max(p.stat().st_size for p in cap.rglob("*") if p.is_file())


def run_case(
    name: str, size: int, repeats: int, tree: Path, work: Path, *, local: bool
) -> dict[str, Any]:
    """All repeats of one route and size. A failure is a row, not the end of the run."""
    row: dict[str, Any] = {"route": name, "asked_bytes": size, "repeats": []}
    case = CASES[name]
    try:
        small, large = work / SMALL, work / LARGE
        write_capsule(small, case, SMALL_BYTES)
        row["file_bytes"] = write_capsule(large, case, size)
        if case.sealed:
            for cap in (small, large):
                subprocess.run(
                    [sys.executable, "-c", _SEAL, str(cap), str(work / f"key-{cap.name}")],
                    env=child_env(tree, work / "home"), check=True, capture_output=True,
                )
        for n in range(repeats):
            row["repeats"].append(
                measure_once(name, tree, large, small, work / f"srv-{n}", local=local)
            )
    except subprocess.CalledProcessError as exc:
        row["error"] = f"the capsule was not sealed: {exc.stderr.decode(errors='replace')[-300:]}"
    except (OSError, RuntimeError, http.client.HTTPException) as exc:
        row["error"] = f"{type(exc).__name__}: {exc}"
    return row


# ---- the result -------------------------------------------------------------------------


def _cell(row: dict[str, Any] | None) -> tuple[str, str]:
    if row is None:
        return "not measured", ""
    repeats = row["repeats"]
    said = "/".join(sorted({f"{r['outcome']} ({r['status']})" for r in repeats}))
    if "error" in row:
        return "error", said or "see the JSON file"
    added = [r["added_mb"] for r in repeats]
    return f"{statistics.median(added):g} ({min(added):g} to {max(added):g})", said


def table(result: dict[str, Any], before: dict[str, Any] | None = None) -> str:
    """The rows as markdown, beside those of *before* when it is given."""
    columns = [r for r in (before, result) if r is not None]
    head = ["Route", "File (MB)"]
    for one in columns:
        head += [f"{one['label']}: added peak, MB", f"{one['label']}: answer"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for row in result["rows"]:
        cells = [row["route"], f"{row['asked_bytes'] / MB:g}"]
        for one in columns:
            key = (row["route"], row["asked_bytes"])
            match = next((r for r in one["rows"] if (r["route"], r["asked_bytes"]) == key), None)
            cells += _cell(match)
        lines.append("| " + " | ".join(cells) + " |")
    notes = [
        f"{one['label']}: novafabric {one['tree']['version'] or 'of an unknown version'}"
        f" ({one['tree']['revision'] or 'no git revision'}), {one['mode']} server,"
        f" {one['repeats']} fresh process(es) a case, Python {one['machine']['python']},"
        f" {one['machine']['memory_mb']:,} MB of memory."
        for one in columns
    ]
    return "\n".join([
        *lines, "",
        "Added peak: median (lowest to highest) of the peak resident memory during one "
        "request, less the resident memory just before it.", "", *notes, "",
    ])


def _machine() -> dict[str, Any]:
    pages = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return {
        "python": platform.python_version(), "kernel": platform.release(),
        "cpus": os.cpu_count(), "memory_mb": pages // MB,
    }


def _size(text: str) -> int:
    try:
        size = round(float(text) * MB)
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError(f"not a size in MB: {text!r}") from None
    if size < 10_000:
        raise argparse.ArgumentTypeError("a size is at least 0.01 MB")
    return size


def _tree(text: str) -> Path:
    tree = Path(text).resolve()
    if not (tree / "src" / "novafabric" / "serve" / "app.py").is_file():
        raise argparse.ArgumentTypeError(f"no src/novafabric/serve/app.py in {text}")
    return tree


def _earlier(text: str) -> dict[str, Any]:
    try:
        found = json.loads(Path(text).read_text(encoding="utf-8"))
        table(found)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise argparse.ArgumentTypeError(f"not a result of this script: {text}: {exc}") from None
    return dict(found)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Measure the memory a request adds to nova serve.")
    parser.add_argument("--tree", type=_tree, required=True, help="the source tree to measure")
    parser.add_argument("--label", default="measured", help="its name in the table")
    parser.add_argument("--out", type=Path, required=True, help="writes OUT.json and OUT.md")
    parser.add_argument("--before", type=_earlier, help="an earlier OUT.json, for the table")
    parser.add_argument("--size-mb", type=_size, nargs="+", default=[12 * MB, 200 * MB])
    parser.add_argument("--repeats", type=int, default=3, help="fresh processes a case")
    parser.add_argument("--route", choices=sorted(CASES), nargs="+", default=list(CASES))
    parser.add_argument("--local", action="store_true", help="a server with no default limits")
    parser.add_argument("--work-dir", type=Path, help="where the temporary files go")
    args = parser.parse_args(argv)
    if args.repeats < 1:
        parser.error("--repeats must be at least 1")
    if not Path("/proc/self/clear_refs").exists():
        parser.error("this needs Linux: /proc/<pid>/clear_refs is missing")

    with tempfile.TemporaryDirectory(prefix="nova-memory-bench-", dir=args.work_dir) as tmp:
        work = Path(tmp)
        result: dict[str, Any] = {
            "label": args.label, "mode": "local" if args.local else "shared",
            "repeats": args.repeats, "machine": _machine(),
            "tree": describe_tree(args.tree, child_env(args.tree, work / "home")),
            "started_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
            "rows": [],
        }
        args.out.parent.mkdir(parents=True, exist_ok=True)
        for name in args.route:
            for size in sorted({*args.size_mb, *CASES[name].also}):
                folder = work / "case"
                row = run_case(name, size, args.repeats, args.tree, folder, local=args.local)
                shutil.rmtree(folder, ignore_errors=True)
                result["rows"].append(row)
                # Not with_suffix: "v0.122.0" is a whole name.
                Path(f"{args.out}.json").write_text(json.dumps(result, indent=2) + "\n")
                Path(f"{args.out}.md").write_text(table(result, args.before))
                print(name, f"{size / MB:g} MB", *_cell(row), row.get("error", ""), flush=True)
    bad = [
        row for row in result["rows"]
        if "error" in row or any(r["outcome"] == "failed" for r in row["repeats"])
    ]
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
