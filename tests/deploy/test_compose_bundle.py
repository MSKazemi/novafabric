"""Unit tests for ``scripts/build_compose_bundle.py`` (the Compose release bundle).

The bundle is what a user deploys without the source tree, so its safety
properties are pinned here: every image pinned by tag and digest (never
fetched), no credential in the example env file or the compose file, the
dashboard port on loopback only, checksums that match, and byte-identical
output for identical inputs. Pure in-memory/``tmp_path`` tests: no Docker, no
network.
"""

from __future__ import annotations

import ast
import gzip
import hashlib
import importlib.util
import io
import json
import re
import shutil
import sys
import tarfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "build_compose_bundle.py"
TEMPLATE_DIR = REPO_ROOT / "deploy" / "docker" / "release"
MAIN_COMPOSE = REPO_ROOT / "deploy" / "docker" / "docker-compose.yml"
PREFLIGHT = REPO_ROOT / "scripts" / "compose_preflight.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("build_compose_bundle", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations via sys.modules
    spec.loader.exec_module(module)
    return module


cbb = _load()

NOVA = "ghcr.io/mskazemi/novafabric"
DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64
DIGESTS = {NOVA: DIGEST_A, "postgres": DIGEST_B}
VERSION = "0.110.0"


@pytest.fixture(autouse=True)
def _no_source_date_epoch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)


def _build(**kwargs: Any) -> Any:
    return cbb.build(VERSION, DIGESTS, **kwargs)


def _files(data: bytes) -> dict[str, bytes]:
    _top, files, problems = cbb.read_bundle(data)
    assert problems == []
    return files


def _repack(files: dict[str, bytes], *, resum: bool = True) -> bytes:
    files = dict(files)
    if resum:
        files[cbb.SUMS_NAME] = cbb.sha256sums(files).encode()
    return cbb.pack(f"novafabric-compose-{VERSION}", files, 0)


def _copy_templates(tmp_path: Path) -> Path:
    target = tmp_path / "templates"
    shutil.copytree(TEMPLATE_DIR, target)
    return target


# ── Success ──────────────────────────────────────────────────────────────────


def test_build_produces_a_bundle_that_passes_its_check() -> None:
    bundle = _build()
    assert bundle.file_name == f"novafabric-compose-{VERSION}.tar.gz"
    assert cbb.check_bundle(bundle.data) == []
    files = _files(bundle.data)
    assert set(files) == set(cbb.BUNDLE_FILES)


def test_every_image_is_pinned_by_tag_and_digest() -> None:
    files = _files(_build().data)
    compose = yaml.safe_load(files[cbb.COMPOSE_NAME])
    images = {name: svc["image"] for name, svc in compose["services"].items()}
    assert images == {
        "postgres": f"postgres:16-alpine@{DIGEST_B}",
        "nova": f"{NOVA}:{VERSION}@{DIGEST_A}",
    }
    assert all("build" not in svc for svc in compose["services"].values())
    info = json.loads(files[cbb.INFO_NAME])
    assert info["version"] == VERSION
    assert sorted(info["images"]) == sorted(images.values())


def test_rendered_files_carry_the_version_and_no_template_markers() -> None:
    files = _files(_build().data)
    compose = files[cbb.COMPOSE_NAME].decode()
    readme = files[cbb.README_NAME].decode()
    assert cbb.TEMPLATE_NOTE not in compose
    assert f"NovaFabric {VERSION}" in compose
    assert f"{NOVA}:{VERSION}@{DIGEST_A}" in readme
    for text in (compose, readme):
        assert not re.search(r"@[A-Z][A-Z0-9_]*@", text)


def test_the_readme_keeps_the_data_directory_and_the_dumps_private() -> None:
    readme = _files(_build().data)[cbb.README_NAME].decode()
    assert "printf 'NOVA_DATA_DIR=%s\\n' \"$DATA\" >> .env" in readme
    dumps = [line.strip() for line in readme.splitlines() if "pg_dump -U" in line]
    assert dumps and all(line.startswith("(umask 077; ") for line in dumps)


