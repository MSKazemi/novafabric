#!/usr/bin/env python3
"""Build a signed air-gap bundle (ADR-0249).

Two modes, one signed format (``novafabric.export_blob.airgap``: a tar whose
members are inventoried in a DSSE-signed ``airgap-manifest.json``):

* **members** (slice 1): bundle exactly the files you name with ``--member``.
* **closure** (``--closure-wheel``): on a connected machine, bundle a built
  NovaFabric wheel together with a wheelhouse of every dependency pinned in
  ``uv.lock`` for the extras you choose, so an isolated host can install it
  with ``pip install --no-index``. The bundle then also carries:

  - ``wheels/``: the NovaFabric wheel and every dependency wheel. Binary
    wheels only (``--only-binary=:all:``); ``pip download --require-hashes``
    checks each download against the hash recorded in ``uv.lock``.
  - ``requirements.txt``: the hashed pins, including the NovaFabric wheel's own
    hash, for ``pip install --require-hashes``.
  - ``bundle-info.json``: machine-readable facts: NovaFabric version, extras,
    target Python/platform, source commit, ``uv.lock`` digest, tool versions.
    No host name, user name or path is recorded.
  - ``SHA256SUMS``: ``sha256sum -c`` format, for a check with coreutils alone.
  - ``verify_airgap_bundle.py``: the standard-library offline verifier.
  - ``INSTALL.txt``: the offline install commands.
  - ``charts/novafabric-<version>.tgz`` (with ``--helm-chart``): the Helm chart,
    as ``helm package`` wrote it. The builder reads its ``Chart.yaml`` without
    extracting anything and refuses a chart whose name is not ``novafabric`` or
    whose ``version`` or ``appVersion`` is not the wheel's version.
  - ``images/novafabric-<version>-linux-<arch>.tar`` (with ``--image-archive``):
    the container image, as ``docker save --platform`` wrote it. The builder reads
    its ``manifest.json`` and ``index.json`` without extracting anything and
    refuses an archive that does not hold exactly one image tagged
    ``<registry/>novafabric:<version>``, or whose two indexes disagree about it,
    or whose CPU architecture is not the one the wheelhouse targets: a bundle is
    for one architecture (build one per architecture).
  - ``site/`` (with ``--docs-site``): the docs site ``make site`` builds. The
    builder checks the copy it signs and refuses links, special files, unplain
    names, a missing entry page, and any HTML, SVG or CSS file with a remote
    URL where a browser would fetch it (scripts, fonts and images are not read).
  - ``advisories/osv-snapshot.json`` (with ``--advisory-snapshot``): the advisory
    snapshot ``scripts/build_advisory_snapshot.py`` wrote (ADR-0249 D4), for
    ``nova doctor --check-cves`` on the isolated host. The builder refuses a snapshot
    that is not valid or that does not record every pin of this closure at the
    pinned version; it never fetches advisories itself.

The bundle is always signed (ed25519, ``--signing-key``); a bundle that
cannot be verified offline defeats its purpose. The signing key is refused as
a member, so it can never travel with the bundle.

Requirements on the connected build machine: ``uv`` on PATH (for
``uv export``) and a Python with ``pip`` (``--pip-python``, default: the
interpreter running this script). By default the wheelhouse targets that
Python's version and platform; ``--python-version`` / ``--platform`` are passed
to ``pip download`` as-is (see docs/ops/air-gapped-install.md for the limits).
With ``--wheelhouse DIR`` (experimental) the dependency wheels come from that
directory only: ``uv export`` runs ``--offline``, pip consults no index and no
pip configuration, and each wheel must still match its ``uv.lock`` hash.

Usage:
    uv build --wheel
    uv run python scripts/build_airgap_bundle.py \\
        --out dist/novafabric-airgap-core.tar \\
        --signing-key ~/.novafabric/keys/airgap.pem \\
        --closure-wheel dist/novafabric-0.110.0-py3-none-any.whl \\
        --extras server,query --pip-python /usr/bin/python3.12 \\
        --helm-chart dist/novafabric-0.110.0.tgz \\
        --image-archive dist/novafabric-0.110.0-linux-amd64.tar \\
        --advisory-snapshot dist/osv-snapshot.json

    # slice-1 form, still supported:
    uv run python scripts/build_airgap_bundle.py \\
        --out dist/novafabric-airgap.tar \\
        --signing-key ~/.novafabric/keys/evidence.key \\
        --member wheels/novafabric.whl=dist/novafabric-0.100.1-py3-none-any.whl
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
from html.parser import HTMLParser
from importlib.metadata import version as pkg_version
from pathlib import Path
from typing import Any

from novafabric.export_blob.advisory_snapshot import (
    AdvisorySnapshot,
    AdvisorySnapshotError,
    exact_pins,
    load_snapshot,
    normalize_name,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
VERIFIER = Path(__file__).resolve().with_name("verify_airgap_bundle.py")

INFO_SCHEMA = "novafabric-airgap-bundle-info/0.1"
PROJECT_NAME = "novafabric"
WHEELS_DIR = "wheels"
REQUIREMENTS_NAME = "requirements.txt"
INFO_NAME = "bundle-info.json"
SUMS_NAME = "SHA256SUMS"
VERIFIER_NAME = "verify_airgap_bundle.py"
INSTALL_NAME = "INSTALL.txt"
CLOSURE_NAMES = frozenset({REQUIREMENTS_NAME, INFO_NAME, SUMS_NAME, VERIFIER_NAME, INSTALL_NAME})
CHARTS_DIR = "charts"
#: Largest ``Chart.yaml`` the builder reads out of a chart archive.
MAX_CHART_YAML_BYTES = 64 * 1024
IMAGES_DIR = "images"
#: Bounds on the one pass over a ``docker save`` archive (the server image is ~1.1 GiB).
MAX_IMAGE_MEMBERS = 100_000
MAX_IMAGE_BYTES = 16 * 1024**3
MAX_IMAGE_JSON_BYTES = 1024 * 1024
_OCI_MANIFEST_TYPES = frozenset(
    {
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    }
)
_BLOB = re.compile(r"blobs/sha256/([0-9a-f]{64})")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_NAME_KEYS = frozenset({"io.containerd.image.name", "org.opencontainers.image.ref.name"})
#: Docker's reference grammar (distribution/reference): an optional registry host[:port],
#: lowercase path components, then the repository name this release is published as.
_DOMAIN_PART = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?"
_DOMAIN = rf"(?:{_DOMAIN_PART}\.)*{_DOMAIN_PART}(?::[0-9]+)?"
_PATH_PART = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
SITE_DIR = "site"
MAX_SITE_FILES = 20_000
MAX_SITE_BYTES = 1024**3
SITE_ENTRY_PAGES = ("index.html", "docs/index.html")
_SITE_NAME = re.compile(r"[A-Za-z0-9._~+@-]+(?:/[A-Za-z0-9._~+@-]+)*")
_SITE_MARKUP = frozenset({".html", ".htm", ".xhtml", ".svg"})
# Schemes that never leave the machine. Every other scheme, and a scheme-less `//host`,
# is remote: on a page served over http://127.0.0.1, `https:host/x` resolves to another
# host too.
_LOCAL_SCHEMES = frozenset({"data", "javascript", "about", "blob"})
_SCHEME = re.compile(r"([a-z][a-z0-9+.-]*):", re.IGNORECASE)
# The values a CSS url(), image-set() or @import names, quoted or not.
# A lookahead, so `image-set(url(...))` is read at both openings.
_CSS_URL = re.compile(
    r"""(?=(?:url\(|image-set\(|@import)\s*(?:/\*.*?\*/\s*)*["']?([^"')(\s;,]*))""",
    re.IGNORECASE | re.DOTALL,
)
# A <link> with one of these rels only names another document; every other rel
# (stylesheet, icon, preload, preconnect, manifest, ...) makes the browser fetch.
_NAVIGATION_RELS = frozenset(
    {"alternate", "author", "bookmark", "canonical", "external", "help", "license", "me",
     "next", "nofollow", "noopener", "noreferrer", "prev", "search", "tag"}
)  # fmt: skip
_LOADING_ATTRS = frozenset({"src", "srcset", "poster", "data", "background", "imagesrcset"})
#: Bounds on the one pass over a chart archive (this chart packs ~40 files, ~200 KiB).
MAX_CHART_MEMBERS = 10_000
MAX_CHART_BYTES = 64 * 1024 * 1024
ADVISORIES_DIR = "advisories"
ADVISORY_MEMBER = f"{ADVISORIES_DIR}/osv-snapshot.json"
#: Uncovered pins named in a refusal; the rest are counted.
MAX_UNCOVERED_SHOWN = 10

_EXTRA = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
#: 64-bit Linux machine names (wheel tags, ``sysconfig``) → the architecture an image
#: names. Only architectures with no image variant: a 32-bit ARM image also carries a
#: variant (v6, v7) the wheel tag does not settle, so those, like any machine not
#: listed, count as unknown and an image is refused for them.
_MACHINES = {"x86_64": "amd64", "aarch64": "arm64", "ppc64le": "ppc64le", "s390x": "s390x"}
#: A Linux wheel platform tag: manylinux1/2010/2014, manylinux_X_Y, musllinux_X_Y, linux.
_LINUX_TAG = re.compile(
    r"(?:manylinux(?:1|2010|2014|_\d+_\d+)|musllinux_\d+_\d+|linux)_(" + "|".join(_MACHINES) + r")"
)


class ClosureError(Exception):
    """Assembling the dependency closure failed; the message says where."""


# ── pure helpers (unit-tested without network) ─────────────────────────────


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_wheel_filename(wheel: Path) -> tuple[str, str]:
    """``novafabric-0.110.0-py3-none-any.whl`` -> ("novafabric", "0.110.0")."""
    if wheel.suffix != ".whl":
        raise ClosureError(f"{wheel.name} is not a wheel (.whl)")
    parts = wheel.name[: -len(".whl")].split("-")
    if len(parts) not in (5, 6):
        raise ClosureError(f"{wheel.name} is not a valid wheel file name")
    return parts[0].lower().replace("_", "-"), parts[1]


def parse_extras(spec: str, declared: set[str]) -> list[str]:
    """``"server, serve"`` -> sorted unique names; unknown extras are refused."""
    extras = sorted({e.strip().lower() for e in spec.split(",") if e.strip()})
    for extra in extras:
        if not _EXTRA.match(extra):
            raise ClosureError(f"invalid extra name {extra!r}")
        if extra not in declared:
            raise ClosureError(
                f"unknown extra {extra!r}; pyproject.toml declares: {', '.join(sorted(declared))}"
            )
    return extras


def declared_extras(pyproject: Path) -> set[str]:
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return set(data.get("project", {}).get("optional-dependencies", {}))


def project_requirement(version: str, extras: list[str], wheel_sha256: str) -> str:
    """The hashed requirement line that pins the bundled NovaFabric wheel itself."""
    name = PROJECT_NAME + (f"[{','.join(extras)}]" if extras else "")
    return f"{name}=={version} \\\n    --hash=sha256:{wheel_sha256}\n"


def render_sha256sums(files: dict[str, Path]) -> str:
    """``sha256sum``-compatible lines, sorted by in-bundle path."""
    return "".join(f"{sha256_file(src)}  {arc}\n" for arc, src in sorted(files.items()))


def bundle_info(
    *,
    nova_version: str,
    wheel_name: str,
    extras: list[str],
    target: dict[str, Any],
    source_commit: str | None,
    source_dirty: bool | None,
    lock_sha256: str,
    tools: dict[str, str],
    wheel_count: int,
    chart: dict[str, str] | None = None,
    image: dict[str, str] | None = None,
    site: dict[str, Any] | None = None,
    advisories: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema": INFO_SCHEMA,
        "nova_version": nova_version,
        "wheel": wheel_name,
        "extras": extras,
        "target": target,
        "source": {
            "commit": source_commit,
            "dirty": source_dirty,
            "uv_lock_sha256": lock_sha256,
        },
        "tools": tools,
        "wheel_count": wheel_count,
        "requirements": REQUIREMENTS_NAME,
        "verifier": VERIFIER_NAME,
        "chart": chart,
        "image": image,
        "site": site,
        "advisories": advisories,
    }


def read_chart(chart: Path) -> dict[str, str]:
    """``name``, ``version`` and ``appVersion`` of a ``helm package`` archive.

    One bounded pass over the archive, nothing extracted. Helm reads a chart by
    dropping each member's top directory and cleaning the rest, so every member
    must sit under ``novafabric/`` and exactly one must clean to
    ``novafabric/Chart.yaml``: otherwise the file checked here could differ from
    the one Helm installs. That one is read as a regular file of at most
    :data:`MAX_CHART_YAML_BYTES`.
    """
    import posixpath
    import tarfile

    import yaml

    from novafabric import _bounded_yaml

    wanted = f"{PROJECT_NAME}/Chart.yaml"
    raw: bytes | None = None
    try:
        with tarfile.open(chart, "r:gz") as tar:
            count = total = 0
            for info in tar:
                count += 1
                total += max(info.size, 0)
                if count > MAX_CHART_MEMBERS or total > MAX_CHART_BYTES:
                    raise ClosureError(f"--helm-chart {chart.name}: the chart archive is too large")
                # Helm splits on "\\" when a name holds one, so "novafabric/x\\Chart.yaml"
                # would be its root Chart.yaml; and it rejects a name that is not
                # already clean ("./novafabric/...", "novafabric//..."). Refuse both.
                clean = posixpath.normpath(info.name)
                if "\\" in info.name or info.name.rstrip("/") != clean:
                    raise ClosureError(
                        f"--helm-chart {chart.name}: a member name is not a plain chart path"
                    )
                if clean.startswith("/") or clean.split("/")[0] != PROJECT_NAME:
                    raise ClosureError(
                        f"--helm-chart {chart.name}: a member is outside {PROJECT_NAME}/"
                    )
                if posixpath.basename(clean) != "Chart.yaml" or clean.count("/") != 1:
                    continue
                if raw is not None:
                    raise ClosureError(f"--helm-chart {chart.name}: more than one {wanted}")
                if not info.isfile():
                    raise ClosureError(f"--helm-chart {chart.name}: {wanted} is not a regular file")
                if info.size > MAX_CHART_YAML_BYTES:
                    raise ClosureError(f"--helm-chart {chart.name}: {wanted} is too large")
                handle = tar.extractfile(info)
                raw = handle.read(MAX_CHART_YAML_BYTES + 1) if handle else b""
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ClosureError(f"--helm-chart {chart}: not a readable chart archive ({exc})") from exc
    if raw is None:
        raise ClosureError(f"--helm-chart {chart.name} has no {wanted}")
    try:
        meta = _bounded_yaml.safe_load(raw.decode("utf-8"))
    except _bounded_yaml.YamlLimitError as exc:
        raise ClosureError(f"--helm-chart {chart.name}: {wanted}: {exc}") from exc
    except (UnicodeDecodeError, yaml.YAMLError, ValueError, RecursionError) as exc:
        # ValueError: PyYAML turns an integer of over 4300 digits into an error, not YAML.
        raise ClosureError(f"--helm-chart {chart.name}: {wanted} is not valid YAML") from exc
    if not isinstance(meta, dict):
        raise ClosureError(f"--helm-chart {chart.name}: {wanted} is not a mapping")
    out: dict[str, str] = {}
    for key in ("name", "version", "appVersion"):
        value = meta.get(key)
        # A string only: `version: 1.10` is the float 1.1, and an aliased structure
        # would expand without bound if it were turned into text.
        if not isinstance(value, str):
            raise ClosureError(
                f"--helm-chart {chart.name}: Chart.yaml {key} is missing or not a string"
            )
        out[key] = value
    return out


def check_chart(chart: Path, version: str) -> dict[str, str]:
    """Refuse a chart that is not this release's ``novafabric`` chart."""
    meta = read_chart(chart)
    for key, want in (("name", PROJECT_NAME), ("version", version), ("appVersion", version)):
        if meta[key] != want:
            shown = meta[key] if len(meta[key]) <= 64 else meta[key][:64] + "..."
            raise ClosureError(
                f"--helm-chart {chart.name}: Chart.yaml {key} is {shown!r}, expected {want!r}"
            )
    return meta


def _image_json(tar: Any, infos: dict[str, Any], name: str, archive: str) -> Any:
    """A small JSON member of the image archive; a blob must also hash to its name."""
    import hashlib

    info = infos.get(name)
    if info is None:
        raise ClosureError(f"--image-archive {archive} has no {name}")
    if not info.isfile():
        raise ClosureError(f"--image-archive {archive}: {name} is not a regular file")
    if info.size > MAX_IMAGE_JSON_BYTES:
        raise ClosureError(f"--image-archive {archive}: {name} is too large")
    handle = tar.extractfile(info)
    raw = handle.read(MAX_IMAGE_JSON_BYTES + 1) if handle else b""
    blob = _BLOB.fullmatch(name)
    if blob and hashlib.sha256(raw).hexdigest() != blob.group(1):
        raise ClosureError(f"--image-archive {archive}: {name} does not match its digest")
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ClosureError(f"--image-archive {archive}: {name} is not valid JSON") from exc


def _full_name(ref: str) -> str:
    """``novafabric:1.0`` -> ``docker.io/library/novafabric:1.0`` (Docker's own expansion).

    ``docker save`` writes the short name in ``manifest.json`` and the expanded one in the
    ``index.json`` annotation; this is how the two are compared.
    """
    first, sep, rest = ref.partition("/")
    is_domain = sep and (
        any(c in first for c in ".:") or first == "localhost" or first != first.lower()
    )
    domain, remainder = (first, rest) if is_domain else ("docker.io", ref)
    if domain == "index.docker.io":
        domain = "docker.io"
    if domain == "docker.io" and "/" not in remainder:
        remainder = "library/" + remainder
    return f"{domain}/{remainder}"


def _the_image_descriptor(index: Any, tag: str, shown: str) -> dict[str, str]:
    """The one named image manifest in ``index.json``.

    Besides it, only attestation manifests (an ``io.containerd.manifest.subject`` equal to
    the image's digest, and no name) may be listed: the containerd image store keeps
    them even with ``docker save --platform``. Any other entry, or a second name, is
    refused, since ``docker load`` would create an image for it.
    """
    descriptors = index.get("manifests") if isinstance(index, dict) else None
    if not (isinstance(descriptors, list) and all(isinstance(d, dict) for d in descriptors)):
        raise ClosureError(f"--image-archive {shown}: index.json lists no manifests")
    named: list[dict[str, Any]] = []
    attestations: list[dict[str, Any]] = []
    for d in descriptors:
        notes = d.get("annotations") or {}
        if not isinstance(notes, dict):
            raise ClosureError(f"--image-archive {shown}: index.json annotations are malformed")
        if _NAME_KEYS & notes.keys():
            named.append(d)
        elif "io.containerd.manifest.subject" in notes:
            attestations.append(d)
        else:
            named.append(d)  # an unnamed image is still an image: counted, so refused below
    if len(named) != 1:
        raise ClosureError(
            f"--image-archive {shown}: index.json must name exactly one image "
            "(save one platform: docker save --platform)"
        )
    desc = named[0]
    notes = desc.get("annotations") or {}
    if desc.get("mediaType") not in _OCI_MANIFEST_TYPES:
        raise ClosureError(
            f"--image-archive {shown}: index.json does not point at one image manifest "
            "(save one platform: docker save --platform)"
        )
    digest = desc.get("digest")
    if not (isinstance(digest, str) and _DIGEST.fullmatch(digest)):
        raise ClosureError(f"--image-archive {shown}: index.json has no sha256 digest")
    full = notes.get("io.containerd.image.name")
    if full != _full_name(tag):
        raise ClosureError(f"--image-archive {shown}: index.json names another image")
    ref_name = notes.get("org.opencontainers.image.ref.name")
    if ref_name is not None and ref_name not in (tag.rpartition(":")[2], tag, full):
        raise ClosureError(f"--image-archive {shown}: index.json names another image")
    for a in attestations:
        if a["annotations"]["io.containerd.manifest.subject"] != digest:
            raise ClosureError(
                f"--image-archive {shown}: index.json lists a manifest for another image"
            )
    return {"digest": digest}


def read_image(archive: Path) -> dict[str, str]:
    """The tag, config digest and platform of a single-platform ``docker save`` archive.

    One bounded pass indexes the archive; nothing is extracted. Depending on its image
    store, Docker loads what ``manifest.json`` names or what ``index.json`` names, so
    both must describe the same single image: one tag, one image manifest, the same
    config and layers. Every blob read hashes to its own digest.
    """
    import posixpath
    import tarfile

    shown = archive.name
    infos: dict[str, Any] = {}
    try:
        # Before tarfile reads a single header: a header itself can be arbitrarily large.
        if archive.stat().st_size > MAX_IMAGE_BYTES:
            raise ClosureError(f"--image-archive {shown}: the archive is too large")
        with tarfile.open(archive, "r:") as tar:
            count = total = 0
            for info in tar:
                count += 1
                total += max(info.size, 0)
                if count > MAX_IMAGE_MEMBERS or total > MAX_IMAGE_BYTES:
                    raise ClosureError(f"--image-archive {shown}: the archive is too large")
                name = info.name.rstrip("/")
                clean = posixpath.normpath(name)
                if "\\" in name or name != clean or clean.startswith(("/", "../")) or clean == "..":
                    raise ClosureError(
                        f"--image-archive {shown}: a member name is not a plain path"
                    )
                if name in infos:
                    raise ClosureError(f"--image-archive {shown}: more than one {name}")
                infos[name] = info
            manifest = _image_json(tar, infos, "manifest.json", shown)
            if not (
                isinstance(manifest, list) and len(manifest) == 1 and isinstance(manifest[0], dict)
            ):
                raise ClosureError(
                    f"--image-archive {shown}: manifest.json must list exactly one image"
                )
            entry = manifest[0]
            tags = entry.get("RepoTags")
            if not (isinstance(tags, list) and len(tags) == 1 and isinstance(tags[0], str)):
                raise ClosureError(f"--image-archive {shown}: the image must carry exactly one tag")
            tag = tags[0]
            config_path = entry.get("Config")
            config_blob = _BLOB.fullmatch(config_path) if isinstance(config_path, str) else None
            if config_blob is None:
                raise ClosureError(f"--image-archive {shown}: manifest.json Config is not a blob")
            layers = entry.get("Layers")
            if not (isinstance(layers, list) and all(isinstance(x, str) for x in layers)):
                raise ClosureError(f"--image-archive {shown}: manifest.json Layers is not a list")

            index = _image_json(tar, infos, "index.json", shown)
            desc = _the_image_descriptor(index, tag, shown)
            digest = desc["digest"]
            image_manifest = _image_json(tar, infos, "blobs/sha256/" + digest[7:], shown)
            config_desc = image_manifest.get("config") if isinstance(image_manifest, dict) else None
            layer_descs = image_manifest.get("layers") if isinstance(image_manifest, dict) else None
            if not (isinstance(config_desc, dict) and isinstance(layer_descs, list)):
                raise ClosureError(f"--image-archive {shown}: the image manifest is malformed")
            if config_desc.get("digest") != "sha256:" + config_blob.group(1):
                raise ClosureError(
                    f"--image-archive {shown}: index.json and manifest.json name different configs"
                )
            index_layers = []
            for d in layer_descs:
                layer_digest = d.get("digest") if isinstance(d, dict) else None
                if not (isinstance(layer_digest, str) and _DIGEST.fullmatch(layer_digest)):
                    raise ClosureError(f"--image-archive {shown}: a layer has no sha256 digest")
                index_layers.append("blobs/sha256/" + layer_digest[7:])
            if index_layers != layers:
                raise ClosureError(
                    f"--image-archive {shown}: index.json and manifest.json name different layers"
                )
            config = _image_json(tar, infos, config_blob.group(0), shown)
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise ClosureError(
            f"--image-archive {archive}: not a readable docker save archive ({exc})"
        ) from exc
    if not isinstance(config, dict):
        raise ClosureError(f"--image-archive {shown}: the image config is not an object")
    os_name, arch = config.get("os"), config.get("architecture")
    if not (
        isinstance(os_name, str) and isinstance(arch, str) and re.fullmatch(r"[a-z0-9]{1,16}", arch)
    ):
        raise ClosureError(f"--image-archive {shown}: the image config has no os/architecture")
    return {
        "tag": tag,
        "config_digest": "sha256:" + config_blob.group(1),
        "manifest_digest": digest,
        "os": os_name,
        "architecture": arch,
    }


def check_image(archive: Path, version: str) -> dict[str, str]:
    """Refuse an image that is not this release's Linux ``novafabric`` image."""
    meta = read_image(archive)
    pattern = rf"(?:{_DOMAIN}/)?(?:{_PATH_PART}/)*{PROJECT_NAME}:{re.escape(version)}"
    if not re.fullmatch(pattern, meta["tag"]):
        shown = meta["tag"] if len(meta["tag"]) <= 96 else meta["tag"][:96] + "..."
        raise ClosureError(
            f"--image-archive {archive.name}: the image tag is {shown!r}, "
            f"expected [<registry>/<path>/]{PROJECT_NAME}:{version}"
        )
    if meta["os"] != "linux":
        raise ClosureError(
            f"--image-archive {archive.name}: the image is for {meta['os'][:32]!r}, "
            "expected 'linux'"
        )
    return meta


def _is_remote(url: str) -> bool:
    """Whether a browser would fetch *url* from another host (WHATWG URL parsing).

    Leading and trailing C0 controls and spaces are stripped, tabs and newlines
    anywhere are dropped, and a backslash counts as a slash, as browsers do.
    """
    url = url.strip("".join(map(chr, range(0x21))))
    url = re.sub(r"[\t\n\r]", "", url).replace("\\", "/")
    if url.startswith("//"):
        return True
    scheme = _SCHEME.match(url)
    return scheme is not None and scheme.group(1).lower() not in _LOCAL_SCHEMES


def _css_loads(css: str) -> bool:
    return any(_is_remote(m.group(1)) for m in _CSS_URL.finditer(css))


class _NetworkLoads(HTMLParser):
    """Collect what an HTML or SVG page would fetch from another host when opened."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.loads: list[str] = []
        self._in_style = False

    def _url(self, tag: str, attr: str, value: str) -> None:
        candidates = value.split(",") if attr.endswith("srcset") else [value]
        for candidate in candidates:  # a trailing `2x` or `640w` descriptor cannot matter
            if _is_remote(candidate):
                self.loads.append(f"<{tag} {attr}={candidate.strip()!r}>")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values: dict[str, str] = {}
        for key, value in attrs:  # a browser keeps the first of a repeated attribute
            values.setdefault(key.lower(), value or "")
        if tag == "style":
            self._in_style = True
        for attr, value in values.items():
            if attr in _LOADING_ATTRS:
                self._url(tag, attr, value)
            elif attr == "style" and _css_loads(value):
                self.loads.append(f"<{tag} style=...> loads a remote url()")
            elif attr == "srcdoc":
                inner = _NetworkLoads()
                inner.feed(value)
                inner.close()
                self.loads.extend(f"<{tag} srcdoc>: {load}" for load in inner.loads)
        href = values.get("href", values.get("xlink:href"))
        if href is None:
            return
        rels = set(values.get("rel", "").lower().split())
        if (
            tag == "base"
            or (tag == "link" and not rels <= _NAVIGATION_RELS)
            or (tag in {"image", "use", "feimage", "script"})
        ):
            attr = "href" if "href" in values else "xlink:href"
            self._url(tag, attr, href)

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag: str) -> None:
        if tag == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style and _css_loads(data):
            self.loads.append("<style> loads a remote url() or @import")


def _network_loads(rel: str, data: bytes) -> list[str]:
    suffix = Path(rel).suffix.lower()
    if suffix != ".css" and suffix not in _SITE_MARKUP:
        return []  # images, fonts and scripts are not analysed: see the docs
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return ["a UTF-16 file, which this check cannot read"]
    text = data.decode("utf-8", errors="replace")
    if suffix == ".css":
        return ["a remote url(), image-set() or @import"] if _css_loads(text) else []
    parser = _NetworkLoads()
    parser.feed(text)
    parser.close()
    return parser.loads


def stage_site(site: Path, staging: Path) -> dict[str, Any]:
    """Copy the built docs site into *staging*/site and check the copy.

    Only regular files and directories, never followed links; plain relative
    names; at most :data:`MAX_SITE_FILES` files and :data:`MAX_SITE_BYTES` bytes;
    both entry pages present; and no HTML, SVG or CSS file with a remote URL in
    a place a browser fetches from. It is a scan, not a browser: scripts, fonts
    and images are not read, and CSS escapes are not decoded. The checks run on
    the staged copy, which is what is signed, so the source changing mid-build
    cannot slip past them.
    """
    if site.is_symlink() or not site.is_dir():
        raise ClosureError(f"--docs-site {site} is not a directory")
    target = staging / SITE_DIR
    files: list[str] = []
    total = 0
    for top, dirs, names in os.walk(site, followlinks=False):
        dirs.sort()
        rel_top = Path(top).relative_to(site).as_posix()
        for name in [*dirs, *sorted(names)]:
            rel = name if rel_top == "." else f"{rel_top}/{name}"
            if not _SITE_NAME.fullmatch(rel):
                raise ClosureError(f"--docs-site: {rel!r} is not a plain path")
            mode = os.lstat(Path(top) / name).st_mode
            if name in dirs:
                if not stat.S_ISDIR(mode):
                    raise ClosureError(f"--docs-site: {rel}: not a regular file or directory")
                continue
            if not stat.S_ISREG(mode):
                raise ClosureError(f"--docs-site: {rel}: not a regular file or directory")
            if len(files) >= MAX_SITE_FILES:
                raise ClosureError(f"--docs-site has more than {MAX_SITE_FILES} files")
            try:
                # O_NONBLOCK: a FIFO swapped in after the lstat cannot hang the open.
                fd = os.open(Path(top) / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as src:
                    if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
                        raise ClosureError(f"--docs-site: {rel}: not a regular file or directory")
                    data = src.read(MAX_SITE_BYTES - total + 1)
            except OSError as exc:
                raise ClosureError(f"--docs-site: cannot read {rel}: {exc}") from exc
            total += len(data)
            if total > MAX_SITE_BYTES:
                raise ClosureError(f"--docs-site has more than {MAX_SITE_BYTES} bytes")
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            files.append(rel)
    present = set(files)
    for entry in SITE_ENTRY_PAGES:
        if entry not in present:
            raise ClosureError(f"--docs-site has no {entry}")
    for rel in files:
        loads = _network_loads(rel, (target / rel).read_bytes())
        if loads:
            raise ClosureError(f"--docs-site: {rel} loads from the network: {loads[0]}")
    return {
        "prefix": f"{SITE_DIR}/",
        "index": f"{SITE_DIR}/{SITE_ENTRY_PAGES[1]}",
        "files": len(files),
        "bytes": total,
        "names": files,
    }


def uncovered_message(missing: list[tuple[str, str]]) -> str:
    """Why a snapshot is refused: the closure pins it does not record."""
    shown = ", ".join(f"{n}=={v}" for n, v in missing[:MAX_UNCOVERED_SHOWN])
    more = len(missing) - MAX_UNCOVERED_SHOWN
    noun = "package" if len(missing) == 1 else "packages"
    return (
        f"--advisory-snapshot does not cover {len(missing)} pinned {noun} of this closure: "
        f"{shown}{f', and {more} more' if more > 0 else ''}. Build it from the same "
        "`uv export` as the builder (docs/ops/air-gapped-install.md, section 8.1)"
    )


def read_snapshot(path: Path) -> AdvisorySnapshot:
    try:
        return load_snapshot(path)
    except AdvisorySnapshotError as exc:
        raise ClosureError(f"--advisory-snapshot {path}: {exc}") from None


def snapshot_coverage(snapshot: AdvisorySnapshot, deps: str) -> dict[str, int]:
    """Counts for bundle-info; raises if a closure pin is not in the snapshot."""
    try:
        pins = exact_pins(deps)
    except AdvisorySnapshotError as exc:
        raise ClosureError(f"cannot read the closure's pins: {exc}") from None
    recorded = {(normalize_name(p.name), p.version): p.advisories for p in snapshot.packages}
    missing = [pin for pin in pins if pin not in recorded]
    if missing:
        raise ClosureError(uncovered_message(missing))
    ids = {a.id for pin in pins for a in recorded[pin]}
    return {
        "packages": len(snapshot.packages),
        "closure_pins": len(pins),
        "affected_pins": sum(1 for pin in pins if recorded[pin]),
        "advisories": len(ids),
    }


def install_text(
    extras: list[str],
    chart_member: str | None = None,
    image: dict[str, str] | None = None,
    site: dict[str, Any] | None = None,
    advisories: dict[str, Any] | None = None,
) -> str:
    target = PROJECT_NAME + (f"[{','.join(extras)}]" if extras else "")
    image_step = ""
    if image is not None:
        image_step = (
            "\n4. Container image: load it from the extracted bundle, then push it to\n"
            "   a registry your hosts or cluster can reach:\n\n"
            f"   docker load -i ./nova-airgap/{image['member']}\n"
            f"   docker tag {image['tag']} <your-registry>/{PROJECT_NAME}:{image['version']}\n"
            f"   docker push <your-registry>/{PROJECT_NAME}:{image['version']}\n"
        )
    chart_step = ""
    if chart_member is not None:
        step = "5" if image is not None else "4"
        mirror = (
            "   Push the NovaFabric image (step 4) and mirror the Postgres image the\n"
            "   chart pins (keep its digest) to that registry,"
            if image is not None
            else "   No container image is in this bundle. Mirror the NovaFabric image\n"
            "   and the Postgres image the chart pins (keep its digest) into a\n"
            "   registry the cluster can reach,"
        )
        chart_step = (
            f"\n{step}. Kubernetes:\n" + mirror + " then install the chart from the\n"
            "   extracted bundle (see the chart README for an external database\n"
            "   instead of the bundled one):\n\n"
            "   helm install nova ./nova-airgap/" + chart_member + " \\\n"
            "       --set image.repository=<your-registry>/novafabric \\\n"
            "       --set postgres.image=<your-registry>/postgres:16-alpine@sha256:<digest> \\\n"
            "       --set postgres.auth.password=<password>\n\n"
            "   (postgres.auth.existingSecret keeps the password out of the Helm\n"
            "   release record.)\n"
        )
    site_step = ""
    if site is not None:
        step = str(4 + (image is not None) + (chart_member is not None))
        site_step = (
            f"\n{step}. Documentation for this release, readable with no network. The\n"
            "   pages link from the site root, so serve them rather than opening\n"
            "   the files directly:\n\n"
            "   python3 -m http.server --bind 127.0.0.1 --directory "
            f"./nova-airgap/{SITE_DIR} 8000\n\n"
            "   then open http://127.0.0.1:8000/docs/ (links to other sites need a\n"
            "   network).\n"
        )
    advisories_step = ""
    if advisories is not None:
        step = str(4 + (image is not None) + (chart_member is not None) + (site is not None))
        as_of = str(advisories["snapshot_at"])[:10]
        advisories_step = (
            f"\n{step}. Known advisories for the installed packages, as of {as_of}, the date\n"
            "   this bundle's snapshot was taken. Nothing is fetched, so an advisory\n"
            "   published later is never shown; a newer bundle brings a newer snapshot:\n\n"
            "   ./nova-venv/bin/nova doctor --check-cves \\\n"
            f"       --advisory-snapshot ./nova-airgap/{advisories['member']}\n\n"
            "   Expect a WARN that novafabric itself and pip are not covered: they\n"
            "   are not part of the dependency closure the snapshot records.\n"
        )
    return (
        f"NovaFabric air-gap bundle ({target})\n\n"
        "1. Verify with the public key and verify_airgap_bundle.py you received\n"
        "   out of band, not from this bundle (a substituted bundle carries its\n"
        "   own verifier and key), extracting only verified bytes:\n\n"
        "   python3 <trusted>/verify_airgap_bundle.py --bundle <bundle>.tar \\\n"
        "       --public-key <trusted>.pub.pem --extract-to ./nova-airgap\n\n"
        "   Compare the \"public key SHA-256\" it prints with the fingerprint you got\n"
        "   from the sender over another channel. If they differ, do not install.\n\n"
        "2. Install with the index disabled and every hash enforced:\n\n"
        "   python3 -m venv ./nova-venv\n"
        "   ./nova-venv/bin/python -m pip install --no-index \\\n"
        "       --find-links ./nova-airgap/wheels --require-hashes \\\n"
        "       -r ./nova-airgap/requirements.txt\n\n"
        "3. Check: ./nova-venv/bin/nova --version\n\n"
        "bundle-info.json records the Python version and platform this bundle\n"
        "was built for; install on a matching host.\n"
        + image_step
        + chart_step
        + site_step
        + advisories_step
    )


# ── steps that run tools ───────────────────────────────────────────────────


def _run(cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    try:
        done = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    except FileNotFoundError as exc:
        raise ClosureError(f"cannot run {cmd[0]}: {exc}") from exc
    if done.returncode != 0:
        tail = (done.stderr or done.stdout).strip()[-2000:]
        raise ClosureError(f"{' '.join(cmd[:3])} … failed (exit {done.returncode}):\n{tail}")
    return done.stdout


def export_requirements(
    project_dir: Path, extras: list[str], uv: str, *, offline: bool = False
) -> str:
    """Hashed pins for the dependency closure, straight from ``uv.lock``.

    ``--locked`` refuses a lock that no longer matches pyproject.toml, so the
    bundle can never silently ship a stale closure.
    """
    cmd = [
        uv, "export", "--locked", "--no-dev", "--no-emit-project",
        "--format", "requirements-txt", "--no-header", "--quiet",
    ]  # fmt: skip
    if offline:
        cmd.append("--offline")
    for extra in extras:
        cmd += ["--extra", extra]
    text = _run(cmd, cwd=project_dir)
    if "--hash=sha256:" not in text:
        raise ClosureError("uv export produced no hashes; refusing an unhashed closure")
    return text


def target_architecture(
    platform_tags: list[str], build_host_platform: str, pointer_bits: int
) -> str | None:
    """The CPU architecture the wheelhouse is for, as an image names it, or None.

    From the ``--platform`` wheel tags when any are given (each must be a Linux tag,
    and all must name one machine), else from the build host Python's ``sysconfig``
    platform. That names the kernel's machine, so a 32-bit interpreter on a 64-bit
    kernel (pip then picks i686 or armv7l wheels) counts as unknown. None when the
    target is not one 64-bit Linux machine this table knows.
    """
    if platform_tags:
        found = [m.group(1) for t in platform_tags if (m := _LINUX_TAG.fullmatch(t))]
        if len(found) != len(platform_tags) or len(set(found)) != 1:
            return None
        return _MACHINES[found[0]]
    os_name, _, machine = build_host_platform.partition("-")
    if os_name != "linux" or pointer_bits != 64:
        return None
    return _MACHINES.get(machine)


def check_image_architecture(archive: Path, image_arch: str, target: dict[str, Any]) -> None:
    """Refuse an image that cannot run where the bundled wheels install."""
    tags = target["platform_tags"]
    source = (
        "--platform " + " ".join(tags) if tags else f"build host {target['build_host_platform']}"
    )
    if target["architecture"] is None:
        raise ClosureError(
            f"--image-archive {archive.name}: cannot tell which CPU architecture the wheels "
            f"target ({source}). An image can be bundled for 64-bit Linux wheels of one "
            "architecture (x86_64, aarch64, ppc64le, s390x); pass --platform tags for one, "
            "such as manylinux_2_28_x86_64 or manylinux_2_28_aarch64"
        )
    if image_arch != target["architecture"]:
        raise ClosureError(
            f"--image-archive {archive.name}: the image is for linux/{image_arch[:32]}, but the "
            f"wheels target {target['architecture']} ({source}). A bundle is for one "
            "architecture: build one per architecture"
        )


def describe_target(
    pip_python: str, python_version: str | None, platforms: list[str]
) -> dict[str, Any]:
    probe = (
        "import json, struct, sys, sysconfig; print(json.dumps({"
        "'python_version': '%d.%d' % sys.version_info[:2], "
        "'platform': sysconfig.get_platform(), "
        "'implementation': sys.implementation.name, "
        "'pointer_bits': struct.calcsize('P') * 8}))"
    )
    host = json.loads(_run([pip_python, "-c", probe]))
    return {
        "python_version": python_version or host["python_version"],
        # wheel platform tags handed to pip download; [] = the build host's own tags
        "platform_tags": list(platforms),
        "build_host_platform": host["platform"],
        "implementation": host["implementation"],
        "built_for_build_host": python_version is None and not platforms,
        # as an image names it (amd64, arm64, ...); None when it cannot be told
        "architecture": target_architecture(
            list(platforms), host["platform"], host["pointer_bits"]
        ),
    }


def download_wheels(
    pip_cmd: list[str],
    requirements: Path,
    dest: Path,
    python_version: str | None,
    platforms: list[str],
    wheelhouse: Path | None = None,
) -> list[Path]:
    """``pip download`` every pinned dependency as a wheel, hash-checked.

    With *wheelhouse*, pip reads that directory and nothing else.
    """
    cmd = [
        *pip_cmd, "download", "--disable-pip-version-check",
        "--only-binary=:all:", "--require-hashes", "--no-deps",
        "--dest", str(dest), "-r", str(requirements),
    ]  # fmt: skip
    if python_version:
        cmd += ["--python-version", python_version]
    for platform in platforms:
        cmd += ["--platform", platform]
    env = None
    if wheelhouse is not None:
        # --no-index alone is not enough: a find-links URL from PIP_* variables
        # or a pip.conf would still be read. --isolated drops the variables and
        # the user file; PIP_CONFIG_FILE=devnull drops every configuration file.
        cmd += ["--isolated", "--no-index", "--find-links", str(wheelhouse.resolve())]
        env = {**os.environ, "PIP_CONFIG_FILE": os.devnull}
    _run(cmd, env=env)
    files = sorted(p for p in dest.iterdir())
    stray = [p.name for p in files if p.suffix != ".whl" or not p.is_file()]
    if stray:
        raise ClosureError(f"pip download left non-wheel files: {', '.join(stray)}")
    return files


def _git(project_dir: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(project_dir), *args], capture_output=True, text=True, check=False
        )
    except FileNotFoundError:
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def build_closure(
    *,
    wheel: Path,
    extras_spec: str,
    project_dir: Path,
    pip_python: str,
    python_version: str | None,
    platforms: list[str],
    staging: Path,
    uv: str = "uv",
    helm_chart: Path | None = None,
    image_archive: Path | None = None,
    docs_site: Path | None = None,
    advisory_snapshot: Path | None = None,
    wheelhouse: Path | None = None,
) -> tuple[dict[str, Path], str]:
    """Assemble the closure in *staging*; return ({arcname: file}, nova_version)."""
    name, version = parse_wheel_filename(wheel)
    if name != PROJECT_NAME:
        raise ClosureError(f"--closure-wheel must be a {PROJECT_NAME} wheel, got {wheel.name}")
    if not wheel.is_file():
        raise ClosureError(f"--closure-wheel {wheel} is not a file")
    if wheelhouse is not None and not wheelhouse.is_dir():
        raise ClosureError(f"--wheelhouse {wheelhouse} is not a directory")
    # Checked first: a chart from another release fails before any download.
    chart_meta = None if helm_chart is None else check_chart(helm_chart, version)
    image_meta = None if image_archive is None else check_image(image_archive, version)
    snapshot = None if advisory_snapshot is None else read_snapshot(advisory_snapshot)
    staged_site = None if docs_site is None else stage_site(docs_site, staging)
    extras = parse_extras(extras_spec, declared_extras(project_dir / "pyproject.toml"))
    pip_cmd = [pip_python, "-m", "pip"]
    try:
        pip_version = _run([*pip_cmd, "--version"]).split()[1]
    except (ClosureError, IndexError) as exc:
        raise ClosureError(
            f"no usable pip for {pip_python}; pass --pip-python <a python with pip>"
        ) from exc
    uv_version = _run([uv, "--version"]).strip()
    # Before any download: an image for another architecture than the wheels is refused.
    target = describe_target(pip_python, python_version, platforms)
    if image_meta is not None and image_archive is not None:
        check_image_architecture(image_archive, image_meta["architecture"], target)

    deps = export_requirements(project_dir, extras, uv, offline=wheelhouse is not None)
    # Before any download: a snapshot that misses a pin would fail after the slow part.
    coverage = None if snapshot is None else snapshot_coverage(snapshot, deps)
    deps_file = staging / "deps.txt"  # input to pip only; not a bundle member
    deps_file.write_text(deps, encoding="utf-8")
    wheels_dir = staging / WHEELS_DIR
    wheels_dir.mkdir()
    dep_wheels = download_wheels(
        pip_cmd, deps_file, wheels_dir, python_version, platforms, wheelhouse
    )
    bundled_wheel = wheels_dir / wheel.name
    if bundled_wheel.exists():
        raise ClosureError(f"{wheel.name} was also downloaded as a dependency")
    shutil.copy2(wheel, bundled_wheel)
    wheel_sha = sha256_file(bundled_wheel)

    requirements = staging / REQUIREMENTS_NAME
    requirements.write_text(
        deps.rstrip("\n") + "\n" + project_requirement(version, extras, wheel_sha),
        encoding="utf-8",
    )
    chart_member: str | None = None
    chart_info: dict[str, str] | None = None
    bundled_chart: Path | None = None
    if helm_chart is not None and chart_meta is not None:
        chart_member = f"{CHARTS_DIR}/{PROJECT_NAME}-{version}.tgz"
        bundled_chart = staging / chart_member
        bundled_chart.parent.mkdir()
        shutil.copy2(helm_chart, bundled_chart)  # the bytes checked above, signed below
        if read_chart(bundled_chart) != chart_meta:
            raise ClosureError(f"--helm-chart {helm_chart} changed while it was being bundled")
        chart_info = {
            "member": chart_member,
            "name": chart_meta["name"],
            "version": chart_meta["version"],
            "app_version": chart_meta["appVersion"],
            "sha256": sha256_file(bundled_chart),
        }
    image_info: dict[str, str] | None = None
    bundled_image: Path | None = None
    if image_archive is not None and image_meta is not None:
        platform = f"{image_meta['os']}-{image_meta['architecture']}"
        image_member = f"{IMAGES_DIR}/{PROJECT_NAME}-{version}-{platform}.tar"
        bundled_image = staging / image_member
        bundled_image.parent.mkdir()
        shutil.copy2(image_archive, bundled_image)  # the bytes checked above, signed below
        if read_image(bundled_image) != image_meta:
            raise ClosureError(
                f"--image-archive {image_archive} changed while it was being bundled"
            )
        image_info = {
            "member": image_member,
            "tag": image_meta["tag"],
            "version": version,
            "config_digest": image_meta["config_digest"],
            "manifest_digest": image_meta["manifest_digest"],
            "os": image_meta["os"],
            "architecture": image_meta["architecture"],
            "sha256": sha256_file(bundled_image),
        }
    advisories_info: dict[str, Any] | None = None
    if advisory_snapshot is not None and snapshot is not None and coverage is not None:
        bundled_snapshot = staging / ADVISORY_MEMBER
        bundled_snapshot.parent.mkdir()
        shutil.copy2(advisory_snapshot, bundled_snapshot)  # the bytes checked above, signed below
        if read_snapshot(bundled_snapshot) != snapshot:
            raise ClosureError(
                f"--advisory-snapshot {advisory_snapshot} changed while it was being bundled"
            )
        advisories_info = {
            "member": ADVISORY_MEMBER,
            "schema": snapshot.schema_id,
            "source": snapshot.source,
            # In UTC, as `nova doctor` prints it, so every surface names the same day.
            "snapshot_at": snapshot.snapshot_at.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            **coverage,
            "sha256": sha256_file(bundled_snapshot),
        }
    commit = _git(project_dir, "rev-parse", "HEAD")
    status = _git(project_dir, "status", "--porcelain", "--untracked-files=no")
    info = bundle_info(
        nova_version=version,
        wheel_name=wheel.name,
        extras=extras,
        target=target,
        source_commit=commit,
        source_dirty=None if status is None else bool(status),
        lock_sha256=sha256_file(project_dir / "uv.lock"),
        tools={"uv": uv_version, "pip": pip_version},
        wheel_count=len(dep_wheels) + 1,
        chart=chart_info,
        image=image_info,
        site=None
        if staged_site is None
        else {k: v for k, v in staged_site.items() if k != "names"},
        advisories=advisories_info,
    )
    (staging / INFO_NAME).write_text(json.dumps(info, indent=2, sort_keys=True) + "\n")
    (staging / INSTALL_NAME).write_text(
        install_text(extras, chart_member, image_info, staged_site, advisories_info),
        encoding="utf-8",
    )
    shutil.copy2(VERIFIER, staging / VERIFIER_NAME)

    members: dict[str, Path] = {f"{WHEELS_DIR}/{p.name}": p for p in sorted(wheels_dir.iterdir())}
    if chart_member is not None and bundled_chart is not None:
        members[chart_member] = bundled_chart
    if image_info is not None and bundled_image is not None:
        members[image_info["member"]] = bundled_image
    for rel in [] if staged_site is None else staged_site["names"]:
        members[f"{SITE_DIR}/{rel}"] = staging / SITE_DIR / rel
    if advisories_info is not None:
        members[ADVISORY_MEMBER] = staging / ADVISORY_MEMBER
    for arc in (REQUIREMENTS_NAME, INFO_NAME, INSTALL_NAME, VERIFIER_NAME):
        members[arc] = staging / arc
    sums = staging / SUMS_NAME
    sums.write_text(render_sha256sums(members), encoding="utf-8")
    members[SUMS_NAME] = sums
    return members, version


def _created_at() -> float | None:
    """Honour SOURCE_DATE_EPOCH (reproducible-builds.org) when it is set."""
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    if raw is None:
        return None
    try:
        return float(int(raw))
    except ValueError:
        raise ClosureError(f"SOURCE_DATE_EPOCH={raw!r} is not an integer") from None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--signing-key", required=True, type=Path)
    parser.add_argument(
        "--member",
        action="append",
        default=[],
        metavar="ARCNAME=SRC",
        help="repeatable: in-bundle path = source file",
    )
    closure = parser.add_argument_group("closure mode (wheel + pinned dependency wheelhouse)")
    closure.add_argument("--closure-wheel", type=Path, help="the built novafabric wheel")
    closure.add_argument("--extras", default="", help="comma-separated extras (default: core)")
    closure.add_argument(
        "--pip-python",
        default=sys.executable,
        help="python whose pip downloads the wheels (default: this interpreter)",
    )
    closure.add_argument("--python-version", help="passed to pip download (e.g. 3.12)")
    closure.add_argument(
        "--platform",
        action="append",
        default=[],
        help="repeatable, passed to pip download (e.g. manylinux_2_28_x86_64)",
    )
    closure.add_argument("--project-dir", type=Path, default=REPO_ROOT)
    closure.add_argument(
        "--wheelhouse",
        type=Path,
        help="(experimental) take the dependency wheels from this local directory instead "
        "of a package index; each must match its uv.lock hash",
    )
    closure.add_argument(
        "--helm-chart",
        type=Path,
        help="the chart archive `helm package` wrote for this release (bundled under charts/)",
    )
    closure.add_argument(
        "--image-archive",
        type=Path,
        help="a single-platform `docker save --platform` tar of this release's image "
        "(bundled under images/)",
    )
    closure.add_argument(
        "--docs-site",
        type=Path,
        help="the built docs site (`make site` writes ui/dashboard/dist), bundled under site/; "
        "refused if a page loads anything from another host",
    )
    closure.add_argument(
        "--advisory-snapshot",
        type=Path,
        help="the advisory snapshot scripts/build_advisory_snapshot.py wrote for this "
        "closure, bundled under advisories/; refused unless it records every pin",
    )
    args = parser.parse_args(argv)

    members: dict[str, Path] = {}
    for spec in args.member:
        arcname, sep, src = spec.partition("=")
        if not sep or not arcname or not src:
            parser.error(f"--member must be ARCNAME=SRC, got {spec!r}")
        members[arcname] = Path(src)
    closure_only = (args.extras, args.python_version, args.platform)
    if args.closure_wheel is None and any(closure_only):
        parser.error("--extras/--python-version/--platform need --closure-wheel")
    if args.closure_wheel is None and args.helm_chart is not None:
        parser.error("--helm-chart needs --closure-wheel")
    if args.closure_wheel is None and args.image_archive is not None:
        parser.error("--image-archive needs --closure-wheel")
    if args.closure_wheel is None and args.docs_site is not None:
        parser.error("--docs-site needs --closure-wheel")
    if args.closure_wheel is None and args.advisory_snapshot is not None:
        parser.error("--advisory-snapshot needs --closure-wheel")
    if args.closure_wheel is None and args.wheelhouse is not None:
        parser.error("--wheelhouse needs --closure-wheel")

    from novafabric.export_blob.airgap import AirgapBundleError, build_bundle

    with tempfile.TemporaryDirectory(prefix="nova-airgap-build-") as tmp:
        try:
            nova_version = pkg_version("novafabric")
            if args.closure_wheel is not None:
                clash = sorted(
                    a
                    for a in members
                    if a in CLOSURE_NAMES
                    or a.startswith(
                        (
                            f"{WHEELS_DIR}/",
                            f"{CHARTS_DIR}/",
                            f"{IMAGES_DIR}/",
                            f"{SITE_DIR}/",
                            f"{ADVISORIES_DIR}/",
                        )
                    )
                )
                if clash:
                    parser.error(f"--member names reserved by closure mode: {', '.join(clash)}")
                closure_members, nova_version = build_closure(
                    wheel=args.closure_wheel,
                    extras_spec=args.extras,
                    project_dir=args.project_dir.resolve(),
                    pip_python=args.pip_python,
                    python_version=args.python_version,
                    platforms=args.platform,
                    staging=Path(tmp),
                    helm_chart=args.helm_chart,
                    image_archive=args.image_archive,
                    docs_site=args.docs_site,
                    advisory_snapshot=args.advisory_snapshot,
                    wheelhouse=args.wheelhouse,
                )
                members.update(closure_members)
            out = build_bundle(
                args.out,
                members,
                signing_key=args.signing_key,
                nova_version=nova_version,
                created_at=_created_at(),
            )
        except (AirgapBundleError, ClosureError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    print(f"wrote {out} ({len(members)} members + signed manifest)")
    print(
        "verify offline with: python3 verify_airgap_bundle.py "
        f"--bundle {out.name} --public-key <trusted pem> --extract-to <new dir>"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
