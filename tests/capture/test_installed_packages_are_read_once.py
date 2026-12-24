"""The installed-package list of an environment lock is read once, not once per capsule.

Reading the metadata of every installed distribution is the largest single cost of writing a
capsule inside a long-lived process (``nova serve``'s OTLP ingest writes one per trace): about
half of a one-trace capsule's time. The list cannot change unless something is installed,
removed or upgraded, and that changes a directory on ``sys.path``, so the list is reused for
as long as every ``sys.path`` directory has the same modification time and inode. What it
must not do: serve a stale list after an install, or let one caller's edit reach the next.
"""

from __future__ import annotations

import importlib.metadata
import os
import sys
from pathlib import Path

import pytest

from novafabric.capture import env


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test with nothing remembered (a no-op before the list is cached)."""
    monkeypatch.setattr(env, "_PACKAGES_CACHE", None, raising=False)


def _dist(root: Path, name: str, version: str) -> None:
    info = root / f"{name}-{version}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    )


def _bump(path: Path) -> None:
    """Move a directory's modification time on, as an install does, on any clock."""
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 2_000_000_000))


def test_the_metadata_is_read_once_for_many_capsules(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.metadata.distributions
    reads: list[int] = []

    def counting() -> object:
        reads.append(1)
        return real()

    monkeypatch.setattr(importlib.metadata, "distributions", counting)
    first = env._installed_packages()
    second = env._installed_packages()
    third = env._installed_packages()
    assert first == second == third
    assert len(reads) == 1


def test_the_metadata_file_of_a_package_is_parsed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """``Distribution.metadata`` parses the whole file, long description included, at each read."""
    reads: list[str] = []

    class Counted:
        def __init__(self, name: str) -> None:
            self._name = name

        @property
        def metadata(self) -> dict[str, str]:
            reads.append(self._name)
            return {"Name": self._name, "Version": "1.0"}

    monkeypatch.setattr(
        importlib.metadata, "distributions", lambda: [Counted("beta"), Counted("alpha")]
    )
    assert [p["name"] for p in env._installed_packages()] == ["alpha", "beta"]
    assert reads == ["beta", "alpha"]


def test_a_package_installed_after_the_first_read_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    _dist(tmp_path, "cachedemo", "1.0")
    before = env._installed_packages()
    assert {"name": "cachedemo", "version": "1.0", "source": "pypi"} in before
    _dist(tmp_path, "cachedemo-two", "2.0")
    _bump(tmp_path)
    after = env._installed_packages()
    assert {"name": "cachedemo-two", "version": "2.0", "source": "pypi"} in after


def test_a_package_removed_after_the_first_read_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.syspath_prepend(str(tmp_path))
    _dist(tmp_path, "cachedemo", "1.0")
    assert any(p["name"] == "cachedemo" for p in env._installed_packages())
    for entry in (tmp_path / "cachedemo-1.0.dist-info").iterdir():
        entry.unlink()
    (tmp_path / "cachedemo-1.0.dist-info").rmdir()
    _bump(tmp_path)
    assert not any(p["name"] == "cachedemo" for p in env._installed_packages())


def test_a_new_sys_path_entry_with_packages_is_seen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env._installed_packages()
    _dist(tmp_path, "cachedemo", "3.1")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert any(p["name"] == "cachedemo" for p in env._installed_packages())


def test_one_callers_edit_does_not_reach_the_next() -> None:
    first = env._installed_packages()
    assert first, "the test environment has packages"
    first[0]["version"] = "tampered"
    first.pop()
    again = env._installed_packages()
    assert all(p["version"] != "tampered" for p in again)
    assert len(again) == len(first) + 1


def test_the_list_is_sorted_and_complete_as_before() -> None:
    expected = sorted(
        {
            (str(d.metadata.get("Name", "")), str(d.metadata.get("Version", "") or "unknown"))
            for d in importlib.metadata.distributions()
            if d.metadata.get("Name", "")
        },
        key=lambda p: (p[0].lower(), p[1]),
    )
    got = [(p["name"], p["version"]) for p in env._installed_packages()]
    assert got == sorted(got, key=lambda p: (p[0].lower(), p[1]))
    assert set(got) == set(expected)
    assert sys.path  # the fingerprint has something to look at
