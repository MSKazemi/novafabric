#!/usr/bin/env python3
# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""Check that the optional Docker Hub mirror serves the released GHCR image (issue #221).

GHCR is canonical. The release check has already verified the GHCR image and knows its OCI
index digest; this script asks Docker Hub, anonymously, what its ``X.Y.Z`` tag holds:

* **match** - the same digest. Pass.
* **mismatch** - another digest. Fail, whatever the release run did.
* absent - then the release run for the tag decides, read from the GitHub API:

  - **missing** - the run used the mirror (any Docker Hub step ran). Fail.
  - **disabled** - the job succeeded with every Docker Hub step skipped, which happens only
    when the mirror was not configured for that release. Pass.
  - **undetermined** - no such evidence (no run record, or the job stopped before the mirror
    steps). Fail: an absent mirror is never assumed to be intended.

A registry or API that cannot be read is an error (exit 2), never one of the verdicts above.
Nothing is written anywhere and no publishing credential is used: the only token is
``GH_TOKEN``, to read run records.

Exit codes: 0 match or disabled, 1 mismatch, missing or undetermined, 2 could not check.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import Any

#: The steps of release-image.yml that touch Docker Hub. A test keeps them equal to the
#: workflow; releases made by the older publish-image.yml have the login step under the
#: same name.
MIRROR_STEPS = (
    "Log in to Docker Hub",
    "Promote the scanned digest to Docker Hub (optional mirror)",
    "Move release tags on Docker Hub (optional mirror)",
)
ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
ATTEMPTS = 3
PAGE_SIZE = 100
#: Far past anything a release commit collects; a bound, so the lookup always ends.
MAX_PAGES = 100
# Per address, and urllib tries every address in turn: kept short for broken IPv6 routes.
TIMEOUT_S = 10

Http = Callable[[str, Mapping[str, str]], tuple[int, bytes]]
Sleep = Callable[[float], None]


class CheckError(Exception):
    """The mirror could not be checked. Not a verdict about the mirror."""


