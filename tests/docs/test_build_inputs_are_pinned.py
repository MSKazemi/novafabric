"""Every external build input is pinned, and every fetched binary is verified (#220).

A build that names its inputs by a moving reference (``@v4``, ``:latest``, an unpinned
``uvx tool``) or downloads an executable on the strength of TLS alone can produce a
different artifact from the same source tree, and nobody can tell afterwards which one
shipped. This guard fails when one of those references comes back.

What it checks, over the files the public git tracks:

1. **Actions.** Every ``uses:`` of a third-party action in ``.github/workflows/*.yml`` and
   in a composite action (``.github/actions/<name>/action.yml``) names a full 40-hex commit
   SHA and carries a ``# vX.Y.Z`` comment. A ``docker://`` action names an image digest.
   Local ``./`` actions and reusable workflows are exempt.
2. **Dependabot reaches every composite action**, so those SHA pins keep moving: the
   ``github-actions`` entry's ``directories`` must match each composite action's folder.
3. **Images in Dockerfiles.** Every ``FROM`` and ``COPY --from=`` that names an image (not
   an earlier stage, not ``scratch``) carries both a tag and an ``@sha256:`` digest: the
   digest is what is pulled, the tag is what Dependabot reads to propose the next one.
4. **Downloads.** A ``curl``/``wget`` of a non-loopback URL — in a workflow or composite
   ``run:`` step, a Dockerfile ``RUN``, a tracked shell script or the Makefile — is never
   piped into a shell, and the same step verifies a checksum or signature
   (``sha256sum -c``, ``sha512sum -c``, ``shasum -c``, ``cosign verify-blob``,
   ``gh attestation verify``).
5. **Checksum build args are real.** A Dockerfile ``ARG`` whose name contains ``SHA256``
   defaults to 64 lowercase hex characters, so the verification in (4) cannot be emptied.
6. **Tool runners name a version.** ``uvx`` names ``tool==X.Y.Z`` (or ``tool@X.Y.Z``);
   ``go install`` names an exact ``@vX.Y.Z``; npm installs come from the lockfile
   (``npm ci``), never ``npm install``.
7. **uv itself is pinned.** Every ``astral-sh/setup-uv`` step sets an exact ``version:``
   input, and every one of them names the same uv release as the ``uv`` stage of
   ``deploy/docker/Dockerfile``, so CI and the image build with one uv.
8. **Container images in workflows carry a digest.** A job's ``services:`` and
   ``container:`` images, and the image a ``docker run``/``create``/``pull`` in a ``run:``
   step names by tag (literally or through a ``$VAR`` from the workflow, job or step
   ``env:``), carry both a tag and an ``@sha256:`` digest.
9. **Build backends are bounded.** Every ``[build-system] requires`` entry of a tracked
   ``pyproject.toml`` names an exact ``==`` version or an upper bound (``<``), so a new
   major of the backend cannot change a ``uv build`` unannounced.

Exceptions go in :data:`ALLOWED`, each with the reason it is safe. An entry that no
longer matches anything fails :func:`test_every_allowlist_entry_is_still_needed`, so the
list cannot outlive its reasons.

How to bump each pinned input: ``docs/ci.md``, "Pinned build inputs".
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
DEPENDABOT = REPO / ".github" / "dependabot.yml"

#: Justified exceptions: ``"<repo-relative path>::<exact violation text>"`` -> reason.
#: Keep the reason specific enough that a reviewer can check it.
ALLOWED: dict[str, str] = {}

# ---------------------------------------------------------------------------
# Rule 1: actions are pinned to a commit SHA with a release comment.
# ---------------------------------------------------------------------------

_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(?P<ref>[^\s#]+)\s*(?:#\s*(?P<comment>.*))?$")
_SHA_PINNED = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40}$")
_DOCKER_DIGEST = re.compile(r"^docker://[^@\s]+@sha256:[0-9a-f]{64}$")
_VERSION_COMMENT = re.compile(r"^v?\d+(?:\.\d+){0,2}\b")


def uses_violations(text: str) -> list[str]:
    """``uses:`` lines that name a third-party action by a moving reference."""
    out = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        match = _USES.match(line)
        if not match:
            continue
        ref = match.group("ref").strip("'\"")
        if ref.startswith("./"):
            continue
        if ref.startswith("docker://"):
            if not _DOCKER_DIGEST.match(ref):
                out.append(f"line {lineno}: {ref} is not pinned to an image digest")
            continue
        if not _SHA_PINNED.match(ref):
            out.append(f"line {lineno}: {ref} is not pinned to a full commit SHA")
            continue
        comment = (match.group("comment") or "").strip()
        if not _VERSION_COMMENT.match(comment):
            out.append(f"line {lineno}: {ref} has no '# vX.Y.Z' comment naming its release")
    return out


# ---------------------------------------------------------------------------
# Rule 3 and 5: Dockerfile images carry a digest; checksum args are real.
# ---------------------------------------------------------------------------

_IMAGE_PINNED = re.compile(r"^[^@\s:]+(?::\d+)?(?:/[^@\s:]+)*:[^@\s/]+@sha256:[0-9a-f]{64}$")
_SHA_ARG = re.compile(r"^ARG\s+(?P<name>\w*SHA256\w*)(?:=(?P<value>\S*))?$", re.IGNORECASE)


def _instructions(text: str) -> list[tuple[int, str]]:
    """Logical Dockerfile instructions (continuations joined), with their first line."""
    out: list[tuple[int, str]] = []
    buf: list[str] = []
    start = 0
    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not buf and (not line or line.startswith("#")):
            continue
        if buf and line.startswith("#"):
            continue  # a comment inside a continued instruction is dropped by Docker
        if not buf:
            start = lineno
        if line.endswith("\\"):
            buf.append(line[:-1])
            continue
        buf.append(line)
        out.append((start, " ".join(part.strip() for part in buf)))
        buf = []
    if buf:
        out.append((start, " ".join(buf)))
    return out


def _image_ok(image: str, stages: set[str]) -> bool:
    return image == "scratch" or image.lower() in stages or bool(_IMAGE_PINNED.match(image))


def dockerfile_violations(text: str) -> list[str]:
    """Unpinned images, unverified downloads and empty checksum args in a Dockerfile."""
    out = []
    stages: set[str] = set()
    for lineno, instruction in _instructions(text):
        keyword, _, rest = instruction.partition(" ")
        keyword = keyword.upper()
        if keyword == "FROM":
            args = [a for a in rest.split() if not a.startswith("--")]
            image = args[0] if args else ""
            if not _image_ok(image, stages):
                out.append(f"line {lineno}: FROM {image} is not pinned by tag and digest")
            if len(args) >= 3 and args[1].upper() == "AS":
                stages.add(args[2].lower())
        elif keyword == "COPY":
            for arg in rest.split():
                if arg.startswith("--from="):
                    source = arg.removeprefix("--from=")
                    if not source.isdigit() and not _image_ok(source, stages):
                        out.append(
                            f"line {lineno}: COPY --from={source} is not pinned by tag and digest"
                        )
        elif keyword == "ARG":
            match = _SHA_ARG.match(instruction)
            if match and not re.fullmatch(r"[0-9a-f]{64}", match.group("value") or ""):
                out.append(
                    f"line {lineno}: ARG {match.group('name')} has no 64-hex default checksum"
                )
        elif keyword == "RUN":
            out.extend(f"line {lineno}: {v}" for v in script_violations(rest))
    return out


# ---------------------------------------------------------------------------
# Rules 4 and 6: downloads are verified; tool runners name a version.
# ---------------------------------------------------------------------------

_FETCH = re.compile(r"(?<![\w-])(?:curl|wget)\b")
_URL = re.compile(r"""https?://(?P<host>[^/\s"'$:]+)""")
_LOOPBACK = {"localhost", "127.0.0.1", "[::1]", "0.0.0.0"}
_PIPE_TO_SHELL = re.compile(r"\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b")
_VERIFIED = re.compile(
    r"\bsha(?:256|512)sum\b[^\n|;&]*\s(?:-c|--check)\b"
    r"|\bshasum\b[^\n|;&]*\s(?:-c|--check)\b"
    r"|\bcosign\s+verify-blob\b"
    r"|\bgh\s+attestation\s+verify\b"
)
_UVX = re.compile(r"(?<![\w-])uvx\s+(?P<args>[^\n;&|]*)")
_GO_INSTALL = re.compile(r"(?<![\w-])go\s+install\s+(?P<target>\S+)")
_NPM_INSTALL = re.compile(r"(?<![\w-])npm\s+(?:install|i|add)\b")


