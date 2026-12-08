#!/usr/bin/env python3
"""Build an offline advisory snapshot for a pinned closure (ADR-0249 D4).

Run on a connected machine. For each exact pin in a hashed requirements file
(the ``requirements.txt`` an air-gap bundle carries, or ``uv export
--no-emit-project``), it
asks OSV.dev which advisories affect that version, fetches each advisory
record once, and writes a snapshot that ``nova doctor --check-cves
--advisory-snapshot FILE`` reads offline.

It fails closed: if any query or record fetch fails, it writes nothing. A
partial snapshot would report a package as clean when it was never checked.

Severity comes from the record as the pip-audit gate reads it
(``database_specific.severity``, else the CVSS v3 base score), or ``UNKNOWN``.

Usage:
    uv run python scripts/build_advisory_snapshot.py \\
        --requirements requirements.txt --out osv-snapshot.json
"""

from __future__ import annotations

import argparse
import datetime as dt
import http.client
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from novafabric.export_blob.advisory_snapshot import SCHEMA, AdvisorySnapshot, normalize_name

#: Override with --osv-url (a mirror, or a test server).
DEFAULT_OSV_URL = "https://api.osv.dev"
#: OSV accepts at most 1000 queries per querybatch request.
BATCH_SIZE = 1000
#: Pages followed for one package before giving up (OSV pages ~1000 ids each).
MAX_PAGES = 100
MAX_RESPONSE_BYTES = 32 * 1024 * 1024
MAX_SUMMARY = 300
TIMEOUT = 30.0
ATTEMPTS = 3
#: Longest wait before a retry, whatever Retry-After asks for.
MAX_BACKOFF = 30.0

# PEP 440 characters only: a wildcard (``1.0.*``) or a second clause (``1.0,<2``) is
# not an exact pin.
_PIN = re.compile(r"([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(\[[^\]]*\])?==([A-Za-z0-9.+!_-]+)")
# A comment starts a line or follows whitespace, as pip reads it.
_COMMENT = re.compile(r"(^|\s+)#.*$")

PostJson = Callable[[str, dict[str, Any]], Any]
GetJson = Callable[[str], Any]


class SnapshotError(Exception):
    """The snapshot cannot be built; nothing is written."""


def _severity_from_record() -> Callable[[dict[str, object]], str | None]:
    """The pip-audit gate's reader, loaded by path so ``python -I`` still finds it."""
    name = "_nova_pip_audit_gate"
    module = sys.modules.get(name)
    if module is None:
        path = Path(__file__).resolve().with_name("pip_audit_gate.py")
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise SnapshotError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module  # its dataclasses look their module up here
        spec.loader.exec_module(module)
    reader: Callable[[dict[str, object]], str | None] = module.severity_from_record
    return reader


def parse_pins(text: str) -> list[tuple[str, str]]:
    """Exact ``name==version`` pins from a requirements file, sorted and unique.

    Backslash continuations are joined; ``--hash`` options, environment markers
    and comments are ignored. Any other line (a range, an unpinned name, a URL,
    an editable, an option) is refused: the snapshot must name exact versions.
    """
    pins: set[tuple[str, str]] = set()
    for logical in _logical_lines(text):
        line = logical.strip()
        if not line:
            continue
        requirement = " ".join(t for t in line.split() if not t.startswith("--hash="))
        requirement = requirement.split(";", 1)[0].strip()
        match = _PIN.fullmatch(requirement)
        if match is None:
            raise SnapshotError(f"not an exact name==version pin: {logical.strip()!r}")
        pins.add((normalize_name(match.group(1)), match.group(3)))
    if not pins:
        raise SnapshotError("no pinned requirements found")
    return sorted(pins)


def _logical_lines(text: str) -> list[str]:
    """Lines as pip reads them: comments stripped first, then continuations joined.

    A comment ends its line, so a backslash after one does not continue it and
    cannot swallow the next requirement.
    """
    lines: list[str] = []
    pending = ""
    for physical in text.splitlines():
        line = _COMMENT.sub("", physical)
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        lines.append(pending + line)
        pending = ""
    if pending:
        lines.append(pending)
    return lines