def test_sha256sums_matches_every_other_file() -> None:
    files = _files(_build().data)
    lines = files[cbb.SUMS_NAME].decode().splitlines()
    listed = dict(reversed(line.split("  ", 1)) for line in lines)
    assert set(listed) == set(cbb.BUNDLE_FILES) - {cbb.SUMS_NAME}
    for name, digest in listed.items():
        assert hashlib.sha256(files[name]).hexdigest() == digest


def test_dashboard_port_is_loopback_only_and_password_is_required() -> None:
    compose = yaml.safe_load(_files(_build().data)[cbb.COMPOSE_NAME])
    for service in compose["services"].values():
        for port in service.get("ports", []):
            assert port.startswith("127.0.0.1:"), port
    password = compose["services"]["postgres"]["environment"]["POSTGRES_PASSWORD"]
    assert password.startswith("${NOVA_POSTGRES_PASSWORD:?")


def test_env_example_holds_no_credential() -> None:
    env = _files(_build().data)[cbb.ENV_NAME].decode()
    assert re.search(r"^NOVA_POSTGRES_PASSWORD=$", env, re.M)
    assert cbb.check_env_example(env) == []


def test_template_postgres_tag_and_digest_match_the_source_tree_stack() -> None:
    main = yaml.safe_load(MAIN_COMPOSE.read_text(encoding="utf-8"))
    template = yaml.safe_load((TEMPLATE_DIR / cbb.COMPOSE_NAME).read_text(encoding="utf-8"))
    image = template["services"]["postgres"]["image"]
    assert image == main["services"]["postgres"]["image"]
    assert re.fullmatch(r"postgres:16-alpine@sha256:[0-9a-f]{64}", image), image


def _template_postgres_digest() -> str:
    template = yaml.safe_load((TEMPLATE_DIR / cbb.COMPOSE_NAME).read_text(encoding="utf-8"))
    return str(template["services"]["postgres"]["image"]).partition("@")[2]


def test_the_template_digest_is_used_when_none_is_passed() -> None:
    files = _files(cbb.build(VERSION, {NOVA: DIGEST_A}).data)
    compose = yaml.safe_load(files[cbb.COMPOSE_NAME])
    pinned = f"postgres:16-alpine@{_template_postgres_digest()}"
    assert compose["services"]["postgres"]["image"] == pinned
    assert pinned in json.loads(files[cbb.INFO_NAME])["images"]


def test_a_passed_digest_replaces_the_template_digest() -> None:
    compose = yaml.safe_load(_files(_build().data)[cbb.COMPOSE_NAME])
    assert compose["services"]["postgres"]["image"] == f"postgres:16-alpine@{DIGEST_B}"
    assert _template_postgres_digest() != DIGEST_B


# ── The preflight ships in the bundle ────────────────────────────────────────


def test_the_preflight_is_a_bundle_member_copied_unchanged() -> None:
    files = _files(_build().data)
    assert cbb.PREFLIGHT_NAME == "compose_preflight.py"
    assert cbb.PREFLIGHT_NAME in cbb.BUNDLE_FILES
    assert files[cbb.PREFLIGHT_NAME] == PREFLIGHT.read_bytes()
    info = json.loads(files[cbb.INFO_NAME])
    assert cbb.PREFLIGHT_NAME in info["files"]
    sums = files[cbb.SUMS_NAME].decode()
    assert f"{hashlib.sha256(PREFLIGHT.read_bytes()).hexdigest()}  {cbb.PREFLIGHT_NAME}" in sums


def test_the_preflight_is_packed_executable_and_nothing_else_is() -> None:
    with tarfile.open(fileobj=io.BytesIO(_build().data), mode="r:gz") as tar:
        modes = {m.name.split("/", 1)[-1]: m.mode for m in tar.getmembers() if m.isfile()}
    assert modes.pop(cbb.PREFLIGHT_NAME) == 0o755
    assert set(modes.values()) == {0o644}


def test_the_preflight_names_the_placeholder_marker_without_failing_the_check() -> None:
    """The script's own message mentions @PLACEHOLDER@; that is not a template leak."""
    assert b"@PLACEHOLDER@" in PREFLIGHT.read_bytes()
    assert cbb.check_bundle(_build().data) == []