def _logical_lines(script: str) -> list[str]:
    joined = re.sub(r"\\\n", " ", script)
    return [ln for ln in joined.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def _uvx_pinned(args: str) -> bool:
    tokens = args.split()
    for i, token in enumerate(tokens):
        if token == "--from" and i + 1 < len(tokens):
            return "==" in tokens[i + 1]
        if token.startswith("--from="):
            return "==" in token
    positional = [t for t in tokens if not t.startswith("-")]
    return bool(positional) and ("==" in positional[0] or "@" in positional[0])


def script_violations(script: str) -> list[str]:
    """Unverified downloads and unversioned tool runs in one shell script or step."""
    out = []
    verified = bool(_VERIFIED.search(script))
    for line in _logical_lines(script):
        if _FETCH.search(line):
            hosts = [m.group("host") for m in _URL.finditer(line)]
            external = [h for h in hosts if h not in _LOOPBACK]
            if external and _PIPE_TO_SHELL.search(line):
                out.append(f"download from {external[0]} is piped into a shell")
            elif external and not verified:
                out.append(f"download from {external[0]} is not checksum- or signature-verified")
        for match in _UVX.finditer(line):
            if not _uvx_pinned(match.group("args")):
                out.append(f"uvx {match.group('args').strip()} names no exact version")
        for match in _GO_INSTALL.finditer(line):
            if not re.search(r"@v\d+\.\d+\.\d+$", match.group("target")):
                out.append(f"go install {match.group('target')} names no exact @vX.Y.Z")
        if _NPM_INSTALL.search(line):
            out.append("npm install resolves outside the lockfile; use npm ci")
    return out


def _steps(doc: dict[str, Any]) -> Iterable[tuple[str, dict[str, Any]]]:
    """(location, step) for every step of a workflow or a composite action."""
    for job_name, job in (doc.get("jobs") or {}).items():
        for i, step in enumerate((job or {}).get("steps") or []):
            yield f"job {job_name} step {step.get('name') or i}", step
    runs = doc.get("runs") or {}
    for i, step in enumerate(runs.get("steps") or [] if isinstance(runs, dict) else []):
        yield f"step {step.get('name') or i}", step


def workflow_violations(text: str) -> list[str]:
    """Rules 1, 4, 6, 7 and 8 for one workflow or composite action file."""
    out = uses_violations(text)
    doc = yaml.safe_load(text) or {}
    for where, step in _steps(doc):
        run = step.get("run")
        if isinstance(run, str):
            out.extend(f"{where}: {v}" for v in script_violations(run))
        out.extend(f"{where}: {v}" for v in setup_uv_violations(step))
    out.extend(job_image_violations(doc))
    for where, step, env in _steps_with_env(doc):
        run = step.get("run")
        if isinstance(run, str):
            out.extend(f"{where}: {v}" for v in docker_run_violations(run, env))
    return out


# ---------------------------------------------------------------------------
# Rule 7: setup-uv names an exact uv version.
# ---------------------------------------------------------------------------

_SETUP_UV = re.compile(r"^astral-sh/setup-uv@")
_EXACT_VERSION = re.compile(r"^\d+\.\d+\.\d+$")


def setup_uv_version(step: dict[str, Any]) -> str | None:
    """The ``version:`` input of a setup-uv step, ``""`` if unset, ``None`` for other steps."""
    if not _SETUP_UV.match(str(step.get("uses") or "")):
        return None
    return str((step.get("with") or {}).get("version") or "").strip()


def setup_uv_violations(step: dict[str, Any]) -> list[str]:
    """A setup-uv step that would install whatever uv release is newest that day."""
    version = setup_uv_version(step)
    if version is None or _EXACT_VERSION.match(version):
        return []
    shown = repr(version) if version else "no"
    return [f"astral-sh/setup-uv has {shown} `version:` input; set an exact X.Y.Z"]


# ---------------------------------------------------------------------------
# Rule 8: service, container and `docker run` images carry a digest.
# ---------------------------------------------------------------------------

_DOCKER_CMD = re.compile(
    r"(?<![\w-])docker\s+(?:container\s+|image\s+)?(?:run|create|pull)\b(?P<args>.*)"
)
#: ``name[:port]/path:tag[@digest]`` whose name has a letter, so ``-p 9000:8333`` and
#: ``127.0.0.1:80:80`` are not taken for an image.
_IMAGE_REF = re.compile(
    r"^(?=[^:]*[a-z])[a-z0-9][\w.-]*(?::\d+)?(?:/[\w.-]+)*:\w[\w.-]*(?:@sha256:[0-9a-f]{64})?$"
)
_ENV_REF = re.compile(r"^\$\{?(?P<name>[A-Za-z_]\w*)\}?$")


def _env(block: Any) -> dict[str, str]:
    return {str(k): str(v) for k, v in block.items()} if isinstance(block, dict) else {}


def _steps_with_env(doc: dict[str, Any]) -> Iterable[tuple[str, dict[str, Any], dict[str, str]]]:
    """Like :func:`_steps`, plus the workflow, job and step ``env:`` the step sees."""
    top = _env(doc.get("env"))
    for job_name, job in (doc.get("jobs") or {}).items():
        job_env = {**top, **_env((job or {}).get("env"))}
        for i, step in enumerate((job or {}).get("steps") or []):
            yield (
                f"job {job_name} step {step.get('name') or i}",
                step,
                {**job_env, **_env(step.get("env"))},
            )
    runs = doc.get("runs") or {}
    for i, step in enumerate(runs.get("steps") or [] if isinstance(runs, dict) else []):
        yield f"step {step.get('name') or i}", step, _env(step.get("env"))


def job_image_violations(doc: dict[str, Any]) -> list[str]:
    """``services:`` and ``container:`` images named without a tag and digest."""
    out = []
    for job_name, job in (doc.get("jobs") or {}).items():
        job = job or {}
        images: list[tuple[str, str]] = []
        container = job.get("container")
        if container:
            image = container.get("image") if isinstance(container, dict) else container
            images.append(("container", str(image or "")))
        for svc_name, svc in (job.get("services") or {}).items():
            images.append((f"service {svc_name}", str((svc or {}).get("image") or "")))
        for where, image in images:
            if not _IMAGE_PINNED.match(image):
                out.append(f"job {job_name} {where}: {image} is not pinned by tag and digest")
    return out


def docker_run_violations(script: str, env: dict[str, str]) -> list[str]:
    """The image of a ``docker run``/``create``/``pull`` named by tag but without a digest.

    The image is the first argument that looks like ``name:tag`` or is a lone ``$VAR``
    whose value (from ``env``) does; an untagged literal or a computed name is not
    recognised as an image, which keeps flag values like ``-p 9000:8333`` out.
    """
    out = []
    for line in _logical_lines(script):
        for match in _DOCKER_CMD.finditer(line):
            for token in match.group("args").split():
                token = token.strip("'\"")
                var = _ENV_REF.match(token)
                image = env.get(var.group("name"), "") if var else token
                if var and not image:
                    continue
                if var and not _IMAGE_PINNED.match(image):
                    out.append(f"docker image {token}={image} is not pinned by tag and digest")
                    break
                if _IMAGE_REF.match(image):
                    if not _IMAGE_PINNED.match(image):
                        out.append(f"docker image {image} is not pinned by tag and digest")
                    break
    return out


# ---------------------------------------------------------------------------
# Rule 9: build-system requirements are bounded.
# ---------------------------------------------------------------------------

_BOUNDED = re.compile(r"(?:===?|<|~=)")


def build_requires_violations(text: str) -> list[str]:
    """``[build-system] requires`` entries with neither an exact pin nor an upper bound."""
    requires = (tomllib.loads(text).get("build-system") or {}).get("requires") or []
    return [
        f"[build-system] requires {req!r} has no exact version or upper bound"
        for req in requires
        if not _BOUNDED.search(req.split(";")[0])
    ]


# ---------------------------------------------------------------------------
# The files, from the public git.
# ---------------------------------------------------------------------------


def _tracked() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    )
    return [p for p in result.stdout.splitlines() if p and (REPO / p).is_file()]