def _read_json(response: Any) -> Any:
    data = response.read(MAX_RESPONSE_BYTES + 1)
    if len(data) > MAX_RESPONSE_BYTES:
        raise SnapshotError(f"OSV answer larger than {MAX_RESPONSE_BYTES} bytes")
    return json.loads(data)


def _retry_after(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Seconds to wait: the server's Retry-After when it gives seconds, else 1, 2, 4…"""
    header = exc.headers.get("Retry-After") if exc.headers is not None else None
    try:
        wait = float(header) if header is not None else 2.0**attempt
    except ValueError:
        wait = 2.0**attempt
    return min(max(wait, 0.0), MAX_BACKOFF)


def _request(
    request: urllib.request.Request,
    *,
    urlopen: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    last = "no attempt made"
    for attempt in range(ATTEMPTS):
        wait = 2.0**attempt
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                return _read_json(response)
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code} from {request.full_url}"
            if exc.code < 500 and exc.code != 429:
                break  # a client error will not change on retry
            wait = _retry_after(exc, attempt)
        except (
            urllib.error.URLError,
            http.client.HTTPException,
            OSError,
            ValueError,  # JSONDecodeError and UnicodeDecodeError are both ValueErrors
        ) as exc:
            last = f"{request.full_url}: {exc}"
        if attempt + 1 < ATTEMPTS:
            sleep(wait)
    raise SnapshotError(last)


def http_post_json(url: str, payload: dict[str, Any]) -> Any:
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    return _request(urllib.request.Request(url, data=body, headers=headers, method="POST"))


def http_get_json(url: str) -> Any:
    return _request(urllib.request.Request(url, method="GET"))


def _ids(result: Any, where: str) -> list[str]:
    if not isinstance(result, dict):
        raise SnapshotError(f"OSV answered {where} with a non-object")
    vulns = result.get("vulns", [])
    if not isinstance(vulns, list):
        raise SnapshotError(f"OSV answered {where} without a vulns list")
    ids = []
    for vuln in vulns:
        if not isinstance(vuln, dict) or not isinstance(vuln.get("id"), str) or not vuln["id"]:
            raise SnapshotError(f"OSV answered {where} with a vuln that has no id")
        ids.append(vuln["id"])
    return ids


def _batch(post: PostJson, url: str, queries: list[dict[str, Any]]) -> list[Any]:
    answer = post(url, {"queries": queries})
    results = answer.get("results") if isinstance(answer, dict) else None
    if not isinstance(results, list) or len(results) != len(queries):
        raise SnapshotError("OSV querybatch returned a different number of results than queries")
    return results


def query_ids(
    pins: list[tuple[str, str]], *, post: PostJson, osv_url: str
) -> dict[tuple[str, str], list[str]]:
    """Advisory ids per pin, from OSV querybatch, following every page."""
    url = f"{osv_url.rstrip('/')}/v1/querybatch"
    found: dict[tuple[str, str], list[str]] = {}
    for start in range(0, len(pins), BATCH_SIZE):
        chunk = pins[start : start + BATCH_SIZE]
        queries = [{"package": {"name": n, "ecosystem": "PyPI"}, "version": v} for n, v in chunk]
        for (name, version), query, result in zip(
            chunk, queries, _batch(post, url, queries), strict=True
        ):
            where = f"{name}=={version}"
            ids = _ids(result, where)
            token = result.get("next_page_token")
            pages = 1
            while token:
                if pages >= MAX_PAGES:
                    raise SnapshotError(f"{where}: more than {MAX_PAGES} pages of advisories")
                (page,) = _batch(post, url, [{**query, "page_token": token}])
                ids += _ids(page, where)
                token = page.get("next_page_token")
                pages += 1
            found[(name, version)] = list(dict.fromkeys(ids))
    return found


def _summary(record: dict[str, Any]) -> str:
    text = record.get("summary")
    if not isinstance(text, str) or not text.strip():
        details = record.get("details")
        lines = details.strip().splitlines() if isinstance(details, str) else []
        text = lines[0] if lines else ""
    text = " ".join(text.split())
    return text if len(text) <= MAX_SUMMARY else text[: MAX_SUMMARY - 1] + "…"


def _fixed_in(record: dict[str, Any], package: str) -> list[str]:
    fixed: set[str] = set()
    for affected in record.get("affected") or []:
        pkg = affected.get("package") if isinstance(affected, dict) else None
        if not isinstance(pkg, dict) or pkg.get("ecosystem") != "PyPI":
            continue
        if normalize_name(str(pkg.get("name", ""))) != package:
            continue
        for rng in affected.get("ranges") or []:
            # ECOSYSTEM ranges hold package versions; a GIT range's "fixed" is a commit.
            if not isinstance(rng, dict) or rng.get("type") != "ECOSYSTEM":
                continue
            for event in rng.get("events") or []:
                if isinstance(event, dict) and isinstance(event.get("fixed"), str):
                    fixed.add(event["fixed"])
    return sorted(fixed)


def build_snapshot(
    pins: list[tuple[str, str]],
    *,
    post: PostJson,
    get: GetJson,
    now: dt.datetime,
    osv_url: str,
) -> dict[str, Any]:
    """The snapshot document for *pins*, validated against the reader's model."""
    severity_of = _severity_from_record()
    ids_by_pin = query_ids(pins, post=post, osv_url=osv_url)
    records: dict[str, dict[str, Any]] = {}
    for vuln_id in sorted({i for ids in ids_by_pin.values() for i in ids}):
        record = get(f"{osv_url.rstrip('/')}/v1/vulns/{urllib.parse.quote(vuln_id, safe='')}")
        if not isinstance(record, dict) or record.get("id") != vuln_id:
            got = record.get("id") if isinstance(record, dict) else type(record).__name__
            raise SnapshotError(f"OSV returned {got!r} when asked for {vuln_id}")
        records[vuln_id] = record

    packages = []
    for name, version in pins:
        advisories = []
        for vuln_id in ids_by_pin.get((name, version), []):
            record = records[vuln_id]
            aliases = record.get("aliases")
            aliases = aliases if isinstance(aliases, list) else []
            advisories.append(
                {
                    "id": vuln_id,
                    "aliases": sorted(str(a) for a in aliases if isinstance(a, str)),
                    "summary": _summary(record),
                    "severity": severity_of(record) or "UNKNOWN",
                    "fixed_in": _fixed_in(record, name),
                }
            )
        packages.append({"name": name, "version": version, "advisories": advisories})
    doc = {
        "schema": SCHEMA,
        "source": osv_url.rstrip("/"),
        "ecosystem": "PyPI",
        "snapshot_at": now.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "packages": packages,
    }
    AdvisorySnapshot.model_validate(doc)  # what the reader will accept, checked before writing
    return doc


def _write_atomically(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        umask = os.umask(0)
        os.umask(umask)
        os.fchmod(fd, 0o666 & ~umask)  # as an ordinary write would, not mkstemp's 0600
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--requirements", required=True, type=Path, help="hashed exact pins")
    parser.add_argument("--out", required=True, type=Path, help="snapshot file to write")
    parser.add_argument(
        "--osv-url", default=None, help=f"OSV API base URL (default: {DEFAULT_OSV_URL})"
    )
    args = parser.parse_args(argv)
    osv_url = args.osv_url or DEFAULT_OSV_URL
    try:
        pins = parse_pins(args.requirements.read_text(encoding="utf-8"))
        doc = build_snapshot(
            pins,
            post=http_post_json,
            get=http_get_json,
            now=dt.datetime.now(dt.UTC),
            osv_url=osv_url,
        )
        _write_atomically(args.out, json.dumps(doc, indent=2, sort_keys=True) + "\n")
    except (SnapshotError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    affected = sum(1 for p in doc["packages"] if p["advisories"])
    print(
        f"wrote {args.out}: {len(pins)} pins, {affected} with advisories, "
        f"as of {doc['snapshot_at']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
