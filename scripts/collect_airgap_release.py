#!/usr/bin/env python3
# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Collect one published NovaFabric release into a directory for an isolated network.

Experimental. Run it on a connected machine, from a checkout that has the
release's commit. ``build_airgap_bundle.py`` packs files you built yourself and
signs them with your key; this script takes only what the release published, by
digest, and signs nothing. Check the result on the isolated host with
``verify_airgap_release.py``.

The chain, each step checked before the next one uses it:

1. ``release-manifest.json`` and its Sigstore bundle, from the GitHub Release;
   ``cosign verify-blob`` must accept the exact identity of the release check
   workflow. A release without a signed manifest cannot be collected.
2. That manifest gives the source commit. ``uv.lock`` and ``pyproject.toml`` are
   read from that commit in this checkout, and ``uv export --locked`` turns them
   into hashed pins.
3. ``pip download --require-hashes --only-binary=:all:`` fetches the NovaFabric
   wheel (its hash from the manifest) and every pinned dependency (its hash from
   the lock).
4. The Helm chart is read from its registry by the digest in the manifest, and
   must be the ``.tgz`` the manifest lists.
5. With ``--with-images``: the signed Compose bundle from the GitHub Release, and
   every image it pins, read from the registry by digest for the one platform
   named, every blob hashed. The registry's own bytes are kept, with the image's
   attestation manifests (SBOM and provenance) when it has them. No Docker needed.

The directory gets ``airgap-release-manifest.json`` (every file with its size and
SHA-256, in the format of ``release_manifest.py``) and must pass
``verify_airgap_release.py`` before it appears under its final name; on any
failure nothing is left behind. The manifest's SHA-256 is printed: carry it to
the isolated side separately and pass it as ``--manifest-sha256``.

Licences: ``airgap-collection.json`` lists the licence each wheel declares. One
that is not permissive stops the run, naming it, until you accept that package
with ``--accept-licence NAME``. Images are left out unless you ask for them: they
hold an operating system with GPL and LGPL packages, which this script does not
inventory. Redistributing any of it is your decision.

The wheels are for the platform and Python version of ``--pip-python``, because
pip evaluates environment markers for the interpreter it runs on; ``--platform``
must name that interpreter's architecture.

Usage:
    uv run python scripts/collect_airgap_release.py --version 0.121.0 \\
        --platform linux/amd64 --pip-python /usr/bin/python3.12 \\
        --accept-licence certifi [--extras server] [--with-images] \\
        --out novafabric-airgap-0.121.0/

Needs ``uv``, ``cosign`` 3.x, ``git`` and a Python with ``pip``.
Exit codes: 0 collected and verified, 1 refused or failed, 2 usage error.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import http.client
import importlib.util
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from importlib.metadata import PathDistribution
from pathlib import Path
from types import ModuleType
from typing import IO, Any

SCRIPTS = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS.parent
RELEASES = "https://github.com/MSKazemi/novafabric/releases/download"
#: Who signs the release manifest and the Compose bundle (docs/release-manifest.md).
SIGNER = (
    "https://github.com/MSKazemi/novafabric/.github/workflows/verify-release.yml@refs/heads/main"
)
ISSUER = "https://token.actions.githubusercontent.com"
MANIFEST_NAME = "airgap-release-manifest.json"
#: Copied into the directory for convenience; run your own copy, not that one.
VERIFIER_FILES = ("verify_airgap_release.py", "release_manifest.py", "build_compose_bundle.py")
CHART_LAYER = "application/vnd.cncf.helm.chart.content.v1.tar+gzip"
IMAGE_LICENCE = (
    "various: an operating system with GPL and LGPL packages, and other software; not inventoried"
)

MAX_SMALL_BYTES = 8 << 20
MAX_BLOB_BYTES = 16 << 30
TIMEOUT_SECONDS = 60
ATTEMPTS = 3
_CHUNK = 1 << 20
_ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)
_CHALLENGE = re.compile(r'([a-z]+)="([^"]*)"')


class CollectError(Exception):
    """The release cannot be collected; the message says why."""