TRACKED = _tracked()
WORKFLOW_FILES = sorted(p for p in TRACKED if re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", p))
COMPOSITE_ACTIONS = sorted(
    p for p in TRACKED if re.fullmatch(r"\.github/actions/[^/]+/action\.ya?ml", p)
)
DOCKERFILES = sorted(p for p in TRACKED if "Dockerfile" in Path(p).name)
SHELL_FILES = sorted(p for p in TRACKED if p.endswith(".sh") or p == "Makefile")
PYPROJECTS = sorted(p for p in TRACKED if Path(p).name == "pyproject.toml")


def _violations_for(path: str) -> list[str]:
    text = (REPO / path).read_text(encoding="utf-8")
    if path in DOCKERFILES:
        return dockerfile_violations(text)
    if path in SHELL_FILES:
        return script_violations(text)
    if path in PYPROJECTS:
        return build_requires_violations(text)
    return workflow_violations(text)


def _unallowed(path: str) -> list[str]:
    return [v for v in _violations_for(path) if f"{path}::{v}" not in ALLOWED]


# ---------------------------------------------------------------------------
# The checks catch what they exist to catch.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("      - uses: actions/checkout@v7\n", "not pinned to a full commit SHA"),
        ("      - uses: actions/checkout@main\n", "not pinned to a full commit SHA"),
        ("      - uses: actions/checkout@3d3c42e5\n", "not pinned to a full commit SHA"),
        ("        uses: docker://alpine:3.20\n", "not pinned to an image digest"),
        ("      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n", "no '# vX"),
        (
            "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # main\n",
            "no '# vX",
        ),
    ],
)
def test_a_moving_action_reference_is_caught(line: str, expected: str) -> None:
    found = uses_violations("steps:\n" + line)
    assert len(found) == 1 and expected in found[0], found


