"""One process never holds two open stores on one file.

Kuzu's file lock keeps other processes out, not this one. Two stores open on one file
each write their own state at a checkpoint and damage it: a later process that opens the
file once can then be killed by SIGSEGV while closing it, or not open it at all.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

pytest.importorskip("kuzu")

from novafabric.kg.store import KGStore, StoreAlreadyOpenError  # noqa: E402


@pytest.mark.parametrize("read_only", [False, True])
def test_a_second_open_is_refused_and_the_first_store_still_works(
    tmp_path: Path, read_only: bool
) -> None:
    path = tmp_path / "g.kuzu"
    store = KGStore(path)
    store.init_schema()
    with pytest.raises(StoreAlreadyOpenError, match="already open in this process"):
        KGStore(path, read_only=read_only)
    store.merge_agent("a")
    store.close()

    again = KGStore(path)
    assert again.get_node_counts()["Agent"] == 1
    again.close()


def test_another_name_of_the_same_file_is_the_same_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = KGStore(tmp_path / "g.kuzu")
    (tmp_path / "link").symlink_to(tmp_path)
    monkeypatch.chdir(tmp_path)
    for name in (tmp_path / "link" / "g.kuzu", Path("g.kuzu"), os.fspath(tmp_path / "g.kuzu")):
        with pytest.raises(StoreAlreadyOpenError):
            KGStore(name)
    store.close()


def test_a_store_that_is_closed_or_dropped_or_never_opened_blocks_nothing(tmp_path: Path) -> None:
    path = tmp_path / "g.kuzu"
    store = KGStore(path)
    other = KGStore(tmp_path / "other.kuzu")
    store.close()
    second = KGStore(path)
    store.close()  # a second close does not release the store opened since
    with pytest.raises(StoreAlreadyOpenError):
        KGStore(path)
    del second  # never closed: Kuzu closes it when it is dropped
    KGStore(path).close()
    other.close()

    damaged = tmp_path / "damaged.kuzu"
    damaged.write_bytes(b"not a store" * 1000)
    for _ in range(2):
        with pytest.raises(RuntimeError) as info:
            KGStore(damaged)
        assert not isinstance(info.value, StoreAlreadyOpenError)


def test_of_two_threads_one_opens_the_store(tmp_path: Path) -> None:
    ready = threading.Barrier(4)
    opened: list[KGStore] = []
    refused: list[Exception] = []

    def run() -> None:
        ready.wait()
        try:
            opened.append(KGStore(tmp_path / "g.kuzu"))
        except StoreAlreadyOpenError as exc:
            refused.append(exc)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert (len(opened), len(refused)) == (1, 3)
    opened[0].close()