def test_check_refuses_a_preflight_that_is_not_executable() -> None:
    files = _files(_build().data)
    raw = io.BytesIO()
    top = f"novafabric-compose-{VERSION}"
    with tarfile.open(fileobj=raw, mode="w") as tar:
        directory = tarfile.TarInfo(top)
        directory.type = tarfile.DIRTYPE
        tar.addfile(directory)
        for name in sorted(files):
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(files[name])
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(files[name]))
    problems = cbb.check_bundle(gzip.compress(raw.getvalue()))
    assert any(f"{cbb.PREFLIGHT_NAME} is not executable" in p for p in problems), problems


def test_check_refuses_a_bundle_without_the_preflight() -> None:
    files = _files(_build().data)
    del files[cbb.PREFLIGHT_NAME]
    problems = cbb.check_bundle(_repack(files))
    assert f"missing file: {cbb.PREFLIGHT_NAME}" in problems


# ── Determinism ──────────────────────────────────────────────────────────────


def test_two_builds_are_byte_identical() -> None:
    assert _build().data == _build().data


def test_archive_metadata_is_fixed() -> None:
    with tarfile.open(fileobj=io.BytesIO(_build().data), mode="r:gz") as tar:
        members = tar.getmembers()
    names = [m.name for m in members]
    assert names == sorted(names)
    for member in members:
        assert (member.uid, member.gid, member.uname, member.gname) == (0, 0, "", "")
        assert member.mtime == 0
        executable = member.isdir() or member.name.endswith("/" + cbb.PREFLIGHT_NAME)
        assert member.mode == (0o755 if executable else 0o644)


def test_source_date_epoch_sets_the_member_mtime(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1700000000")
    with tarfile.open(fileobj=io.BytesIO(_build().data), mode="r:gz") as tar:
        assert {m.mtime for m in tar.getmembers()} == {1700000000}


def test_bad_source_date_epoch_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "yesterday")
    with pytest.raises(cbb.BundleError, match="SOURCE_DATE_EPOCH"):
        _build()


def test_a_different_digest_changes_the_bundle() -> None:
    other = cbb.build(VERSION, {NOVA: "sha256:" + "c" * 64, "postgres": DIGEST_B})
    assert other.data != _build().data


# ── Refusals at build time ───────────────────────────────────────────────────


def test_build_refuses_an_unpinned_image() -> None:
    with pytest.raises(cbb.BundleError, match=f"unpinned image: no digest given for {NOVA}"):
        cbb.build(VERSION, {"postgres": DIGEST_B})


def test_build_refuses_a_digest_for_an_unknown_image() -> None:
    with pytest.raises(cbb.BundleError, match="does not use"):
        cbb.build(VERSION, {**DIGESTS, "redis": DIGEST_A})


@pytest.mark.parametrize("version", ["v0.110.0", "0.110", "latest", "0.110.0 ", ""])
def test_build_refuses_a_malformed_version(version: str) -> None:
    with pytest.raises(cbb.BundleError, match="is not X.Y.Z"):
        cbb.build(version, DIGESTS)


@pytest.mark.parametrize(
    "spec",
    [
        "postgres",
        "postgres=",
        "postgres=sha256:abc",
        "postgres=sha256:" + "A" * 64,
        "postgres=sha512:" + "a" * 64,
        "Postgres=sha256:" + "a" * 64,
    ],
)
def test_malformed_digest_is_refused(spec: str) -> None:
    with pytest.raises(cbb.BundleError):
        cbb.parse_digest(spec)


def test_conflicting_digests_are_refused() -> None:
    with pytest.raises(cbb.BundleError, match="two different digests"):
        cbb.collect_digests([("postgres", DIGEST_A), ("postgres", DIGEST_B)])


def test_build_refuses_a_template_with_a_demo_credential(tmp_path: Path) -> None:
    templates = _copy_templates(tmp_path)
    env = templates / cbb.ENV_NAME
    env.write_text(
        env.read_text(encoding="utf-8").replace(
            "NOVA_POSTGRES_PASSWORD=\n", "NOVA_POSTGRES_PASSWORD=nova\n"
        ),
        encoding="utf-8",
    )
    with pytest.raises(cbb.BundleError, match="carries a value"):
        cbb.build(VERSION, DIGESTS, template_dir=templates)