def test_pinned_local_and_digest_actions_pass() -> None:
    text = (
        "steps:\n"
        "  - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "  - uses: ./.github/actions/capture\n"
        "  - uses: docker://alpine:3.20@sha256:" + "a" * 64 + "\n"
    )
    assert uses_violations(text) == []


@pytest.mark.parametrize(
    ("dockerfile", "expected"),
    [
        ("FROM python:3.12-slim\n", "FROM python:3.12-slim is not pinned"),
        ("FROM python@sha256:" + "a" * 64 + "\n", "is not pinned by tag and digest"),
        ("FROM python:3.12-slim AS b\nCOPY --from=ghcr.io/astral-sh/uv:latest /uv /uv\n", "FROM"),
        (
            "FROM python:3.12-slim@sha256:"
            + "a" * 64
            + "\nCOPY --from=ghcr.io/astral-sh/uv:latest /uv /u\n",
            "COPY --from=ghcr.io/astral-sh/uv:latest",
        ),
        ("FROM scratch\nARG TOOL_SHA256=\n", "ARG TOOL_SHA256 has no 64-hex"),
        ("FROM scratch\nARG TOOL_SHA256\n", "ARG TOOL_SHA256 has no 64-hex"),
        (
            "FROM scratch\nRUN curl -fsSL -o /usr/local/bin/opa \\\n"
            "    https://github.com/open-policy-agent/opa/releases/download/v1/opa && \\\n"
            "    chmod +x /usr/local/bin/opa\n",
            "download from github.com is not checksum- or signature-verified",
        ),
    ],
)
def test_an_unpinned_dockerfile_input_is_caught(dockerfile: str, expected: str) -> None:
    found = dockerfile_violations(dockerfile)
    assert found and expected in found[0], found