@functools.cache
def _sibling(stem: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"_nova_collect_{stem}", SCRIPTS / f"{stem}.py")
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {stem}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ── network ─────────────────────────────────────────────────────────────────


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Follow redirects to https only (registries send blobs from another host)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not newurl.startswith("https://"):
            raise CollectError(f"{req.full_url} redirects to a URL that is not https")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Network:
    """Anonymous https downloads: release assets, and registry content by digest."""

    def __init__(self, *handlers: urllib.request.BaseHandler) -> None:
        self._opener = urllib.request.build_opener(_HttpsOnly(), *handlers)
        self._tokens: dict[tuple[str, str], str] = {}

    def _open(self, url: str, *, accept: str = "*/*", token: str | None = None) -> Any:
        request = urllib.request.Request(url, headers={"Accept": accept})
        if token is not None:
            # Unredirected: the token must not follow a redirect to a storage host.
            request.add_unredirected_header("Authorization", f"Bearer {token}")
        return self._opener.open(request, timeout=TIMEOUT_SECONDS)

    def small(self, url: str) -> bytes:
        """A file of at most :data:`MAX_SMALL_BYTES`."""
        data: bytes = self._retry(url, lambda: self._read_small(self._open(url), url))
        return data

    @staticmethod
    def _read_small(response: IO[bytes], url: str) -> bytes:
        with response:
            data = response.read(MAX_SMALL_BYTES + 1)
        if len(data) > MAX_SMALL_BYTES:
            raise CollectError(f"{url} is larger than {MAX_SMALL_BYTES} bytes")
        return data

    @staticmethod
    def _retry(what: str, action: Any) -> Any:
        failure: Exception | None = None
        for attempt in range(1, ATTEMPTS + 1):
            try:
                return action()
            except urllib.error.HTTPError as exc:
                if exc.code < 500 and exc.code != 429:
                    raise CollectError(f"{what}: HTTP {exc.code}") from exc
                failure = exc
            except (OSError, http.client.HTTPException) as exc:
                failure = exc
            if attempt < ATTEMPTS:
                time.sleep(attempt)
        raise CollectError(f"{what}: {failure} (after {ATTEMPTS} attempts)")

    def _registry(self, repository: str, kind: str, digest: str) -> Any:
        host, _, path = repository.partition("/")
        if host == "docker.io":
            host = "registry-1.docker.io"
        url = f"https://{host}/v2/{path}/{kind}/{digest}"
        token = self._tokens.get((host, path))
        try:
            return self._open(url, accept=_ACCEPT, token=token)
        except urllib.error.HTTPError as exc:
            if exc.code != 401 or token is not None:
                raise
            challenge = exc.headers.get("WWW-Authenticate", "")
        fields = dict(_CHALLENGE.findall(challenge))
        realm = fields.get("realm", "")
        if not challenge.lower().startswith("bearer ") or not realm.startswith("https://"):
            raise CollectError(f"{host} asks for a login this script does not support")
        query = urllib.parse.urlencode(
            {"service": fields.get("service", ""), "scope": f"repository:{path}:pull"}
        )
        answer = json.loads(self._read_small(self._open(f"{realm}?{query}"), realm))
        self._tokens[host, path] = token = str(answer.get("token") or answer.get("access_token"))
        return self._open(url, accept=_ACCEPT, token=token)

    def manifest(self, repository: str, digest: str) -> bytes:
        """The manifest or index *digest* names, as the registry stores it."""
        what = f"{repository}@{digest}"
        data: bytes = self._retry(
            what,
            lambda: self._read_small(self._registry(repository, "manifests", digest), what),
        )
        if f"sha256:{hashlib.sha256(data).hexdigest()}" != digest:
            raise CollectError(f"{what}: the registry sent other bytes than the digest names")
        return data

    def blob(self, repository: str, digest: str, size: int, dest: Path) -> None:
        """Write the blob *digest* (exactly *size* bytes) to *dest*."""
        what = f"{repository} blob {digest}"
        if size > MAX_BLOB_BYTES:
            raise CollectError(f"{what} is larger than {MAX_BLOB_BYTES} bytes")

        def fetch() -> tuple[int, str]:
            hasher = hashlib.sha256()
            left = size + 1  # one byte more, so a longer answer is noticed
            with self._registry(repository, "blobs", digest) as response, dest.open("wb") as out:
                while left and (chunk := response.read(min(left, _CHUNK))):
                    hasher.update(chunk)
                    out.write(chunk)
                    left -= len(chunk)
            return size + 1 - left, f"sha256:{hasher.hexdigest()}"

        if self._retry(what, fetch) != (size, digest):
            raise CollectError(f"{what}: the registry sent other bytes than the digest names")


# ── images and the chart ────────────────────────────────────────────────────


