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

"""Collecting a published release for an air gap, and what the offline check then refuses.

No test reaches the network. GitHub and the registries are one urllib handler that
serves synthetic, correctly addressed content, so the redirect, token and digest code
is the real one; ``git``, ``uv``, ``pip`` and ``cosign`` are replaced where the script
runs commands. ``scripts/smoke_airgap_release.sh`` does the same with the real tools.
"""

from __future__ import annotations

import email.message
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import urllib.request
import urllib.response
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    "collect_airgap_release_script", REPO / "scripts" / "collect_airgap_release.py"
)
assert _spec and _spec.loader
ca = importlib.util.module_from_spec(_spec)
sys.modules["collect_airgap_release_script"] = ca
_spec.loader.exec_module(ca)
va = ca._sibling("verify_airgap_release")
rm = ca._sibling("release_manifest")
cb = ca._sibling("build_compose_bundle")
builder = ca._sibling("build_airgap_bundle")

VERSION = "0.121.0"
SHA = "0123456789abcdef0123456789abcdef01234567"
NOVA = "ghcr.io/mskazemi/novafabric"
CHART = "ghcr.io/mskazemi/charts/novafabric"
RELEASE = f"{ca.RELEASES}/v{VERSION}"
STORAGE = "https://storage.example/"


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _digest(data: bytes) -> str:
    return f"sha256:{_sha(data)}"


def _json(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True).encode()


def _wheel(name: str, version: str, licence: str, tag: str = "py3-none-any") -> tuple[str, bytes]:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        metadata = f"Metadata-Version: 2.4\nName: {name}\nVersion: {version}\n"
        if licence:
            metadata += f"License-Expression: {licence}\n"
        archive.writestr(f"{name}-{version}.dist-info/METADATA", metadata)
    return f"{name}-{version}-{tag}.whl", buffer.getvalue()


class FakeWeb(urllib.request.HTTPSHandler):
    """GitHub Releases, GHCR and Docker Hub: *files* by URL, *registry* by path."""

    def __init__(self) -> None:
        super().__init__()
        self.files: dict[str, bytes] = {}
        self.registry: dict[str, bytes] = {}  # "<host>/v2/<path>/<kind>/<digest>" -> body
        self.redirect_to = STORAGE
        self.requests: list[tuple[str, str | None]] = []

    def push(self, host_path: str, kind: str, data: bytes) -> dict[str, Any]:
        host, _, path = host_path.partition("/")
        self.registry[f"{host}/v2/{path}/{kind}/{_digest(data)}"] = data
        return {"digest": _digest(data), "size": len(data)}

    def https_open(self, req: urllib.request.Request) -> Any:
        url = req.full_url
        token = req.get_header("Authorization")
        self.requests.append((url, token))
        plain = url.removeprefix("https://")
        if "/token?" in url:
            return self._answer(req, 200, _json({"token": "anonymous"}))
        if plain in self.registry:
            if token != "Bearer anonymous":
                host = plain.split("/")[0]
                realm = f'Bearer realm="https://{host}/token",service="{host}"'
                return self._answer(req, 401, b"", {"WWW-Authenticate": realm})
            if "/blobs/" in plain:  # registries hand blobs over to a storage host
                key = plain.rsplit("/", 1)[1]
                self.files[f"{STORAGE}{key}"] = self.registry[plain]
                return self._answer(req, 307, b"", {"Location": f"{self.redirect_to}{key}"})
            return self._answer(req, 200, self.registry[plain])
        if url in self.files:
            return self._answer(req, 200, self.files[url])
        return self._answer(req, 404, b"")

    @staticmethod
    def _answer(
        req: urllib.request.Request, code: int, body: bytes, headers: dict[str, str] | None = None
    ) -> Any:
        message = email.message.Message()
        for key, value in (headers or {}).items():
            message[key] = value
        answer = urllib.response.addinfourl(io.BytesIO(body), message, req.full_url, code)
        answer.msg = "status"  # type: ignore[attr-defined]
        return answer