def test_build_refuses_a_template_with_a_malformed_digest(tmp_path: Path) -> None:
    templates = _copy_templates(tmp_path)
    compose = templates / cbb.COMPOSE_NAME
    compose.write_text(
        compose.read_text(encoding="utf-8").replace(
            _template_postgres_digest(), "sha256:" + "Z" * 64
        ),
        encoding="utf-8",
    )
    with pytest.raises(cbb.BundleError, match="malformed digest"):
        cbb.build(VERSION, {NOVA: DIGEST_A}, template_dir=templates)


def test_build_refuses_a_template_with_a_latest_tag(tmp_path: Path) -> None:
    templates = _copy_templates(tmp_path)
    compose = templates / cbb.COMPOSE_NAME
    compose.write_text(
        compose.read_text(encoding="utf-8").replace("postgres:16-alpine", "postgres:latest"),
        encoding="utf-8",
    )
    with pytest.raises(cbb.BundleError, match="latest"):
        cbb.build(VERSION, DIGESTS, template_dir=templates)


@pytest.mark.parametrize(
    "line",
    [
        "    image: ghcr.io/mskazemi/novafabric:@VERSION@ # worker role",
        '    "image": ghcr.io/mskazemi/novafabric:@VERSION@',
        "    image: 'ghcr.io/mskazemi/novafabric:@VERSION@'  # quoted, commented",
    ],
)
def test_build_refuses_an_image_line_it_cannot_parse(tmp_path: Path, line: str) -> None:
    # Such a line was skipped: left unpinned, uncounted and missing from bundle.json,
    # while build and check both passed (found by attack review, 2026-12-05).
    templates = _copy_templates(tmp_path)
    compose = templates / cbb.COMPOSE_NAME
    compose.write_text(
        compose.read_text(encoding="utf-8")
        + "\n  worker:\n"
        + line
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(cbb.BundleError, match="template image line"):
        cbb.build(VERSION, DIGESTS, template_dir=templates)


def test_a_comment_line_that_mentions_an_image_key_is_not_an_image_line(tmp_path: Path) -> None:
    templates = _copy_templates(tmp_path)
    compose = templates / cbb.COMPOSE_NAME
    compose.write_text(
        "# e.g. {image: x}\n" + compose.read_text(encoding="utf-8"), encoding="utf-8"
    )
    bundle = cbb.build(VERSION, DIGESTS, template_dir=templates)
    assert cbb.check_bundle(bundle.data) == []


# ── Refusals by `check` (a tampered or hand-made bundle) ─────────────────────


def _tampered_compose(old: str, new: str) -> list[str]:
    files = _files(_build().data)
    text = files[cbb.COMPOSE_NAME].decode()
    assert old in text
    files[cbb.COMPOSE_NAME] = text.replace(old, new).encode()
    return cbb.check_bundle(_repack(files))


def test_check_refuses_an_unpinned_image() -> None:
    problems = _tampered_compose(f"postgres:16-alpine@{DIGEST_B}", "postgres:16-alpine")
    assert any("is not pinned" in p for p in problems), problems


@pytest.mark.parametrize(
    "suffix",
    ["  # moved by hand", "  # pinned elsewhere"],
)
def test_check_refuses_an_image_line_with_a_trailing_comment(suffix: str) -> None:
    problems = _tampered_compose(
        f"postgres:16-alpine@{DIGEST_B}", f"postgres:16-alpine{suffix}"
    )
    assert any("image line" in p for p in problems), problems


def test_check_refuses_a_digest_without_a_tag() -> None:
    problems = _tampered_compose(f"postgres:16-alpine@{DIGEST_B}", f"postgres@{DIGEST_B}")
    assert any("is not pinned" in p for p in problems), problems


def test_check_refuses_a_latest_tag_even_with_a_digest() -> None:
    problems = _tampered_compose("postgres:16-alpine@", "postgres:latest@")
    assert any("'latest'" in p for p in problems), problems


def test_check_refuses_a_build_section() -> None:
    problems = _tampered_compose("  nova:\n", "  nova:\n    build: .\n")
    assert any("built from source" in p for p in problems), problems


def test_check_refuses_a_literal_password() -> None:
    files = _files(_build().data)
    text = files[cbb.COMPOSE_NAME].decode()
    text = re.sub(r"POSTGRES_PASSWORD: \$\{[^}]*\}", "POSTGRES_PASSWORD: nova", text)
    files[cbb.COMPOSE_NAME] = text.encode()
    problems = cbb.check_bundle(_repack(files))
    assert any("POSTGRES_PASSWORD is not a" in p for p in problems), problems


def test_check_refuses_a_literal_password_in_a_dsn() -> None:
    files = _files(_build().data)
    text = files[cbb.COMPOSE_NAME].decode()
    text = re.sub(r"postgresql://nova:\$\{[^}]*\}@", "postgresql://nova:nova@", text)
    files[cbb.COMPOSE_NAME] = text.encode()
    problems = cbb.check_bundle(_repack(files))
    assert any("literal password" in p for p in problems), problems


@pytest.mark.parametrize("value", ["nova", "novapass", "changeme", "'<your password>'"])
def test_check_refuses_a_credential_in_env_example(value: str) -> None:
    files = _files(_build().data)
    env = files[cbb.ENV_NAME].decode()
    files[cbb.ENV_NAME] = env.replace(
        "NOVA_POSTGRES_PASSWORD=\n", f"NOVA_POSTGRES_PASSWORD={value}\n"
    ).encode()
    problems = cbb.check_bundle(_repack(files))
    assert any("NOVA_POSTGRES_PASSWORD carries a value" in p for p in problems), problems


def test_check_refuses_a_public_port() -> None:
    problems = _tampered_compose('"127.0.0.1:4321:4321"', '"4321:4321"')
    assert any("not bound to 127.0.0.1" in p for p in problems), problems
    problems = _tampered_compose('"127.0.0.1:4321:4321"', '"0.0.0.0:4321:4321"')
    assert any("not bound to 127.0.0.1" in p for p in problems), problems


def test_check_refuses_a_checksum_mismatch() -> None:
    files = _files(_build().data)
    files[cbb.README_NAME] += b"\nextra line\n"
    problems = cbb.check_bundle(_repack(files, resum=False))
    assert problems == [f"{cbb.SUMS_NAME}: {cbb.README_NAME} does not match its checksum"]


def test_check_refuses_missing_and_unexpected_files() -> None:
    files = _files(_build().data)
    del files[cbb.ENV_NAME]
    files[".env"] = b"NOVA_POSTGRES_PASSWORD=secret\n"
    problems = cbb.check_bundle(_repack(files))
    assert f"missing file: {cbb.ENV_NAME}" in problems
    assert "unexpected file: .env" in problems


def test_check_refuses_a_symlink_member() -> None:
    raw = io.BytesIO()
    top = f"novafabric-compose-{VERSION}"
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        directory = tarfile.TarInfo(top)
        directory.type = tarfile.DIRTYPE
        tar.addfile(directory)
        link = tarfile.TarInfo(f"{top}/{cbb.COMPOSE_NAME}")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        tar.addfile(link)
    problems = cbb.check_bundle(raw.getvalue())
    assert f"{cbb.COMPOSE_NAME} is not a regular file" in problems


def test_check_refuses_more_than_one_top_directory() -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name in ("a/x", "b/y"):
            info = tarfile.TarInfo(name)
            tar.addfile(info, io.BytesIO(b""))
    with pytest.raises(cbb.BundleError, match="one top-level directory"):
        cbb.check_bundle(raw.getvalue())


def test_check_refuses_a_file_that_is_not_a_tarball() -> None:
    with pytest.raises(cbb.BundleError, match="not a readable"):
        cbb.check_bundle(b"not a tarball")


def _tar_gz(entries: list[tuple[str, bytes]]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        top = tarfile.TarInfo(f"novafabric-compose-{VERSION}")
        top.type = tarfile.DIRTYPE
        tar.addfile(top)
        for name, content in entries:
            info = tarfile.TarInfo(f"novafabric-compose-{VERSION}/{name}")
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return raw.getvalue()


def test_check_refuses_an_oversized_member() -> None:
    data = _tar_gz([(cbb.README_NAME, b"x" * (cbb.MAX_MEMBER_BYTES + 1))])
    with pytest.raises(cbb.BundleError, match="is larger than"):
        cbb.check_bundle(data)


def test_check_refuses_too_many_members() -> None:
    data = _tar_gz([(f"f{i}", b"") for i in range(cbb.MAX_MEMBERS)])
    with pytest.raises(cbb.BundleError, match="more than"):
        cbb.check_bundle(data)


def test_check_refuses_a_gzip_bomb_before_unpacking_it() -> None:
    data = gzip.compress(b"\0" * (cbb.MAX_DECOMPRESSED_BYTES + 1))
    assert len(data) < 64 * 1024  # small on disk, large once decompressed
    with pytest.raises(cbb.BundleError, match="decompresses to more than"):
        cbb.check_bundle(data)


def test_check_refuses_an_oversized_archive() -> None:
    with pytest.raises(cbb.BundleError, match="archive is larger than"):
        cbb.check_bundle(b"\0" * (cbb.MAX_ARCHIVE_BYTES + 1))


def test_cli_check_refuses_an_oversized_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "big.tar.gz"
    with target.open("wb") as handle:
        handle.truncate(cbb.MAX_ARCHIVE_BYTES + 1)
    assert cbb.main(["check", str(target)]) == 1
    assert "is larger than" in capsys.readouterr().err


# ── CLI ──────────────────────────────────────────────────────────────────────


def test_cli_build_then_check(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    digests = tmp_path / "digests.txt"
    digests.write_text(f"# pinned images\npostgres={DIGEST_B}\n", encoding="utf-8")
    out = tmp_path / "dist"
    rc = cbb.main(
        [
            "build",
            "--version",
            VERSION,
            "--digest",
            f"{NOVA}={DIGEST_A}",
            "--digests-file",
            str(digests),
            "--out",
            str(out),
        ]
    )
    assert rc == 0
    target = out / f"novafabric-compose-{VERSION}.tar.gz"
    assert target.read_bytes() == _build().data
    printed = capsys.readouterr().out
    assert printed == f"{hashlib.sha256(target.read_bytes()).hexdigest()}  {target.name}\n"
    assert cbb.main(["check", str(target)]) == 0


def test_cli_build_without_a_digest_fails_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "dist"
    rc = cbb.main(
        ["build", "--version", VERSION, "--digest", f"postgres={DIGEST_B}", "--out", str(out)]
    )
    assert rc == 1
    assert "unpinned image" in capsys.readouterr().err
    assert not out.exists()


def test_cli_check_fails_on_a_tampered_bundle(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = _files(_build().data)
    files[cbb.ENV_NAME] = files[cbb.ENV_NAME].replace(
        b"NOVA_POSTGRES_PASSWORD=\n", b"NOVA_POSTGRES_PASSWORD=nova\n"
    )
    target = tmp_path / "bundle.tar.gz"
    target.write_bytes(_repack(files))
    assert cbb.main(["check", str(target)]) == 1
    err = capsys.readouterr().err
    assert "carries a value" in err
    assert "=nova" not in err  # names the variable, never echoes the value


# ── The script never reaches the network ─────────────────────────────────────


def test_script_imports_nothing_that_can_fetch() -> None:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    forbidden = {"urllib", "http", "socket", "subprocess", "ssl", "requests", "httpx"}
    assert imported.isdisjoint(forbidden), imported & forbidden


@pytest.mark.parametrize(
    "ports",
    [
        'ports: ["0.0.0.0:4321:4321"]',
        'ports: # the dashboard\n      - "0.0.0.0:4321:4321"',
        'ports:\n    - "0.0.0.0:4321:4321"',
        '"ports":\n      - "4321:4321"',
    ],
)
def test_check_reads_a_public_port_however_it_is_written(ports: str) -> None:
    text = f"services:\n  nova:\n    {ports}\n"
    assert any("port" in p for p in cbb.check_compose(text)), text


def test_check_reads_a_port_inside_a_flow_mapping() -> None:
    text = 'services:\n  nova: {ports: ["4321:4321"]}\n'
    assert any("block list" in p for p in cbb.check_compose(text))
