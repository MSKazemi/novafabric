"""Per-installation content-digest key and keyed digest (``capture/content_digest.py``).

The key is created once, atomically, never in an exported or sealed directory,
and every concurrent first user ends up with the same key. An existing key file
is never replaced: a key that is too open, a link or the wrong length is refused.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import multiprocessing as mp
import os
import stat
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric._safe_path import write_private_file
from novafabric.capture import content_digest as cd

_PROCS = 8
_THREADS = 8


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A throwaway NOVAFABRIC_HOME and HOME; capsule, evidence and pepper vars cleared."""
    home = tmp_path / "nova-home"
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    for var in ("NOVAFABRIC_CAPSULE_DIR", "NOVAFABRIC_EVIDENCE_DIR", "NOVA_PII_PEPPER"):
        monkeypatch.delenv(var, raising=False)
    cd.clear_digest_key_cache()
    yield home
    cd.clear_digest_key_cache()


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _leftover_temps(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


# --------------------------------------------------------------------------- create


def test_first_call_creates_a_32_byte_key_at_0600_in_a_0700_dir(tmp_path: Path) -> None:
    config = tmp_path / "fresh" / "config"
    key = cd.load_or_create_digest_key(config)

    path = config / cd.KEY_FILE_NAME
    assert len(key) == cd.KEY_BYTES
    assert path.read_bytes() == key
    assert _mode(path) == 0o600
    assert _mode(config) == 0o700
    assert _leftover_temps(config) == []


def test_second_call_returns_the_same_key_and_does_not_rewrite(tmp_path: Path) -> None:
    first = cd.load_or_create_digest_key(tmp_path)
    path = tmp_path / cd.KEY_FILE_NAME
    inode = os.stat(path).st_ino
    second = cd.load_or_create_digest_key(tmp_path)
    assert second == first
    assert os.stat(path).st_ino == inode


def test_default_location_follows_novafabric_home(_isolated_home: Path) -> None:
    key = cd.load_or_create_digest_key()
    assert cd.digest_key_path() == _isolated_home / cd.KEY_FILE_NAME
    assert (_isolated_home / cd.KEY_FILE_NAME).read_bytes() == key


def test_an_existing_directory_mode_is_left_alone(tmp_path: Path) -> None:
    config = tmp_path / "existing"
    config.mkdir(mode=0o755)
    os.chmod(config, 0o755)
    cd.load_or_create_digest_key(config)
    assert _mode(config) == 0o755
    assert _mode(config / cd.KEY_FILE_NAME) == 0o600


def test_key_is_published_complete_before_its_name_appears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """At the moment of the exclusive link the source holds all 32 bytes at 0600
    and the key name does not exist yet, so a reader can never see a partial key."""
    seen: list[tuple[int, int, bool]] = []
    real_link = os.link

    def spying_link(src: Any, dst: Any, **kwargs: Any) -> None:
        seen.append((len(Path(src).read_bytes()), _mode(Path(src)), Path(dst).exists()))
        real_link(src, dst, **kwargs)

    monkeypatch.setattr("novafabric._safe_path.os.link", spying_link)
    key = cd.load_or_create_digest_key(tmp_path)
    assert seen == [(cd.KEY_BYTES, 0o600, False)]
    assert (tmp_path / cd.KEY_FILE_NAME).read_bytes() == key


def test_a_short_file_being_written_is_waited_for(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A creator without hard links writes in place; a reader retries until it is complete."""
    monkeypatch.setattr(cd, "_SHORT_READ_DELAY_S", 0.01)
    monkeypatch.setattr(cd, "_SHORT_READ_ATTEMPTS", 500)
    path = tmp_path / cd.KEY_FILE_NAME
    full = bytes(range(cd.KEY_BYTES))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    os.fchmod(fd, 0o600)
    os.write(fd, full[:10])

    def finish() -> None:
        os.write(fd, full[10:])
        os.close(fd)

    timer = threading.Timer(0.1, finish)
    timer.start()
    try:
        assert cd.load_or_create_digest_key(tmp_path) == full
    finally:
        timer.join()


def test_without_hard_links_the_key_is_created_in_place_exclusively(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_link(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(1, "Operation not permitted")  # EPERM, as on a FUSE mount

    monkeypatch.setattr("novafabric._safe_path.os.link", no_link)
    key = cd.load_or_create_digest_key(tmp_path)
    path = tmp_path / cd.KEY_FILE_NAME
    assert path.read_bytes() == key
    assert _mode(path) == 0o600
    assert _leftover_temps(tmp_path) == []
    assert cd.load_or_create_digest_key(tmp_path) == key


# --------------------------------------------------------------------------- refuse


def test_refuses_a_key_under_the_capsule_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsules = tmp_path / "capsules"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsules))
    with pytest.raises(cd.DigestKeyLocationError, match="capsule directory"):
        cd.load_or_create_digest_key(capsules / "sub")
    assert not (capsules / "sub" / cd.KEY_FILE_NAME).exists()


def test_refuses_a_key_in_the_default_capsule_dir(_isolated_home: Path) -> None:
    with pytest.raises(cd.DigestKeyLocationError):
        cd.load_or_create_digest_key(_isolated_home / "capsules")


def test_refuses_a_key_under_the_evidence_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    evidence = tmp_path / "evidence"
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(evidence))
    with pytest.raises(cd.DigestKeyLocationError, match="Evidence Bundle"):
        cd.load_or_create_digest_key(evidence)


def test_refuses_a_key_inside_any_capsule(tmp_path: Path) -> None:
    capsule = tmp_path / "elsewhere" / "01J0000000000000000000000"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("capsule_id: x\n", encoding="utf-8")
    with pytest.raises(cd.DigestKeyLocationError, match="inside the capsule"):
        cd.load_or_create_digest_key(capsule / "nested")
    assert not (capsule / "nested").exists()


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660])
def test_refuses_a_group_or_world_accessible_key(tmp_path: Path, mode: int) -> None:
    path = tmp_path / cd.KEY_FILE_NAME
    original = b"k" * cd.KEY_BYTES
    path.write_bytes(original)
    os.chmod(path, mode)
    with pytest.raises(cd.DigestKeyInsecureError, match="0600"):
        cd.load_or_create_digest_key(tmp_path)
    assert path.read_bytes() == original
    assert _mode(path) == mode


@pytest.mark.parametrize("length", [0, 1, 31, 33, 64])
def test_refuses_a_key_of_the_wrong_length_and_never_regenerates_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, length: int
) -> None:
    monkeypatch.setattr(cd, "_SHORT_READ_DELAY_S", 0.0)
    path = tmp_path / cd.KEY_FILE_NAME
    write_private_file(path, b"x" * length)
    with pytest.raises(cd.DigestKeyMalformedError, match="not 32"):
        cd.load_or_create_digest_key(tmp_path)
    assert path.read_bytes() == b"x" * length


def test_refuses_a_symlinked_key(tmp_path: Path) -> None:
    target = tmp_path / "real.key"
    write_private_file(target, b"k" * cd.KEY_BYTES)
    (tmp_path / cd.KEY_FILE_NAME).symlink_to(target)
    with pytest.raises(cd.DigestKeyInsecureError, match="symbolic link"):
        cd.load_or_create_digest_key(tmp_path)


def test_refuses_a_directory_at_the_key_path(tmp_path: Path) -> None:
    (tmp_path / cd.KEY_FILE_NAME).mkdir(mode=0o700)
    with pytest.raises(cd.DigestKeyUnavailableError):
        cd.load_or_create_digest_key(tmp_path)


def test_an_unwritable_location_is_a_named_error(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("", encoding="utf-8")
    with pytest.raises(cd.DigestKeyUnavailableError):
        cd.load_or_create_digest_key(blocker / "config")


def test_every_key_error_is_a_content_digest_error() -> None:
    for exc in (
        cd.DigestKeyLocationError,
        cd.DigestKeyInsecureError,
        cd.DigestKeyMalformedError,
    ):
        assert issubclass(exc, cd.DigestKeyUnavailableError)
    assert issubclass(cd.DigestKeyUnavailableError, cd.ContentDigestError)
    assert issubclass(cd.DigestInputError, ValueError)


# --------------------------------------------------------------------------- races


def _process_worker(config: str, barrier: Any, out: Any) -> None:
    barrier.wait()
    try:
        out.put(cd.load_or_create_digest_key(Path(config)).hex())
    except Exception as exc:  # noqa: BLE001 — reported through the queue
        out.put(f"error {type(exc).__name__}: {exc}")


def test_racing_processes_all_end_up_with_one_key(tmp_path: Path) -> None:
    config = tmp_path / "race-procs"
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(_PROCS)
    out = ctx.Queue()
    procs = [
        ctx.Process(target=_process_worker, args=(str(config), barrier, out)) for _ in range(_PROCS)
    ]
    for p in procs:
        p.start()
    results = [out.get(timeout=300) for _ in procs]
    for p in procs:
        p.join(timeout=60)

    assert [r for r in results if r.startswith("error")] == []
    assert len(set(results)) == 1
    assert sorted(p.name for p in config.iterdir()) == [cd.KEY_FILE_NAME]
    assert (config / cd.KEY_FILE_NAME).read_bytes().hex() == results[0]


def test_racing_threads_all_end_up_with_one_key(tmp_path: Path) -> None:
    config = tmp_path / "race-threads"
    barrier = threading.Barrier(_THREADS)
    results: list[bytes] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait()
        try:
            key = cd.load_or_create_digest_key(config)
        except BaseException as exc:  # noqa: BLE001 — asserted below
            with lock:
                errors.append(exc)
            return
        with lock:
            results.append(key)

    threads = [threading.Thread(target=worker) for _ in range(_THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert errors == []
    assert len(results) == _THREADS
    assert len(set(results)) == 1
    assert sorted(p.name for p in config.iterdir()) == [cd.KEY_FILE_NAME]


# --------------------------------------------------------------------------- cache


def test_cached_key_reads_disk_once_until_cleared(tmp_path: Path) -> None:
    first = cd.cached_digest_key(tmp_path)
    (tmp_path / cd.KEY_FILE_NAME).unlink()
    assert cd.cached_digest_key(tmp_path) == first
    cd.clear_digest_key_cache()
    assert cd.cached_digest_key(tmp_path) != first


def test_cache_does_not_remember_errors(tmp_path: Path) -> None:
    path = tmp_path / cd.KEY_FILE_NAME
    write_private_file(path, b"k" * cd.KEY_BYTES)
    os.chmod(path, 0o644)
    with pytest.raises(cd.DigestKeyInsecureError):
        cd.cached_digest_key(tmp_path)
    os.chmod(path, 0o600)
    assert cd.cached_digest_key(tmp_path) == b"k" * cd.KEY_BYTES


# --------------------------------------------------------------------------- pepper


def test_the_pii_pepper_is_not_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pepper = "p" * cd.KEY_BYTES
    monkeypatch.setenv("NOVA_PII_PEPPER", pepper)
    with_pepper = cd.load_or_create_digest_key(tmp_path / "a")
    monkeypatch.setenv("NOVA_PII_PEPPER", "q" * cd.KEY_BYTES)
    assert cd.load_or_create_digest_key(tmp_path / "a") == with_pepper
    assert with_pepper != pepper.encode()
    monkeypatch.delenv("NOVA_PII_PEPPER")
    assert cd.load_or_create_digest_key(tmp_path / "a") == with_pepper
    source = Path(cd.__file__).read_text(encoding="utf-8")
    code_lines = [ln for ln in source.splitlines() if "environ" in ln or "getenv" in ln]
    assert code_lines == []


# --------------------------------------------------------------------------- digest

_KEY_A = bytes([1]) * 32
_KEY_B = bytes([2]) * 32


def test_keyed_digest_format_and_independent_recomputation() -> None:
    digest = cd.keyed_digest(_KEY_A, "hello", domain="test.field")
    expected = hmac.new(
        _KEY_A, b"novafabric.content-digest.v1\x00test.field\x00hello", hashlib.sha256
    ).hexdigest()
    assert digest == expected.upper()
    assert len(digest) == 64
    assert set(digest) <= set("0123456789ABCDEF")
    assert cd.DIGEST_ALG == "hmac-sha256"
    assert not hasattr(cd, "DIGEST_PREFIX")


def test_keyed_digest_differs_from_a_plain_sha256_of_the_same_text() -> None:
    text = "hello"
    digest = cd.keyed_digest(_KEY_A, text, domain="test.field")
    plain = hashlib.sha256(text.encode()).hexdigest()
    assert digest.lower() != plain
    assert digest != plain.upper()


def test_the_redaction_pack_does_not_match_a_digest() -> None:
    """A lowercase 64-hex string is read as a credential; the uppercase digest is not.

    If a future rule starts matching the digest, the finalize scan would replace
    every digest in a capsule: this fails first, naming the rule.
    """
    from novafabric.capture.secrets import scan_text_rule_ids

    digest = cd.keyed_digest(_KEY_A, "sample", domain="otlp.gen_ai.input.messages")
    for sample in (
        digest,
        f'"digest": "{digest}"',
        json.dumps({"alg": "hmac-sha256", "key_id": cd.digest_key_id(_KEY_A), "digest": digest}),
    ):
        assert scan_text_rule_ids(sample) == [], (
            f"a redaction rule now matches a content digest: {scan_text_rule_ids(sample)}"
        )
    # Why the digest is uppercase: the lowercase form is matched today.
    assert scan_text_rule_ids(digest.lower()) != []


def test_keyed_digest_is_stable() -> None:
    assert cd.keyed_digest(_KEY_A, "x", domain="d") == cd.keyed_digest(_KEY_A, "x", domain="d")


def test_str_and_its_utf8_bytes_digest_alike() -> None:
    text = "café ☃"
    assert cd.keyed_digest(_KEY_A, text, domain="d") == cd.keyed_digest(
        _KEY_A, text.encode("utf-8"), domain="d"
    )


def test_keyed_digest_is_domain_separated() -> None:
    a = cd.keyed_digest(_KEY_A, "same", domain="otlp.input")
    b = cd.keyed_digest(_KEY_A, "same", domain="otlp.output")
    assert a != b


def test_domain_and_content_boundary_is_unambiguous() -> None:
    assert cd.keyed_digest(_KEY_A, "bc", domain="a") != cd.keyed_digest(_KEY_A, "c", domain="ab")


def test_keyed_digest_differs_across_keys() -> None:
    assert cd.keyed_digest(_KEY_A, "x", domain="d") != cd.keyed_digest(_KEY_B, "x", domain="d")


def test_two_installations_give_different_digests(tmp_path: Path) -> None:
    one = cd.load_or_create_digest_key(tmp_path / "install-1")
    two = cd.load_or_create_digest_key(tmp_path / "install-2")
    assert one != two
    assert cd.keyed_digest(one, "x", domain="d") != cd.keyed_digest(two, "x", domain="d")


def test_a_lone_surrogate_still_has_a_digest() -> None:
    digest = cd.keyed_digest(_KEY_A, "\ud800", domain="d")
    assert len(digest) == 64


@pytest.mark.parametrize("key", [b"", b"short", bytes(31), bytes(33)])
def test_keyed_digest_refuses_a_wrong_length_key(key: bytes) -> None:
    with pytest.raises(cd.DigestInputError):
        cd.keyed_digest(key, "x", domain="d")


@pytest.mark.parametrize("domain", ["", "has space", "nul\x00", "café", "tab\t"])
def test_keyed_digest_refuses_an_invalid_domain(domain: str) -> None:
    with pytest.raises(cd.DigestInputError):
        cd.keyed_digest(_KEY_A, "x", domain=domain)


def test_keyed_digest_refuses_other_content_types() -> None:
    with pytest.raises(cd.DigestInputError):
        cd.keyed_digest(_KEY_A, 123, domain="d")  # type: ignore[arg-type]


def test_key_id_is_the_sha256_prefix() -> None:
    assert cd.digest_key_id(_KEY_A) == hashlib.sha256(_KEY_A).hexdigest()[:16]
    assert cd.digest_key_id(_KEY_A) != cd.digest_key_id(_KEY_B)
    with pytest.raises(cd.DigestInputError):
        cd.digest_key_id(b"short")


# --------------------------------------------------------------------------- import


def test_importing_the_module_does_no_io(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "import-home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.delitem(sys.modules, "novafabric.capture.content_digest")
    importlib.import_module("novafabric.capture.content_digest")
    assert not home.exists()


# Pinned vectors: computed once with the standard library only (hmac + hashlib), with the fixed
# key bytes(range(32)) and the MAC input b"novafabric.content-digest.v1\0" + domain + b"\0" +
# content. They catch any drift in the digest format, the domain tag or the hex case.
PINNED_KEY = bytes(range(32))
PINNED_VECTORS = [
    (
        "otlp.gen_ai.input.messages",
        "hello",
        "9AA62248C7ABB29DBE50769D67D4C03063CAB6A33AA1604AE7553C9856B734CA",
    ),
    (
        "otlp.gen_ai.tool.call.arguments",
        '{"q":"x"}',
        "A77A9052B41316854316EC84843DF619513ED513986C06B53B0EF4B9DECA2692",
    ),
]


@pytest.mark.parametrize(("domain", "content", "expected"), PINNED_VECTORS)
def test_keyed_digest_matches_the_pinned_vector(domain: str, content: str, expected: str) -> None:
    assert cd.keyed_digest(PINNED_KEY, content, domain=domain) == expected
    assert cd.keyed_digest(PINNED_KEY, content.encode(), domain=domain) == expected


def test_the_same_content_in_another_domain_has_another_digest() -> None:
    domain, content, expected = PINNED_VECTORS[0]
    assert cd.keyed_digest(PINNED_KEY, content, domain=domain + ".x") != expected


def test_a_short_key_is_waited_for_once_per_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A key left short must not put the wait in front of every captured call."""
    waits: list[float] = []
    monkeypatch.setattr(cd.time, "sleep", waits.append)
    cd.clear_digest_key_cache()
    path = tmp_path / cd.KEY_FILE_NAME
    write_private_file(path, b"x" * 8)
    with pytest.raises(cd.DigestKeyMalformedError):
        cd.cached_digest_key(tmp_path)
    first = len(waits)
    assert first == cd._SHORT_READ_ATTEMPTS - 1
    with pytest.raises(cd.DigestKeyMalformedError):
        cd.cached_digest_key(tmp_path)
    assert len(waits) == first
    # A repaired key is read at once, and the other checks still apply to it.
    path.write_bytes(b"k" * cd.KEY_BYTES)
    path.chmod(0o644)
    with pytest.raises(cd.DigestKeyInsecureError):
        cd.cached_digest_key(tmp_path)
    path.chmod(0o600)
    assert cd.cached_digest_key(tmp_path) == b"k" * cd.KEY_BYTES
    cd.clear_digest_key_cache()