def _push_image(web: FakeWeb, repository: str) -> str:
    """A two-platform index with one attestation manifest per platform; its digest."""
    entries = []
    for arch in ("amd64", "arm64"):
        config = web.push(repository, "blobs", _json({"architecture": arch, "os": "linux"}))
        layer = web.push(repository, "blobs", f"{repository} layer for {arch}".encode())
        body = _json({"schemaVersion": 2, "config": config, "layers": [layer]})
        image = web.push(repository, "manifests", body)
        platform = {"os": "linux", "architecture": arch}
        entries.append({**image, "platform": platform})
        sbom = web.push(repository, "blobs", f"SBOM of {repository} {arch}".encode())
        empty = web.push(repository, "blobs", b"{}")
        body = _json({"schemaVersion": 2, "config": empty, "layers": [sbom]})
        notes = {"vnd.docker.reference.digest": image["digest"]}
        unknown = {"os": "unknown", "architecture": "unknown"}
        attestation = web.push(repository, "manifests", body)
        entries.append({**attestation, "platform": unknown, "annotations": notes})
    index = _json({"schemaVersion": 2, "manifests": entries})
    return str(web.push(repository, "manifests", index)["digest"])


class World:
    """One published release, the tools the script runs, and a way to collect it."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.out = root / "airgap"
        self.web = FakeWeb()
        self.commands: list[list[str]] = []
        self.cosign_accepts = True
        self.host = "linux-x86_64"
        nova = _wheel("novafabric", VERSION, "Apache-2.0")
        self.wheels = dict(
            [
                nova,
                _wheel("rich", "15.0.0", "MIT"),
                _wheel("pydantic_core", "2.50.5", "MIT", "cp312-cp312-manylinux_2_17_x86_64"),
            ]
        )
        chart = b"chart archive"
        nova_digest = _push_image(self.web, NOVA)
        postgres_digest = _push_image(self.web, "registry-1.docker.io/library/postgres")
        layer = {**self.web.push(CHART, "blobs", chart), "mediaType": ca.CHART_LAYER}
        chart_manifest = self.web.push(CHART, "manifests", _json({"layers": [layer]}))
        self.upstream: dict[str, Any] = {
            "kind": rm.MANIFEST_KIND,
            "format_version": 2,
            "version": VERSION,
            "source": {"git_sha": SHA, "tag": f"v{VERSION}"},
            "artifacts": [
                self._artifact(*nova, "wheel"),
                self._artifact(f"novafabric-{VERSION}.tar.gz", b"sdist", "sdist"),
                self._artifact(f"novafabric-{VERSION}.tgz", chart, "helm-chart"),
            ],
            "images": [{"repository": NOVA, "digest": nova_digest}],
            "charts": [
                {"repository": CHART, "version": VERSION, "digest": chart_manifest["digest"]}
            ],
        }
        self.publish("release-manifest.json", rm.canonical_bytes(self.upstream))
        bundle = cb.build(VERSION, {NOVA: nova_digest, "postgres": postgres_digest}, mtime=0)
        self.publish(bundle.file_name, bundle.data)
        monkeypatch.setattr(builder, "_run", self._run)
        monkeypatch.setattr(ca.time, "sleep", lambda _seconds: None)

    @staticmethod
    def _artifact(name: str, data: bytes, kind: str) -> dict[str, Any]:
        return {"name": name, "kind": kind, "size": len(data), "sha256": _sha(data)}

    def publish(self, name: str, data: bytes) -> None:
        self.web.files[f"{RELEASE}/{name}"] = data
        self.web.files[f"{RELEASE}/{name}.sigstore.json"] = b'{"signature": "synthetic"}'

    def _run(self, cmd: list[str], **_kwargs: Any) -> str:
        self.commands.append(cmd)
        if cmd[0] == "cosign":
            if not self.cosign_accepts:
                raise builder.ClosureError("cosign verify-blob: no matching signature")
            return ""
        if cmd[0] == "git":
            assert cmd[-1].startswith(f"{SHA}:")
            return '[project.optional-dependencies]\nserver = ["fastapi"]\n'
        if cmd[0] == "uv":
            return "rich==15.0.0 \\\n    --hash=sha256:" + "0" * 64 + "\n"
        if "download" in cmd:
            dest = Path(cmd[cmd.index("--dest") + 1])
            for name, data in self.wheels.items():
                (dest / name).write_bytes(data)
            return ""
        assert cmd[1] == "-c", cmd
        return json.dumps(
            {
                "python_version": "3.12",
                "platform": self.host,
                "implementation": "cpython",
                "pointer_bits": 64,
            }
        )

    def collect(self, **kwargs: Any) -> str:
        options = {"platform": "linux/amd64", "pip_python": "python3.12", **kwargs}
        digest: str = ca.collect(version=VERSION, out=self.out, net=ca.Network(self.web), **options)
        return digest

    def refused(self, match: str, **kwargs: Any) -> None:
        with pytest.raises(ca.CollectError, match=match):
            self.collect(**kwargs)
        assert sorted(p.name for p in self.root.iterdir()) == [], "a refusal left files behind"

    def verify(self, manifest_sha256: str | None = None) -> Any:
        return va.verify_airgap_dir(self.out / ca.MANIFEST_NAME, self.out, manifest_sha256)

    def relist(self, **changes: Any) -> None:
        """Rewrite the directory's manifest for its present content: a manifest that lies."""
        (self.out / ca.MANIFEST_NAME).unlink()
        ca.write_manifest(self.out, {**self.upstream, **changes})