def _descriptor(obj: Any, what: str) -> tuple[str, int]:
    """(sha256 digest, size), checked: both go into a URL or a file name."""
    verifier = _sibling("verify_airgap_release")
    try:
        hex_digest, size = verifier._descriptor(obj, what)
    except verifier.ArchiveProblem as exc:
        raise CollectError(str(exc)) from exc
    return f"sha256:{hex_digest}", size


def _document(raw: bytes, what: str) -> dict[str, Any]:
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise CollectError(f"{what} is not valid JSON") from exc
    if not isinstance(doc, dict):
        raise CollectError(f"{what} is not a JSON object")
    return doc


def _children(index: dict[str, Any], platform: str, what: str) -> list[dict[str, Any]]:
    """The one manifest for *platform*, then the attestations made for it."""
    entries = [e for e in index["manifests"] if isinstance(e, dict)]
    chosen = []
    for entry in entries:
        target = entry.get("platform")
        if isinstance(target, dict):
            if f"{target.get('os')}/{target.get('architecture')}" == platform:
                chosen.append(entry)
    if len(chosen) != 1:
        raise CollectError(f"{what} has {len(chosen)} manifests for {platform}, expected 1")
    digest, _ = _descriptor(chosen[0], what)
    return chosen + [
        e
        for e in entries
        if (e.get("annotations") or {}).get("vnd.docker.reference.digest") == digest
    ]


def save_image(net: Network, reference: str, platform: str, dest: Path) -> None:
    """Write the pinned image *reference* for *platform* as an OCI layout tar.

    The layout is the one ``docker save`` writes: the registry's own index and
    manifests, and a ``manifest.json`` for Docker's classic image store.
    """
    match = _sibling("verify_airgap_release")._PINNED.fullmatch(reference)
    if match is None:
        raise CollectError(f"image {reference!r} is not pinned as name:tag@sha256:<64 hex>")
    tag, root = match.group("tag"), match.group("digest")
    full_name = _sibling("build_airgap_bundle")._full_name(match.group("name"))
    documents = {root: net.manifest(full_name, root)}
    top = _document(documents[root], reference)
    if isinstance(top.get("manifests"), list):
        manifests = []
        for child in _children(top, platform, reference):
            digest, _ = _descriptor(child, reference)
            documents[digest] = net.manifest(full_name, digest)
            manifests.append(_document(documents[digest], f"{reference} manifest {digest}"))
    else:
        manifests = [top]

    blobs: dict[str, int] = {}
    paths: list[list[str]] = []
    for doc in manifests:
        layers = doc.get("layers")
        if not isinstance(layers, list):
            raise CollectError(f"{reference}: a manifest has no layers")
        parts = [_descriptor(part, reference) for part in (doc.get("config"), *layers)]
        blobs.update(parts)
        paths.append([f"blobs/sha256/{digest[7:]}" for digest, _ in parts])

    media_type = str(top.get("mediaType") or "application/vnd.oci.image.index.v1+json")
    names = {
        "io.containerd.image.name": f"{full_name}:{tag}",
        "org.opencontainers.image.ref.name": tag,
    }
    root_entry = {
        "mediaType": media_type,
        "digest": root,
        "size": len(documents[root]),
        "annotations": names,
    }
    layout: dict[str, Any] = {
        "oci-layout": {"imageLayoutVersion": "1.0.0"},
        "index.json": {"schemaVersion": 2, "manifests": [root_entry]},
        "manifest.json": [
            {
                "Config": paths[0][0],
                "RepoTags": [f"{match.group('name')}:{tag}"],
                "Layers": paths[0][1:],
            }
        ],
    }
    with tempfile.TemporaryDirectory(prefix=".blobs-", dir=dest.parent) as tmp:
        part = Path(tmp, "blob")
        with tarfile.open(dest, "w", format=tarfile.USTAR_FORMAT) as tar:
            for name, obj in layout.items():
                part.write_bytes(json.dumps(obj, sort_keys=True).encode())
                _add(tar, part, name)
            for digest, data in sorted(documents.items()):
                part.write_bytes(data)
                _add(tar, part, f"blobs/sha256/{digest[7:]}")
            for digest, size in sorted(blobs.items()):
                net.blob(full_name, digest, size, part)
                _add(tar, part, f"blobs/sha256/{digest[7:]}")


def _add(tar: tarfile.TarFile, source: Path, name: str) -> None:
    info = tarfile.TarInfo(name)  # mtime 0, uid 0, mode 0644: nothing about this machine
    info.size = source.stat().st_size
    with source.open("rb") as handle:
        tar.addfile(info, handle)