def test_a_pinned_dockerfile_passes() -> None:
    digest = "@sha256:" + "b" * 64
    text = (
        f"FROM ghcr.io/astral-sh/uv:0.13.10{digest} AS uv\n"
        f"FROM --platform=$BUILDPLATFORM python:3.12-slim{digest} AS builder\n"
        "COPY --from=uv /uv /usr/local/bin/uv\n"
        "FROM builder\n"
        "COPY --from=0 /x /x\n"
        f"ARG TOOL_SHA256={'c' * 64}\n"
        "# curl https://example.com/in-a-comment | sh\n"
        "RUN curl -fsSL -o /tmp/t https://example.com/t \\\n"
        '    && echo "${TOOL_SHA256}  /tmp/t" | sha256sum -c -\n'
    )
    assert dockerfile_violations(text) == []


def test_a_registry_with_a_port_is_still_a_pinned_image() -> None:
    assert dockerfile_violations(f"FROM localhost:5000/x:1.0@sha256:{'d' * 64}\n") == []


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        ("curl -fsSL https://get.example.sh | sh\n", "piped into a shell"),
        ("wget -qO- https://get.example.sh | sudo bash\n", "piped into a shell"),
        ("curl -fsSL -o t.tgz https://get.helm.sh/t.tgz\ntar xzf t.tgz\n", "not checksum"),
        ("uvx twine check dist/*\n", "uvx twine check dist/* names no exact version"),
        ('uvx --from "pip-audit" pip-audit\n', "names no exact version"),
        ("go install golang.org/x/vuln/cmd/govulncheck@latest\n", "no exact @vX.Y.Z"),
        ("go install golang.org/x/vuln/cmd/govulncheck\n", "no exact @vX.Y.Z"),
        ("npm install\n", "use npm ci"),
        ("npm i left-pad\n", "use npm ci"),
    ],
)
def test_an_unverified_download_or_unversioned_tool_is_caught(script: str, expected: str) -> None:
    found = script_violations(script)
    assert len(found) == 1 and expected in found[0], found