@pytest.fixture()
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    return World(tmp_path, monkeypatch)


# ── collecting ───────────────────────────────────────────────────────────────


def test_the_default_collection_has_wheels_and_chart_and_verifies(world: World) -> None:
    digest = world.collect()
    names = {p.name for p in world.out.iterdir()}
    assert names == {
        *world.wheels,
        f"novafabric-{VERSION}.tgz",
        "requirements.txt",
        "airgap-collection.json",
        "release-manifest.json",
        "release-manifest.json.sigstore.json",
        ca.MANIFEST_NAME,
        *ca.VERIFIER_FILES,
    }
    report = world.verify(digest)
    assert report.exit_code() == 0, report.as_dict()
    assert report.signature == va.DIGEST_CHECKED
    info = json.loads((world.out / "airgap-collection.json").read_text())
    assert info["compose"] is False
    assert all(entry["permissive"] for entry in info["contents"])
    lines = (world.out / "requirements.txt").read_text().splitlines()
    nova = next(n for n in world.wheels if n.startswith("novafabric-"))
    assert f"novafabric=={VERSION} --hash=sha256:{_sha(world.wheels[nova])}" in lines


def test_the_signature_is_checked_first_and_for_the_exact_identity(world: World) -> None:
    world.collect()
    first = world.commands[0]
    assert first[:2] == ["cosign", "verify-blob"]
    assert first[first.index("--certificate-identity") + 1] == ca.SIGNER
    assert first[first.index("--certificate-oidc-issuer") + 1] == ca.ISSUER


def test_a_signature_cosign_refuses_stops_before_anything_else(world: World) -> None:
    world.cosign_accepts = False
    world.refused("no matching signature")
    assert [c[0] for c in world.commands] == ["cosign"]


def test_a_release_without_a_signed_manifest_is_refused(world: World) -> None:
    del world.web.files[f"{RELEASE}/release-manifest.json.sigstore.json"]
    world.refused("a release without them cannot be collected")


def test_images_are_one_platform_with_their_attestations(world: World) -> None:
    digest = world.collect(with_images=True)
    report = world.verify(digest)
    assert report.exit_code() == 0, report.as_dict()
    checked = {i["archive"]: i["platforms"] for i in report.images_checked}
    assert checked == {
        "novafabric.oci.tar": ["linux/amd64"],
        "postgres.oci.tar": ["linux/amd64"],
    }
    import tarfile

    with tarfile.open(world.out / "postgres.oci.tar") as tar:
        contents = {m.name: tar.extractfile(m).read() for m in tar}  # type: ignore[union-attr]
    assert json.loads(contents["manifest.json"])[0]["RepoTags"] == ["postgres:16-alpine"]
    blobs = [data for name, data in contents.items() if name.startswith("blobs/")]
    assert any(b.startswith(b"SBOM of") and b.endswith(b"amd64") for b in blobs)
    assert not any(b.endswith(b"arm64") for b in blobs)
    info = json.loads((world.out / "airgap-collection.json").read_text())
    images = [e for e in info["contents"] if "@sha256:" in e["name"]]
    assert len(images) == 2 and not any(e["permissive"] for e in images)