def save_chart(net: Network, upstream: dict[str, Any], dest_dir: Path) -> str:
    """Write the chart ``.tgz`` the release manifest lists; return its file name."""
    listed = [a for a in upstream["artifacts"] if a["kind"] == "helm-chart"]
    charts = upstream.get("charts", [])
    if len(listed) != 1 or len(charts) != 1:
        raise CollectError(
            "the release manifest does not give one Helm chart by digest "
            "(manifests of format version 1 give none)"
        )
    repository, digest = charts[0]["repository"], charts[0]["digest"]
    what = f"chart {repository}@{digest}"
    layers = _document(net.manifest(repository, digest), what).get("layers")
    contents = [
        _descriptor(layer, what)
        for layer in (layers if isinstance(layers, list) else [])
        if isinstance(layer, dict) and layer.get("mediaType") == CHART_LAYER
    ]
    if contents != [(f"sha256:{listed[0]['sha256']}", listed[0]["size"])]:
        raise CollectError(f"{what} is not the {listed[0]['name']} the release manifest lists")
    net.blob(repository, *contents[0], dest_dir / listed[0]["name"])
    return str(listed[0]["name"])


# ── licences ────────────────────────────────────────────────────────────────


def wheel_licence(wheel: Path) -> tuple[str, str]:
    """(licence the wheel declares, ADR-0024 tier), read from the wheel itself."""
    gate = _sibling("license_gate")
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        info = sorted({n.split("/")[0] for n in names if n.split("/")[0].endswith(".dist-info")})
        if len(info) != 1:
            raise CollectError(f"{wheel.name} does not hold exactly one .dist-info directory")
        dist = PathDistribution(zipfile.Path(archive, f"{info[0]}/"))
        text, source = gate.resolve_license(dist)
        if source != "none":
            return text, gate.classify(text, prose=source.startswith("License-File"))
        # A licence declared only as a file: the gate looks for it on disk, so read it here.
        for name in names:
            if name.startswith(f"{info[0]}/") and re.search(r"licen[cs]e|copying", name, re.I):
                head = " ".join(archive.read(name).decode("utf-8", "replace").split()[:40])
                if (tier := gate.classify(head, prose=True)) != "unknown":
                    return f"see {name}", tier
    return "not declared", "unknown"


def list_licences(wheels: list[Path], accepted: set[str]) -> list[dict[str, Any]]:
    """One entry per wheel; refuses a non-permissive one that was not accepted."""
    gate = _sibling("license_gate")
    try:
        declared = gate.load_declarations(REPO_ROOT / ".license-policy.toml")
    except gate.PolicyError as exc:
        raise CollectError(str(exc)) from exc
    entries: list[dict[str, Any]] = []
    refused: list[str] = []
    for wheel in wheels:
        file_name, version = wheel.name.split("-")[:2]
        name = gate._normalize(file_name)
        licence, tier = wheel_licence(wheel)
        # The project's reviewed declaration corrects wrong or missing metadata; it
        # can never lift tier D, which has no declaration.
        if name in declared and tier != "D":
            licence, tier = declared[name].license_id, declared[name].tier
        permissive = tier == "A"
        entries.append(
            {"name": name, "version": version, "licence": licence, "permissive": permissive}
        )
        if tier == "D":
            refused.append(f"{name} {version}: {licence} (field-of-use terms; cannot be accepted)")
        elif not permissive and name not in accepted:
            refused.append(f"{name} {version}: {licence} (--accept-licence {name})")
    if refused:
        raise CollectError(
            "not every licence is permissive. NovaFabric needs these packages, so they are "
            "not left out silently; accept each one to include it:\n  - " + "\n  - ".join(refused)
        )
    return entries


# ── the collection ──────────────────────────────────────────────────────────


def signed_asset(net: Network, version: str, name: str, dest_dir: Path) -> Path:
    """Download a GitHub Release asset and its Sigstore bundle; cosign must accept it."""
    base = f"{RELEASES}/v{version}"
    dest, signature = dest_dir / name, dest_dir / f"{name}.sigstore.json"
    try:
        dest.write_bytes(net.small(f"{base}/{name}"))
        signature.write_bytes(net.small(f"{base}/{name}.sigstore.json"))
    except CollectError as exc:
        raise CollectError(
            f"{exc}\nThe release check attaches {name} and its signature to the GitHub "
            "Release after publication; a release without them cannot be collected"
        ) from exc
    _run(
        "cosign", "verify-blob", str(dest), "--bundle", str(signature),
        "--certificate-identity", SIGNER, "--certificate-oidc-issuer", ISSUER,
    )  # fmt: skip
    return dest