@pytest.mark.parametrize(
    "script",
    [
        'curl -fsSL -o "$T/h.tgz" "https://get.helm.sh/h.tgz"\n'
        'echo "${HELM_SHA256}  $T/h.tgz" | sha256sum -c -\n',
        "curl -fsSL -o b https://example.com/b && cosign verify-blob --bundle b.json b\n",
        "curl -fsSL -o b https://github.com/o/r/releases/download/v1/b\n"
        "gh attestation verify b --repo o/r\n",
        "if curl -fsS http://localhost:9000/healthz >/dev/null; then :; fi\n",
        'curl "${args[@]}" "http://127.0.0.1:${PORT}/livez"\n',
        'uvx --from "pip-audit==2.10.1" pip-audit -r r.txt\n',
        "uvx ruff@0.9.0 check\n",
        "go install golang.org/x/vuln/cmd/govulncheck@v1.9.0\n",
        "npm ci\nnpx tsc --noEmit\n",
        "# curl https://get.example.sh | sh\n",
    ],
)
def test_verified_loopback_and_versioned_commands_pass(script: str) -> None:
    assert script_violations(script) == []


def test_run_steps_of_workflows_and_composite_actions_are_scanned() -> None:
    workflow = "jobs:\n  a:\n    steps:\n      - name: get\n        run: uvx twine check\n"
    composite = "runs:\n  using: composite\n  steps:\n    - name: get\n      run: npm install\n"
    assert workflow_violations(workflow) == [
        "job a step get: uvx twine check names no exact version"
    ]
    assert workflow_violations(composite) == [
        "step get: npm install resolves outside the lockfile; use npm ci"
    ]


_DIGEST = "@sha256:" + "e" * 64
_UV_SHA = "astral-sh/setup-uv@1db35dd8eee11c5894872e0b383ae6c406cf738d # v10.4.0"


@pytest.mark.parametrize(
    ("with_block", "expected"),
    [
        ("", "has no `version:` input"),
        ("        with:\n          enable-cache: true\n", "has no `version:` input"),
        ('        with:\n          version: "latest"\n', "has 'latest' `version:` input"),
        ('        with:\n          version: "0.13"\n', "has '0.13' `version:` input"),
        ('        with:\n          version: ">=0.13.0"\n', "has '>=0.13.0' `version:` input"),
    ],
)
def test_an_unversioned_setup_uv_is_caught(with_block: str, expected: str) -> None:
    text = f"jobs:\n  a:\n    steps:\n      - name: uv\n        uses: {_UV_SHA}\n" + with_block
    assert workflow_violations(text) == [
        f"job a step uv: astral-sh/setup-uv {expected}; " + "set an exact X.Y.Z"
    ]


def test_a_versioned_setup_uv_passes() -> None:
    text = (
        f"jobs:\n  a:\n    steps:\n      - name: uv\n        uses: {_UV_SHA}\n"
        '        with:\n          version: "0.13.10"\n          enable-cache: true\n'
    )
    assert workflow_violations(text) == []


@pytest.mark.parametrize(
    ("job", "expected"),
    [
        (
            "    services:\n      postgres:\n        image: postgres:16\n",
            "job a service postgres: postgres:16 is not pinned",
        ),
        (
            "    services:\n      pg:\n        image: postgres:16-alpine\n",
            "job a service pg: postgres:16-alpine is not pinned",
        ),
        (
            "    services:\n      pg:\n        image: postgres@sha256:" + "e" * 64 + "\n",
            "job a service pg: postgres@sha256:",
        ),
        ("    container: node:22\n", "job a container: node:22 is not pinned"),
        ("    container:\n      image: node:22\n", "job a container: node:22 is not pinned"),
    ],
)
def test_a_tag_only_job_image_is_caught(job: str, expected: str) -> None:
    found = workflow_violations("jobs:\n  a:\n" + job + "    steps: []\n")
    assert len(found) == 1 and found[0].startswith(expected), found


def test_digest_pinned_job_images_pass() -> None:
    text = (
        "jobs:\n  a:\n"
        f"    container:\n      image: node:22{_DIGEST}\n"
        f"    services:\n      postgres:\n        image: postgres:16{_DIGEST}  # 16.16\n"
        "    steps: []\n"
    )
    assert workflow_violations(text) == []