def urllib_http(url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _get(fetch: Http, sleep: Sleep, url: str, headers: Mapping[str, str]) -> tuple[int, bytes]:
    """One GET, retried on a transport error, a rate limit or a server error."""
    failure = ""
    for attempt in range(ATTEMPTS):
        try:
            status, body = fetch(url, headers)
        except (OSError, http.client.HTTPException) as exc:
            failure = str(exc)
        else:
            if status != 429 and status < 500:
                return status, body
            failure = f"HTTP {status}"
        if attempt + 1 < ATTEMPTS:
            sleep(2.0**attempt)
    raise CheckError(f"{url}: {failure}")


def _json(fetch: Http, sleep: Sleep, url: str, headers: Mapping[str, str]) -> Any:
    status, body = _get(fetch, sleep, url, headers)
    if status != 200:
        raise CheckError(f"{url}: HTTP {status}")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise CheckError(f"{url}: not JSON") from exc


def _pages(
    fetch: Http, sleep: Sleep, url: str, headers: Mapping[str, str], key: str
) -> list[dict[str, Any]]:
    """Every item of a paged GitHub list. A commit's runs outgrow one page within weeks."""
    items: list[dict[str, Any]] = []
    for page in range(1, MAX_PAGES + 1):
        chunk = _json(fetch, sleep, f"{url}&per_page={PAGE_SIZE}&page={page}", headers).get(key, [])
        items.extend(chunk)
        if len(chunk) < PAGE_SIZE:
            return items
    raise CheckError(f"{url}: more than {MAX_PAGES} pages")


def mirror_digest(fetch: Http, sleep: Sleep, path: str, version: str) -> str | None:
    """The digest behind ``docker.io/<path>:<version>``, or None if there is no such tag."""
    query = urllib.parse.urlencode(
        {"service": "registry.docker.io", "scope": f"repository:{path}:pull"}
    )
    token = _json(fetch, sleep, f"https://auth.docker.io/token?{query}", {}).get("token")
    if not token:
        raise CheckError("auth.docker.io returned no pull token")
    url = f"https://registry-1.docker.io/v2/{path}/manifests/{version}"
    status, body = _get(fetch, sleep, url, {"Authorization": f"Bearer {token}", "Accept": ACCEPT})
    if status == 404:
        return None
    if status != 200:
        raise CheckError(f"{url}: HTTP {status}")
    # Hash the bytes served rather than trust a header.
    return "sha256:" + hashlib.sha256(body).hexdigest()


def release_jobs(
    fetch: Http, sleep: Sleep, repo: str, signer: str, tag: str, git_sha: str
) -> list[dict[str, Any]]:
    """Every job, of every attempt, of the image workflow's runs for this release tag."""
    headers = {"Accept": "application/vnd.github+json"}
    if token := os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    base = f"https://api.github.com/repos/{repo}/actions/runs"
    jobs: list[dict[str, Any]] = []
    for run in _pages(fetch, sleep, f"{base}?head_sha={git_sha}", headers, "workflow_runs"):
        if (
            str(run.get("path", "")).split("@")[0] == f".github/workflows/{signer}"
            and run.get("head_branch") == tag
            and run.get("head_sha") == git_sha
            and run.get("event") in ("push", "workflow_dispatch")
        ):
            url = f"{base}/{int(run['id'])}/jobs?filter=all"
            jobs.extend(_pages(fetch, sleep, url, headers, "jobs"))
    return jobs


def expectation(jobs: Sequence[Mapping[str, Any]]) -> str:
    """``expected``, ``disabled`` or ``unknown``: what the release run shows about the mirror."""
    disabled = False
    for job in jobs:
        conclusions = [
            step.get("conclusion")
            for step in job.get("steps", [])
            if step.get("name") in MIRROR_STEPS
        ]
        if any(c not in ("skipped", None) for c in conclusions):
            return "expected"
        # Skipped steps of a failed job say nothing: it may have stopped before them.
        if conclusions and job.get("conclusion") == "success":
            disabled = disabled or all(c == "skipped" for c in conclusions)
    return "disabled" if disabled else "unknown"


def _parse(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Check the Docker Hub mirror of a release.")
    parser.add_argument("--repo", required=True, help="GitHub owner/name of the release")
    parser.add_argument("--tag", required=True, help="release tag, vX.Y.Z")
    parser.add_argument("--git-sha", required=True, help="commit the tag points at")
    parser.add_argument("--signer", required=True, help="image workflow file name")
    parser.add_argument("--mirror", required=True, help="docker.io/<namespace>/<name>")
    parser.add_argument("--digest", required=True, help="verified GHCR index digest")
    args = parser.parse_args(argv)
    name = r"[a-z0-9]+(?:[._-][a-z0-9]+)*"
    for option, pattern in (
        ("repo", r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"),
        ("tag", r"v\d+\.\d+\.\d+"),
        ("git_sha", r"[0-9a-f]{40}"),
        ("signer", r"[A-Za-z0-9_-]+\.yml"),
        ("mirror", rf"docker\.io/{name}/{name}"),
        ("digest", r"sha256:[0-9a-f]{64}"),
    ):
        if not re.fullmatch(pattern, getattr(args, option)):
            flag, value = option.replace("_", "-"), getattr(args, option)
            raise CheckError(f"--{flag}: not accepted: {value!r}")
    return args


def main(
    argv: Sequence[str] | None = None, *, fetch: Http = urllib_http, sleep: Sleep = time.sleep
) -> int:
    try:
        args = _parse(argv)
        ref = f"{args.mirror}:{args.tag[1:]}"
        found = mirror_digest(fetch, sleep, args.mirror.removeprefix("docker.io/"), args.tag[1:])
        if found == args.digest:
            print(f"Docker Hub mirror match: {ref} is {found}, as on GHCR.")
            return 0
        if found is not None:
            print(f"::error::Docker Hub mirror mismatch: {ref} is {found}, GHCR is {args.digest}.")
            return 1
        jobs = release_jobs(fetch, sleep, args.repo, args.signer, args.tag, args.git_sha)
    except CheckError as exc:
        print(f"::error::could not check the Docker Hub mirror: {exc}", file=sys.stderr)
        return 2
    state = expectation(jobs)
    if state == "disabled":
        print(f"Docker Hub mirror disabled for {args.tag}: its release run skipped it.")
        return 0
    if state == "expected":
        print(f"::error::Docker Hub mirror missing: {ref} is absent, but the release run used it.")
        return 1
    print(
        f"::error::Docker Hub mirror undetermined: {ref} is absent and no release run of "
        f"{args.signer} for {args.tag} shows the mirror was switched off."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