def _run(*cmd: str) -> str:
    builder = _sibling("build_airgap_bundle")
    try:
        out: str = builder._run(list(cmd))
    except builder.ClosureError as exc:
        raise CollectError(str(exc)) from exc
    return out


def download_wheels(
    upstream: dict[str, Any], extras_spec: str, pip_python: str, platform: str, dest: Path
) -> tuple[list[Path], str, dict[str, Any]]:
    """The NovaFabric wheel and its pinned dependencies; also requirements and target."""
    builder = _sibling("build_airgap_bundle")
    version, commit = upstream["version"], upstream["source"]["git_sha"]
    released = [a for a in upstream["artifacts"] if a["kind"] == "wheel"]
    if len(released) != 1:
        raise CollectError("the release manifest does not list exactly one wheel")
    with tempfile.TemporaryDirectory(prefix=".lock-", dir=dest.parent) as tmp:
        project = Path(tmp)
        try:
            for name in ("pyproject.toml", "uv.lock"):
                text = builder._run(["git", "-C", str(REPO_ROOT), "show", f"{commit}:{name}"])
                (project / name).write_text(text, encoding="utf-8")
        except builder.ClosureError as exc:
            raise CollectError(
                f"cannot read the release commit {commit} from this checkout "
                f"(git fetch --tags origin): {exc}"
            ) from exc
        try:
            target = builder.describe_target(pip_python, None, [])
            if f"linux/{target['architecture']}" != platform:
                raise CollectError(
                    f"--platform is {platform}, but {pip_python} is for "
                    f"{target['build_host_platform']}. Collect on a host of the target "
                    "architecture: pip evaluates environment markers for its own interpreter"
                )
            extras = builder.parse_extras(
                extras_spec, builder.declared_extras(project / "pyproject.toml")
            )
            pins = project / "pins.txt"
            pins.write_text(
                builder.export_requirements(project, extras, "uv").rstrip("\n")
                + f"\nnovafabric=={version} \\\n    --hash=sha256:{released[0]['sha256']}\n",
                encoding="utf-8",
            )
            wheels = builder.download_wheels([pip_python, "-m", "pip"], pins, dest, None, [])
        except builder.ClosureError as exc:
            raise CollectError(str(exc)) from exc
    lines = []
    for wheel in wheels:
        name, wheel_version = wheel.name.split("-")[:2]
        if name == "novafabric" and extras:
            name += f"[{','.join(extras)}]"
        lines.append(f"{name}=={wheel_version} --hash=sha256:{builder.sha256_file(wheel)}\n")
    target["extras"] = extras
    return wheels, "".join(lines), target