@pytest.mark.parametrize(
    ("script", "env", "expected"),
    [
        (
            "docker run -d --name s3 -p 9000:8333 chrislusf/seaweedfs:4.48 server -s3\n",
            {},
            "docker image chrislusf/seaweedfs:4.48 is not pinned",
        ),
        ("docker pull postgres:16-alpine\n", {}, "docker image postgres:16-alpine is not"),
        (
            'docker run -d \\\n  -p 9000:8333 \\\n  "$IMG" \\\n  server\n',
            {"IMG": "chrislusf/seaweedfs:4.48"},
            "docker image $IMG=chrislusf/seaweedfs:4.48 is not pinned",
        ),
        (
            "docker container create ${IMG} sleep 1\n",
            {"IMG": "ghcr.io/o/r:1.0"},
            "docker image ${IMG}=ghcr.io/o/r:1.0 is not pinned",
        ),
    ],
)
def test_a_tag_only_docker_run_image_is_caught(
    script: str, env: dict[str, str], expected: str
) -> None:
    found = docker_run_violations(script, env)
    assert len(found) == 1 and found[0].startswith(expected), found


@pytest.mark.parametrize(
    ("script", "env"),
    [
        (f"docker run -d -p 9000:8333 -e K=V chrislusf/seaweedfs:4.48{_DIGEST} server\n", {}),
        ('docker run -d -p 9000:8333 "$IMG" server -s3.port=8333\n', {"IMG": f"a/b:1{_DIGEST}"}),
        ('docker run --rm "$BUILT" --help\n', {}),  # a computed name is not judged
        ("docker run --rm -v /a:/b localhost:5000/x:1.0" + _DIGEST + "\n", {}),
        ("docker logs seaweedfs\n", {}),
        ("# docker run postgres:16\n", {}),
    ],
)
def test_digest_pinned_and_computed_docker_images_pass(script: str, env: dict[str, str]) -> None:
    assert docker_run_violations(script, env) == []


def test_docker_run_sees_workflow_job_and_step_env() -> None:
    text = (
        "env:\n  TOP: a/top:1\n"
        "jobs:\n  a:\n    env:\n      JOB: a/job:1\n    steps:\n"
        "      - name: s\n        env:\n          STEP: a/step:1\n"
        '        run: |\n          docker pull "$TOP"\n          docker pull "$JOB"\n'
        '          docker pull "$STEP"\n'
    )
    found = workflow_violations(text)
    assert [v.split(" is ")[0] for v in found] == [
        "job a step s: docker image $TOP=a/top:1",
        "job a step s: docker image $JOB=a/job:1",
        "job a step s: docker image $STEP=a/step:1",
    ], found


@pytest.mark.parametrize(
    ("requires", "bad"),
    [
        ('["hatchling"]', ["hatchling"]),
        ('["hatchling>=1.33.0"]', ["hatchling>=1.33.0"]),
        ('["hatchling>=1.33.0,<2", "hatch-vcs"]', ["hatch-vcs"]),
    ],
)
def test_an_unbounded_build_backend_is_caught(requires: str, bad: list[str]) -> None:
    found = build_requires_violations(f"[build-system]\nrequires = {requires}\n")
    assert found == [
        f"[build-system] requires {b!r} has no exact version or upper bound" for b in bad
    ]


@pytest.mark.parametrize(
    "requires",
    ['["hatchling>=1.33.0,<2"]', '["hatchling==1.33.0"]', '["hatchling~=1.33"]', "[]"],
)
def test_a_bounded_build_backend_passes(requires: str) -> None:
    assert build_requires_violations(f"[build-system]\nrequires = {requires}\n") == []
    assert build_requires_violations('[project]\nname = "x"\n') == []


# ---------------------------------------------------------------------------
# The repository satisfies them.
# ---------------------------------------------------------------------------


def test_the_scan_has_files_to_check() -> None:
    """Guard the guard: an empty file set would make every assertion vacuous."""
    assert len(WORKFLOW_FILES) >= 10, WORKFLOW_FILES
    assert COMPOSITE_ACTIONS, "found no .github/actions/*/action.yml"
    assert "deploy/docker/Dockerfile" in DOCKERFILES, DOCKERFILES
    assert "pyproject.toml" in PYPROJECTS, PYPROJECTS


@pytest.mark.parametrize("path", WORKFLOW_FILES + COMPOSITE_ACTIONS)
def test_workflow_and_action_inputs_are_pinned(path: str) -> None:
    found = _unallowed(path)
    assert not found, f"{path}:\n  " + "\n  ".join(found)