@pytest.mark.parametrize("licence", ["MPL-2.0", "AGPL-3.0-only", ""])
def test_a_licence_that_is_not_permissive_stops_until_accepted(world: World, licence: str) -> None:
    world.wheels.update([_wheel("copyleft_thing", "1.0", licence)])
    world.refused(r"--accept-licence copyleft-thing")
    world.collect(accepted={"copyleft-thing"})
    info = json.loads((world.out / "airgap-collection.json").read_text())
    entry = next(e for e in info["contents"] if e["name"] == "copyleft-thing")
    assert entry["permissive"] is False


def test_field_of_use_terms_cannot_be_accepted(world: World) -> None:
    world.wheels.update([_wheel("ethics", "1.0", "Hippocratic-2.1")])
    world.refused("cannot be accepted", accepted={"ethics"})


def test_a_platform_other_than_the_pip_python_is_refused(world: World) -> None:
    world.host = "linux-aarch64"
    world.refused("Collect on a host of the target")


def test_registry_bytes_other_than_the_digest_are_refused(world: World) -> None:
    key = next(k for k in world.web.registry if "charts" in k and "/blobs/" in k)
    world.web.registry[key] = b"CHART ARCHIVE"  # the same size
    world.refused("other bytes than the digest names")


def test_the_registry_token_does_not_follow_a_redirect(world: World) -> None:
    world.collect()
    stored = [token for url, token in world.web.requests if url.startswith(STORAGE)]
    assert stored and set(stored) == {None}


def test_a_redirect_away_from_https_is_refused(world: World) -> None:
    world.web.redirect_to = "http://storage.example/"
    world.refused("not https")


def test_an_existing_directory_is_never_written_to(world: World) -> None:
    world.out.mkdir()
    with pytest.raises(ca.CollectError, match="already exists"):
        world.collect()
    assert list(world.out.iterdir()) == []


# ── what the offline check refuses ───────────────────────────────────────────


def _change(world: World) -> None:
    path = world.out / f"novafabric-{VERSION}.tgz"
    path.write_bytes(b"CHART ARCHIVE")


def _link(world: World) -> None:
    path = world.out / "requirements.txt"
    outside = world.root / "outside.txt"
    path.rename(outside)
    path.symlink_to(outside)  # the same bytes, but outside the directory


@pytest.mark.parametrize(
    ("damage", "code"),
    [
        (_change, 1),
        (_link, 1),
        (lambda w: (w.out / "requirements.txt").unlink(), 4),
        (lambda w: (w.out / "extra.whl").write_bytes(b"x"), 5),
    ],
    ids=["changed", "link-out", "missing", "extra"],
)
def test_a_damaged_directory_is_refused(
    world: World, damage: Callable[[World], object], code: int
) -> None:
    world.collect()
    damage(world)
    assert world.verify().exit_code() == code


@pytest.mark.parametrize("name", ["../outside.txt", "/etc/hostname", "sub/file"])
def test_a_manifest_path_that_leaves_the_directory_is_refused(world: World, name: str) -> None:
    world.collect()
    path = world.out / ca.MANIFEST_NAME
    doc = json.loads(path.read_bytes())
    doc["artifacts"][0]["name"] = name
    path.write_bytes(rm.canonical_bytes(doc))
    report = world.verify()
    assert report.exit_code() == rm.EXIT_MALFORMED
    assert "not a plain file name" in report.base.malformed


def _swap_nova(world: World) -> dict[str, Any]:
    name, data = _wheel("novafabric", VERSION, "MIT")
    old = _sha((world.out / name).read_bytes())
    (world.out / name).write_bytes(data)
    pins = world.out / "requirements.txt"
    pins.write_text(pins.read_text().replace(old, _sha(data)))
    return {}


def _swap_dependency(world: World) -> dict[str, Any]:
    (world.out / "rich-15.0.0-py3-none-any.whl").write_bytes(b"another wheel")
    return {}


def _drop_dependency(world: World) -> dict[str, Any]:
    (world.out / "rich-15.0.0-py3-none-any.whl").unlink()
    return {}


def _add_wheel(world: World) -> dict[str, Any]:
    (world.out / "evil-1.0-py3-none-any.whl").write_bytes(b"x")
    return {}


def _claim(**changes: Any) -> Callable[[World], dict[str, Any]]:
    def lie(world: World) -> dict[str, Any]:
        path = world.out / "airgap-collection.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))
        return {}

    return lie