def collect(
    *,
    version: str,
    platform: str,
    out: Path,
    pip_python: str,
    extras: str = "",
    with_images: bool = False,
    accepted: frozenset[str] | set[str] = frozenset(),
    net: Network,
) -> str:
    """Collect the release into *out*; return the SHA-256 of its manifest."""
    verifier = _sibling("verify_airgap_release")
    manifests = _sibling("release_manifest")
    if os.path.lexists(out):
        raise CollectError(f"{out} already exists; choose a new directory")
    work = Path(tempfile.mkdtemp(prefix=".airgap-collect-", dir=out.resolve().parent))
    try:
        root = work / "release"
        root.mkdir()
        upstream_path = signed_asset(net, version, verifier.UPSTREAM_NAME, root)
        try:
            upstream = manifests.parse_manifest(upstream_path.read_bytes())
        except manifests.ManifestError as exc:
            raise CollectError(f"the release manifest is malformed: {exc}") from exc
        if upstream["version"] != version:
            raise CollectError(f"the manifest of v{version} is for {upstream['version']}")

        wheel_dir = work / "wheels"
        wheel_dir.mkdir()
        wheels, requirements, target = download_wheels(
            upstream, extras, pip_python, platform, wheel_dir
        )
        contents = list_licences(wheels, set(accepted))
        for wheel in wheels:
            wheel.rename(root / wheel.name)
        (root / verifier.REQUIREMENTS_NAME).write_text(requirements, encoding="utf-8")
        own = {"version": version, "licence": "Apache-2.0", "permissive": True}
        contents.append({"name": save_chart(net, upstream, root), **own})

        if with_images:
            bundle = signed_asset(net, version, f"novafabric-compose-{version}.tar.gz", root)
            contents.append({"name": bundle.name, **own})
            for reference in compose_images(bundle, version):
                repository = reference.partition("@")[0].rpartition(":")[0]
                archive = repository.rpartition("/")[2] + verifier.IMAGE_ARCHIVE_SUFFIX
                if (root / archive).exists():
                    raise CollectError(f"two images would be written to {archive}")
                save_image(net, reference, platform, root / archive)
                contents.append({"name": reference, "licence": IMAGE_LICENCE, "permissive": False})
        for name in VERIFIER_FILES:
            shutil.copyfile(SCRIPTS / name, root / name)
        collection = {
            "kind": verifier.COLLECTION_KIND,
            "format_version": 1,
            "version": version,
            "platform": platform,
            "python_version": target["python_version"],
            "extras": target["extras"],
            "compose": with_images,
            "contents": contents,
        }
        (root / verifier.COLLECTION_NAME).write_text(
            json.dumps(collection, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        digest = write_manifest(root, upstream)
        report = verifier.verify_airgap_dir(root / MANIFEST_NAME, root, digest)
        if report.exit_code() != 0:
            base = report.base
            found = [base.malformed or "", *base.mismatched, *base.missing, *base.extra]
            raise CollectError("the collected directory does not verify: " + "; ".join(found))
        root.rename(out)
        return digest
    finally:
        shutil.rmtree(work, ignore_errors=True)


def compose_images(bundle: Path, version: str) -> list[str]:
    """The image references the signed Compose bundle pins, after the bundle's own check."""
    verifier = _sibling("verify_airgap_release")
    data = bundle.read_bytes()
    expected = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    dir_fd = _sibling("release_manifest").open_directory(bundle.parent)
    try:
        pins: list[str] = verifier._compose_pins(dir_fd, bundle.name, expected, version)
    except ValueError as exc:
        raise CollectError(f"{bundle.name}: {exc}") from exc
    finally:
        os.close(dir_fd)
    return pins


def write_manifest(root: Path, upstream: dict[str, Any]) -> str:
    """Inventory *root*, with the source, images and chart digests of the release."""
    manifests = _sibling("release_manifest")
    try:
        manifest = manifests.build_manifest(
            root,
            version=upstream["version"],
            git_sha=upstream["source"]["git_sha"],
            tag=upstream["source"].get("tag"),
            images=[f"{i['repository']}@{i['digest']}" for i in upstream["images"]],
            charts=[f"{c['repository']}@{c['digest']}" for c in upstream.get("charts", [])],
        )
    except manifests.InputRefused as exc:
        raise CollectError(str(exc)) from exc
    data: bytes = manifests.canonical_bytes(manifest)
    (root / MANIFEST_NAME).write_bytes(data)
    return hashlib.sha256(data).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--version", required=True, help="the release, X.Y.Z")
    parser.add_argument("--platform", required=True, choices=("linux/amd64", "linux/arm64"))
    parser.add_argument("--out", required=True, type=Path, help="new directory to create")
    parser.add_argument(
        "--pip-python",
        default=sys.executable,
        help="a Python with pip, of the version and platform the isolated host has",
    )
    parser.add_argument("--extras", default="", help="comma-separated extras (default: core)")
    parser.add_argument(
        "--with-images",
        action="store_true",
        help="also collect the Compose bundle and the images it pins; they hold GPL and "
        "LGPL operating-system packages",
    )
    parser.add_argument(
        "--accept-licence",
        action="append",
        default=[],
        metavar="NAME",
        help="repeatable: include this package although its licence is not permissive",
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error(f"--version {args.version!r} is not X.Y.Z")
    if not args.out.resolve().parent.is_dir():
        parser.error(f"--out: {args.out.resolve().parent} is not a directory")
    try:
        digest = collect(
            version=args.version,
            platform=args.platform,
            out=args.out,
            pip_python=args.pip_python,
            extras=args.extras,
            with_images=args.with_images,
            accepted={re.sub(r"[-_.]+", "-", n).lower() for n in args.accept_licence},
            net=Network(),
        )
    except (CollectError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"collected NovaFabric {args.version} for {args.platform} in {args.out}")
    print(f"{MANIFEST_NAME} sha256 {digest}")
    print("carry that value to the isolated host separately from the directory, then run there:")
    print(
        f"  python3 <your copy>/verify_airgap_release.py --manifest {args.out.name}/"
        f"{MANIFEST_NAME} --dir {args.out.name} --manifest-sha256 {digest}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
