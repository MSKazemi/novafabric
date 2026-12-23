#!/usr/bin/env python3
"""The dashboard API contract version must move with the dashboard API (issue #263).

``API_CONTRACT_VERSION`` (``src/novafabric/serve/routers/version_contract.py``) is a
``MAJOR.MINOR`` string that ``GET /api/version`` reports and that the generator writes into
``api/openapi-dashboard.yaml`` as ``info.x-nova-api-contract``. The policy:

* **MINOR** grows when operations, response fields or capabilities are **added**;
* **MAJOR** grows when anything the dashboard reads is **removed** or changes meaning.

This guard compares the generated ``api/openapi-dashboard.yaml`` in the working tree with
the copy at the previous release tag and fails when the contract changed without the bump the
policy asks for:

* an operation (``METHOD /path``), a response field or a capability that is **removed** --
  or a capability whose route **changed** -- needs a MAJOR greater than the tag's;
* anything **added** needs a version greater than the tag's (a MINOR or MAJOR bump);
* the version may never go below the tag's.

The baseline is ``git describe --tags --abbrev=0 --match 'v[0-9]*' --exclude '*-*'`` with
every tag on HEAD excluded too: on a release tag's own CI run the release is compared with
the release before it, not with itself. Pre-release tags (``v2.0.0-rc1``) are never a
baseline.

A response field is a property path inside an operation's declared **2xx** response schema,
with ``$ref`` resolved, for example ``GET /api/runs/{run_id}/replayability 200:
recorded_replays``. Error responses (FastAPI's 422 ``HTTPValidationError`` among them) are
not compared: their fields come and go with request parameters. A field that moves between
schemas but keeps its path is not a change; a renamed schema component is not one either.

Coverage is only as wide as the generated document. Field checks apply only to operations
that declare a success-response schema: 18 of the 212 operations (2026-12-03); 192 are still
``x-nova-contract: pending`` (no declared response schema) and 2 declare a file download
without fields. For those, only the operation's presence is checked. WebSocket routes are
compared only as far as the generator lists them under ``x-nova-websockets``; today that
is the catch-all ``/{ws_path:path}`` alone, not the flag-dependent ``/api/tv5/ws`` or
``/topology/stream``.

When the tag has no ``api/openapi-dashboard.yaml`` or no ``info.x-nova-api-contract`` (the
mechanism is newer than the last release), there is nothing to compare: the guard passes
with a notice and the first release that carries the file sets the baseline. A repository
with no earlier release tag passes the same way. A **shallow** clone fails, because ``git describe``
cannot see a tag there and passing would hide that.

Not checked: request bodies and parameters, and changes of a field's type or meaning that
keep its path. Those still follow the policy; they are the reviewer's to catch.

Usage:
    uv run python scripts/check_api_contract.py                  # baseline = previous release tag
    uv run python scripts/check_api_contract.py --baseline v0.110.0

Exit codes: 0 = consistent (or nothing to compare), 1 = the contract version must be bumped,
2 = the check could not run (no HEAD contract version, shallow clone, unreadable file).
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from novafabric import _bounded_yaml

SPEC_PATH = "api/openapi-dashboard.yaml"
VERSION_SOURCE = "src/novafabric/serve/routers/version_contract.py"
DASHBOARD_SOURCE = "ui/dashboard/src/lib/versionContract.ts"

_HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
_VERSION = re.compile(r"^(\d+)\.(\d+)$")
_REF_PREFIX = "#/components/schemas/"
#: Deeper schemas than this are not walked (a guard against pathological nesting; the
#: deepest dashboard response today is far shallower).
_MAX_DEPTH = 32
#: Tags that may serve as a baseline: releases, not pre-releases (``v2.0.0-rc1``).
_RELEASE_TAG_MATCH = "v[0-9]*"
_PRERELEASE_EXCLUDE = "*-*"
#: Lines listed per category before the rest are summarised as "... and N more".
_MAX_LISTED = 25
#: ``--help`` text. Not taken from ``__doc__``, which is ``None`` under ``python -OO``.
_DESCRIPTION = "The dashboard API contract version must move with the dashboard API."


class ContractCheckError(Exception):
    """The check cannot run (exit code 2)."""


@dataclass(frozen=True, order=True)
class ContractVersion:
    """A ``MAJOR.MINOR`` dashboard API contract version."""

    major: int
    minor: int

    @classmethod
    def parse(cls, raw: object, *, where: str) -> ContractVersion:
        text = str(raw).strip() if raw is not None else ""
        match = _VERSION.match(text)
        if match is None:
            raise ContractCheckError(
                f"{where}: info.x-nova-api-contract is {raw!r}, expected MAJOR.MINOR such as 1.0"
            )
        return cls(int(match.group(1)), int(match.group(2)))

    def __str__(self) -> str:
        return f"{self.major}.{self.minor}"


@dataclass(frozen=True)
class Surface:
    """What the dashboard can read, as sets of comparable names."""

    operations: frozenset[str]
    fields: frozenset[str]
    capabilities: Mapping[str, str]


@dataclass(frozen=True)
class Diff:
    """Changes from the baseline to HEAD, split by the bump each one needs."""

    removed: tuple[str, ...]
    changed: tuple[str, ...]
    added: tuple[str, ...]

    @property
    def breaking(self) -> tuple[str, ...]:
        return self.removed + self.changed


# ── reading the generated document ────────────────────────────────────────────────


def _resolve(spec: Mapping[str, Any], ref: str) -> Mapping[str, Any] | None:
    if not ref.startswith(_REF_PREFIX):
        return None
    schemas = spec.get("components", {}).get("schemas", {})
    target = schemas.get(ref[len(_REF_PREFIX) :])
    return target if isinstance(target, Mapping) else None


def _field_paths(
    spec: Mapping[str, Any],
    schema: Any,
    prefix: str,
    seen: frozenset[str],
    depth: int,
) -> Iterator[str]:
    """Every property path under *schema*; ``$ref`` cycles and deep nesting stop the walk."""
    if not isinstance(schema, Mapping) or depth > _MAX_DEPTH:
        return
    ref = schema.get("$ref")
    if isinstance(ref, str):
        if ref in seen:
            return
        target = _resolve(spec, ref)
        if target is not None:
            yield from _field_paths(spec, target, prefix, seen | {ref}, depth + 1)
        return
    properties = schema.get("properties")
    if isinstance(properties, Mapping):
        for name, sub in properties.items():
            path = f"{prefix}.{name}" if prefix else str(name)
            yield path
            yield from _field_paths(spec, sub, path, seen, depth + 1)
    items = schema.get("items")
    if items is not None:
        yield from _field_paths(spec, items, f"{prefix}[]", seen, depth + 1)
    extra = schema.get("additionalProperties")
    if isinstance(extra, Mapping):
        yield from _field_paths(spec, extra, f"{prefix}{{}}", seen, depth + 1)
    for key in ("allOf", "anyOf", "oneOf"):
        branches = schema.get(key)
        if isinstance(branches, list):
            for branch in branches:
                yield from _field_paths(spec, branch, prefix, seen, depth + 1)


def surface(spec: Mapping[str, Any]) -> Surface:
    """The comparable surface of one ``openapi-dashboard.yaml`` document."""
    operations: set[str] = set()
    fields: set[str] = set()
    paths = spec.get("paths", {})
    if isinstance(paths, Mapping):
        for path, item in paths.items():
            if not isinstance(item, Mapping):
                continue
            for method in _HTTP_METHODS:
                op = item.get(method)
                if not isinstance(op, Mapping):
                    continue
                name = f"{method.upper()} {path}"
                operations.add(name)
                responses = op.get("responses", {})
                if not isinstance(responses, Mapping):
                    continue
                for status, response in responses.items():
                    # Success responses only: a 422 HTTPValidationError is FastAPI's,
                    # and its fields follow the request parameters, not the contract.
                    if not str(status).startswith("2") or not isinstance(response, Mapping):
                        continue
                    content = response.get("content", {})
                    if not isinstance(content, Mapping):
                        continue
                    for media in content.values():
                        if isinstance(media, Mapping):
                            for field in _field_paths(
                                spec, media.get("schema"), "", frozenset(), 0
                            ):
                                fields.add(f"{name} {status}: {field}")
    websockets = spec.get("x-nova-websockets", [])
    if isinstance(websockets, list):
        operations.update(f"WS {ws}" for ws in websockets)
    info = spec.get("info", {})
    raw_caps = info.get("x-nova-capabilities", {}) if isinstance(info, Mapping) else {}
    capabilities = (
        {str(k): str(v) for k, v in raw_caps.items()} if isinstance(raw_caps, Mapping) else {}
    )
    return Surface(frozenset(operations), frozenset(fields), capabilities)


def contract_version(spec: Mapping[str, Any]) -> object:
    """The raw ``info.x-nova-api-contract`` value, or ``None``."""
    info = spec.get("info")
    return info.get("x-nova-api-contract") if isinstance(info, Mapping) else None


def _outermost(keys: frozenset[str]) -> list[str]:
    """*keys* without those nested under another key in *keys* (``a.b`` under ``a``)."""
    kept = []
    for key in sorted(keys):
        head, _, path = key.partition(": ")
        cuts = [i for i, ch in enumerate(path) if ch in ".[{" and i > 0]
        if not any(f"{head}: {path[:i]}" in keys for i in cuts):
            kept.append(key)
    return kept


def _operation_of(field: str) -> str:
    """``"GET /api/runs"`` from a field key ``"GET /api/runs 200: items[].run_id"``."""
    return " ".join(field.split(" ", 2)[:2])


def diff(base: Surface, head: Surface) -> Diff:
    """What HEAD removed, changed and added relative to *base*.

    A field is listed only when its operation exists on both sides (the fields of a
    removed or added operation go with it), and only when no enclosing field is listed
    too (a new object's own properties go with it).
    """
    gone_ops = base.operations - head.operations
    new_ops = head.operations - base.operations
    removed = [f"operation {op}" for op in sorted(gone_ops)]
    removed += [
        f"response field {f}"
        for f in _outermost(base.fields - head.fields)
        if _operation_of(f) not in gone_ops
    ]
    removed += [f"capability {c}" for c in sorted(set(base.capabilities) - set(head.capabilities))]
    changed = [
        f"capability {c}: {base.capabilities[c]} -> {head.capabilities[c]}"
        for c in sorted(set(base.capabilities) & set(head.capabilities))
        if base.capabilities[c] != head.capabilities[c]
    ]
    added = [f"operation {op}" for op in sorted(new_ops)]
    added += [
        f"response field {f}"
        for f in _outermost(head.fields - base.fields)
        if _operation_of(f) not in new_ops
    ]
    added += [f"capability {c}" for c in sorted(set(head.capabilities) - set(base.capabilities))]
    return Diff(tuple(removed), tuple(changed), tuple(added))


# ── the verdict ─────────────────────────────────────────────────────────────────


def _listing(lines: Sequence[str]) -> list[str]:
    shown = [f"  - {line}" for line in lines[:_MAX_LISTED]]
    if len(lines) > _MAX_LISTED:
        shown.append(f"  ... and {len(lines) - _MAX_LISTED} more")
    return shown


def _how_to_bump(target: ContractVersion) -> list[str]:
    return [
        f'To bump: set API_CONTRACT_VERSION in {VERSION_SOURCE} to "{target}",',
        f"set DASHBOARD_API_CONTRACT in {DASHBOARD_SOURCE} to '{target}',",
        "then run: uv run python scripts/gen_openapi_dashboard.py",
    ]


def verdict(
    changes: Diff, base: ContractVersion, head: ContractVersion, tag: str
) -> tuple[bool, list[str]]:
    """``(ok, message lines)`` for HEAD's version against the baseline's."""
    lines = [f"dashboard API contract: HEAD {head}, {tag} {base}"]
    if head < base:
        lines.append(
            f"FAIL: the contract version went backwards ({base} at {tag} -> {head} on HEAD)."
        )
        return False, lines

    ok = True
    if changes.breaking:
        needed = ContractVersion(base.major + 1, 0)
        if head.major > base.major:
            lines.append(f"Removed or changed since {tag} (covered by the MAJOR bump to {head}):")
            lines += _listing(changes.breaking)
        else:
            ok = False
            lines.append(
                f"FAIL: removed or changed since {tag}; this needs a MAJOR bump "
                f"({base} -> {needed}), HEAD still says {head}:"
            )
            lines += _listing(changes.breaking)
            lines += _how_to_bump(needed)
    if changes.added:
        needed = ContractVersion(base.major, base.minor + 1)
        if head > base:
            lines.append(f"Added since {tag} (covered by the bump to {head}):")
            lines += _listing(changes.added)
        else:
            ok = False
            lines.append(
                f"FAIL: added since {tag}; this needs at least a MINOR bump "
                f"({base} -> {needed}), HEAD still says {head}:"
            )
            lines += _listing(changes.added)
            if not changes.breaking:
                lines += _how_to_bump(needed)
    if not changes.breaking and not changes.added:
        lines.append(f"No operation, response field or capability changed since {tag}.")
    if ok:
        lines.append("OK: the contract version matches the change.")
    return ok, lines


# ── git ─────────────────────────────────────────────────────────────────────────


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )


def latest_release_tag(repo: Path) -> str | None:
    """The newest release tag reachable from HEAD and not on HEAD, or ``None``.

    Tags on HEAD are excluded so that a release tag's own CI run compares the release with
    the previous one; comparing it with itself would always pass. Pre-release tags
    (anything with a ``-``) are excluded too.

    Raises :class:`ContractCheckError` on a shallow clone: no tag is reachable there, and
    passing would hide a CI checkout that forgot ``fetch-depth: 0``.
    """
    shallow = _git(repo, "rev-parse", "--is-shallow-repository")
    if shallow.returncode != 0:
        raise ContractCheckError(f"{repo} is not a git work tree: {shallow.stderr.strip()}")
    if shallow.stdout.strip() == "true":
        raise ContractCheckError(
            "this is a shallow clone, so the latest release tag cannot be found; "
            "check out with full history and tags (actions/checkout fetch-depth: 0)"
        )
    on_head = _git(repo, "tag", "--points-at", "HEAD").stdout.split()
    excludes = [arg for tag in on_head for arg in ("--exclude", tag)]
    described = _git(
        repo,
        "describe",
        "--tags",
        "--abbrev=0",
        "--match",
        _RELEASE_TAG_MATCH,
        "--exclude",
        _PRERELEASE_EXCLUDE,
        *excludes,
    )
    if described.returncode != 0:
        return None
    return described.stdout.strip() or None


def newest_release_tag(repo: Path) -> str | None:
    """The highest ``vX.Y.Z`` tag that does not contain HEAD, reachable from it or not.

    A train or release branch need not contain the latest release's merge commit, and
    :func:`latest_release_tag` then names an older release. Tags that contain HEAD are left
    out: HEAD is that release or part of it.
    """
    listed = _git(
        repo, "tag", "--list", _RELEASE_TAG_MATCH, "--no-contains", "HEAD", "--sort=-v:refname"
    )
    if listed.returncode != 0:
        raise ContractCheckError(f"cannot list the release tags: {listed.stderr.strip()}")
    return next((tag for tag in listed.stdout.split() if "-" not in tag), None)


def spec_at(repo: Path, ref: str) -> Mapping[str, Any] | None:
    """``api/openapi-dashboard.yaml`` at *ref*, or ``None`` when the ref has no such file."""
    shown = _git(repo, "show", f"{ref}:{SPEC_PATH}")
    if shown.returncode != 0:
        if _git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode != 0:
            raise ContractCheckError(f"baseline {ref!r} is not a commit in {repo}")
        return None
    try:
        loaded = _bounded_yaml.safe_load(shown.stdout)
    except yaml.YAMLError as exc:
        raise ContractCheckError(f"cannot read {SPEC_PATH} at {ref}: {exc}") from exc
    return loaded if isinstance(loaded, Mapping) else None


def _load_head(path: Path) -> Mapping[str, Any]:
    try:
        loaded = _bounded_yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise ContractCheckError(f"cannot read {path}: {exc}") from exc
    if not isinstance(loaded, Mapping):
        raise ContractCheckError(f"{path} is not an OpenAPI document")
    return loaded


# ── entry point ─────────────────────────────────────────────────────────────────


def run(repo: Path, baseline: str | None) -> tuple[int, list[str]]:
    """Exit code and report lines for *repo* against *baseline*.

    With no *baseline*, HEAD must pass against both the latest reachable release tag and
    the highest release tag (they differ on a branch that lacks the latest release).
    """
    head_spec = _load_head(repo / SPEC_PATH)
    head = ContractVersion.parse(contract_version(head_spec), where=f"HEAD {SPEC_PATH}")

    if baseline is not None:
        return _compare(repo, head_spec, head, baseline)
    tags = dict.fromkeys(
        tag for tag in (latest_release_tag(repo), newest_release_tag(repo)) if tag is not None
    )
    if not tags:
        return 0, [
            f"dashboard API contract: HEAD {head}; no earlier v* release tag is reachable.",
            "Notice: nothing to compare; the first release sets the baseline.",
        ]
    results = [_compare(repo, head_spec, head, tag) for tag in tags]
    return max(code for code, _ in results), [line for _, lines in results for line in lines]


def _compare(
    repo: Path, head_spec: Mapping[str, Any], head: ContractVersion, tag: str
) -> tuple[int, list[str]]:
    base_spec = spec_at(repo, tag)
    raw_base = contract_version(base_spec) if base_spec is not None else None
    if base_spec is None or raw_base is None:
        missing = SPEC_PATH if base_spec is None else f"info.x-nova-api-contract in {SPEC_PATH}"
        return 0, [
            f"dashboard API contract: HEAD {head}; {tag} has no {missing}.",
            "Notice: the contract-version mechanism is newer than that release; "
            "first release sets the baseline.",
        ]
    base = ContractVersion.parse(raw_base, where=f"{tag} {SPEC_PATH}")
    ok, lines = verdict(diff(surface(base_spec), surface(head_spec)), base, head, tag)
    return (0 if ok else 1), lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=_DESCRIPTION)
    parser.add_argument(
        "--repo",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="repository root (default: this script's repository)",
    )
    parser.add_argument(
        "--baseline",
        default=None,
        help="git ref to compare with (default: the latest reachable release tag not on HEAD "
        "and the highest release tag that does not contain HEAD)",
    )
    args = parser.parse_args(argv)
    try:
        code, lines = run(args.repo, args.baseline)
    except ContractCheckError as exc:
        print(f"check_api_contract: cannot check: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines), file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