@pytest.mark.parametrize("path", DOCKERFILES)
def test_dockerfile_inputs_are_pinned(path: str) -> None:
    found = _unallowed(path)
    assert not found, f"{path}:\n  " + "\n  ".join(found)


@pytest.mark.parametrize("path", SHELL_FILES)
def test_shell_script_downloads_are_verified(path: str) -> None:
    found = _unallowed(path)
    assert not found, f"{path}:\n  " + "\n  ".join(found)


@pytest.mark.parametrize("path", PYPROJECTS)
def test_build_backends_are_bounded(path: str) -> None:
    found = _unallowed(path)
    assert not found, f"{path}:\n  " + "\n  ".join(found)


_DOCKERFILE_UV = re.compile(r"^FROM\s+ghcr\.io/astral-sh/uv:(?P<tag>[^@\s]+)@sha256:", re.M)


def test_every_setup_uv_installs_the_image_uv() -> None:
    """CI and the container image build with one uv release.

    Dependabot bumps the Dockerfile's ``uv`` stage but does not read ``setup-uv`` inputs,
    so its uv pull request fails here until every ``version:`` is moved with it:
    ``scripts/sync_uv_pins.py`` does that in one command.
    """
    image = _DOCKERFILE_UV.search((REPO / "deploy" / "docker" / "Dockerfile").read_text())
    assert image, "deploy/docker/Dockerfile has no `FROM ghcr.io/astral-sh/uv:<tag>@sha256:` stage"
    versions: dict[str, str] = {}
    for path in WORKFLOW_FILES + COMPOSITE_ACTIONS:
        doc = yaml.safe_load((REPO / path).read_text(encoding="utf-8")) or {}
        for where, step in _steps(doc):
            version = setup_uv_version(step)
            if version is not None:
                versions[f"{path} {where}"] = version
    assert len(versions) >= 10, versions  # guard the guard: the steps were found
    drift = {k: v for k, v in versions.items() if v != image.group("tag")}
    assert not drift, (
        f"deploy/docker/Dockerfile builds with uv {image.group('tag')}; these setup-uv steps "
        "install another release:\n  "
        + "\n  ".join(f"{k}: {v!r}" for k, v in drift.items())
        + "\nRun `python3 scripts/sync_uv_pins.py` to set them all to the image's uv."
    )


def test_the_runtime_image_verifies_its_opa_download() -> None:
    """The one binary the runtime image fetches is checked for each shipped platform."""
    text = (REPO / "deploy" / "docker" / "Dockerfile").read_text(encoding="utf-8")
    for arch in ("AMD64", "ARM64"):
        assert re.search(rf"^ARG OPA_SHA256_{arch}=[0-9a-f]{{64}}$", text, re.M), arch
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    assert 'echo "${OPA_SHA256}  /tmp/opa" | sha256sum -c -' in code
    assert ":latest" not in code


def _actions_directories() -> list[str]:
    config = yaml.safe_load(DEPENDABOT.read_text(encoding="utf-8"))
    dirs: list[str] = []
    for entry in config.get("updates", []):
        if entry.get("package-ecosystem") == "github-actions":
            dirs.extend(entry.get("directories") or [])
            if entry.get("directory"):
                dirs.append(entry["directory"])
    return ["/" + d.strip("/") for d in dirs]


@pytest.mark.parametrize("path", COMPOSITE_ACTIONS)
def test_dependabot_updates_every_composite_action(path: str) -> None:
    """A composite action outside Dependabot's reach keeps its pins forever."""
    folder = "/" + str(Path(path).parent)
    patterns = _actions_directories()
    assert any(fnmatch.fnmatchcase(folder, pattern) for pattern in patterns), (
        f"{path}: no github-actions `directories` entry in .github/dependabot.yml "
        f"matches {folder!r} (have {patterns})"
    )


def test_every_allowlist_entry_is_still_needed() -> None:
    """An exception that matches nothing is a stale reason waiting to hide a new problem."""
    live = {
        f"{path}::{v}"
        for path in WORKFLOW_FILES + COMPOSITE_ACTIONS + DOCKERFILES + SHELL_FILES + PYPROJECTS
        for v in _violations_for(path)
    }
    stale = sorted(set(ALLOWED) - live)
    assert not stale, "remove these ALLOWED entries; nothing matches them:\n  " + "\n  ".join(stale)
