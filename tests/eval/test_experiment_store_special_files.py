"""A FIFO or device in the experiment store is refused, not waited on (review follow-up).

``save_experiment`` now creates records exclusively, but the read side still used
``Path.read_text``: ``list_experiments`` parses every ``*.json`` entry, so a FIFO
named ``<id>.json`` blocked ``nova experiment list`` forever and a link to
``/dev/zero`` read until memory ran out. ``load_experiment`` also accepted an
explicit path. The record is now opened non-blocking and must be a regular file
(a link to one still works); anything else is a named ``ExperimentError``.

No test reads ``/dev/zero``. The FIFO test runs the listing in a daemon thread with
a deadline, so a regression fails instead of hanging the suite.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path

import pytest

from novafabric.eval.experiment import ExperimentError, list_experiments, load_experiment

_FIXTURE = (
    Path(__file__).parents[2]
    / "tests"
    / "fixtures"
    / "spec"
    / "dataset-experiment"
    / "experiment-valid-running.json"
)
_DEADLINE_S = 10.0

needs_fifo = pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs on this platform")


def _release_fifo_reader(fifo: Path) -> None:
    try:
        fd = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
    except OSError:  # no reader waiting: nothing to release
        return
    os.close(fd)


@needs_fifo
def test_a_fifo_in_the_store_fails_the_listing_without_waiting(tmp_path: Path) -> None:
    fifo = tmp_path / "01HZ8T0A00YZ2K7N9DPBYK2W01.json"
    os.mkfifo(fifo)
    outcome: dict[str, BaseException | None] = {"raised": None}

    def run() -> None:
        try:
            list_experiments(tmp_path)
        except BaseException as exc:  # noqa: BLE001 - reported to the test
            outcome["raised"] = exc

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(_DEADLINE_S)
    finished = not worker.is_alive()
    _release_fifo_reader(fifo)

    assert finished, "list_experiments blocked on a FIFO"
    assert isinstance(outcome["raised"], ExperimentError)
    assert "not a regular file" in str(outcome["raised"])


def test_a_link_to_a_device_is_refused(tmp_path: Path) -> None:
    devnull = Path(os.devnull)
    if not devnull.exists() or devnull.is_file():
        pytest.skip("no character device at os.devnull")
    (tmp_path / "01HZ8T0A00YZ2K7N9DPBYK2W01.json").symlink_to(devnull)
    with pytest.raises(ExperimentError, match="not a regular file"):
        list_experiments(tmp_path)


def test_a_directory_named_like_a_record_is_a_named_error(tmp_path: Path) -> None:
    (tmp_path / "01HZ8T0A00YZ2K7N9DPBYK2W01.json").mkdir()
    with pytest.raises(ExperimentError):
        list_experiments(tmp_path)


def test_a_regular_record_and_a_link_to_one_still_load(tmp_path: Path) -> None:
    real = tmp_path / "elsewhere" / "record.json"
    real.parent.mkdir()
    shutil.copyfile(_FIXTURE, real)
    store = tmp_path / "store"
    store.mkdir()
    (store / "linked.json").symlink_to(real)

    assert load_experiment(str(real)).status == "running"
    listed = list_experiments(store)
    assert [e.status for e in listed] == ["running"]