@pytest.mark.parametrize(
    ("lie", "says"),
    [
        (_swap_nova, "another size or SHA-256 for novafabric-"),
        (_swap_dependency, "rich-15.0.0-py3-none-any.whl is not pinned"),
        (_drop_dependency, "no wheel for rich==15.0.0"),
        (_add_wheel, "evil-1.0-py3-none-any.whl is not pinned"),
        (_claim(platform="linux/arm64"), "is not for linux/arm64"),
        (_claim(version="9.9.9"), "not a version-1 collection"),
        (_claim(platform=["linux/amd64"]), "not a version-1 collection"),
        (lambda w: {"source": {"git_sha": "f" * 40}}, "its source is not"),
        (lambda w: {"images": []}, "its images is not"),
    ],
    ids=[
        "nova-wheel", "dependency", "dropped", "added", "platform", "version",
        "platform-type", "source", "images",
    ],
)  # fmt: skip
def test_a_manifest_that_lies_is_refused(
    world: World, lie: Callable[[World], dict[str, Any]], says: str
) -> None:
    """The manifest is rewritten to match the directory, so only the claims can catch it."""
    world.collect()
    world.relist(**lie(world))
    report = world.verify()
    assert report.exit_code() == rm.EXIT_MISMATCH
    assert any(says in line for line in report.base.mismatched), report.base.mismatched


def test_only_the_manifest_digest_catches_a_consistent_forgery(world: World) -> None:
    """A dependency, its pin and the manifest replaced together agree with each other."""
    digest = world.collect()
    wheel = world.out / "rich-15.0.0-py3-none-any.whl"
    old = _sha(wheel.read_bytes())
    wheel.write_bytes(b"another wheel")
    pins = world.out / "requirements.txt"
    pins.write_text(pins.read_text().replace(old, _sha(b"another wheel")))
    world.relist()
    assert world.verify().exit_code() == 0  # why the documentation asks for the digest
    report = world.verify(digest)
    assert report.exit_code() == rm.EXIT_MALFORMED
    assert report.base.verified == []


def test_without_the_collection_file_a_compose_bundle_is_required(world: World) -> None:
    world.collect()
    (world.out / "airgap-collection.json").unlink()
    world.relist()
    report = world.verify()
    assert report.exit_code() == rm.EXIT_MISSING
    assert any("Compose bundle" in line for line in report.base.missing)


def test_a_collection_that_hides_its_compose_bundle_is_refused(world: World) -> None:
    world.collect(with_images=True)
    world.relist(**_claim(compose=False)(world))
    assert any("says there is no Compose bundle" in m for m in world.verify().base.mismatched)


def test_images_of_another_platform_are_refused(world: World) -> None:
    world.collect(with_images=True)
    archive = world.out / "novafabric.oci.tar"
    archive.unlink()
    pin = next(i for i in ca.compose_images(
        world.out / f"novafabric-compose-{VERSION}.tar.gz", VERSION) if i.startswith(NOVA)
    )  # fmt: skip
    ca.save_image(ca.Network(world.web), pin, "linux/arm64", archive)
    world.relist()
    report = world.verify()
    assert "novafabric.oci.tar: holds linux/arm64, not linux/amd64" in report.base.mismatched


def test_the_copied_verifier_runs_on_its_own(world: World) -> None:
    """The three copied scripts need nothing else: no package, no checkout."""
    import subprocess

    digest = world.collect()
    trusted = world.root / "trusted"
    trusted.mkdir()
    for name in ca.VERIFIER_FILES:
        shutil.copy(world.out / name, trusted / name)
    cmd = [sys.executable, "-I", str(trusted / "verify_airgap_release.py"),
           "--manifest", str(world.out / ca.MANIFEST_NAME), "--dir", str(world.out),
           "--manifest-sha256"]  # fmt: skip
    good = subprocess.run([*cmd, digest], capture_output=True, text=True, check=False)
    assert good.returncode == 0, good.stdout + good.stderr
    bad = subprocess.run([*cmd, "0" * 64], capture_output=True, text=True, check=False)
    assert bad.returncode == rm.EXIT_MALFORMED
    assert subprocess.run([*cmd, "nonsense"], capture_output=True, check=False).returncode == 2
