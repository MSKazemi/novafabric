"""``serve.audit.tail_lines`` with a :class:`TailBudget`: a byte-bounded tail read.

The budget caps how far back from the end a read goes, whatever the caller
asks for, and ``budget.cut`` says when the window ran out with older bytes
unread — never set when the caller stopped early or the whole file fit.
"""

from __future__ import annotations

from pathlib import Path

from novafabric.serve.audit import TailBudget, tail_lines


def _lines(path: Path, lines: list[bytes]) -> None:
    path.write_bytes(b"".join(line + b"\n" for line in lines))


def test_whole_file_inside_the_window_is_read_and_not_cut(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    _lines(p, [b"a", b"b", b"c"])
    budget = TailBudget(max_bytes=1024)
    assert [line for _, line in tail_lines(p, budget=budget)] == [b"c", b"b", b"a"]
    assert budget.cut is False


def test_only_lines_wholly_inside_the_window_are_yielded(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    old = b"o" * 100
    _lines(p, [old, b"new-1", b"new-2"])
    # Window: the last 14 bytes are the last byte of `old`, its newline and
    # "new-1\nnew-2\n" (12); `old` straddles the window's start, so it is dropped.
    budget = TailBudget(max_bytes=14)
    got = [line for _, line in tail_lines(p, block_size=4, budget=budget)]
    assert got == [b"new-2", b"new-1"]
    assert budget.cut is True


def test_one_enormous_line_beyond_the_window_yields_nothing_and_is_cut(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    p.write_bytes(b"z" * 100_000)  # no newline at all
    budget = TailBudget(max_bytes=4096)
    assert list(tail_lines(p, block_size=1024, budget=budget)) == []
    assert budget.cut is True


def test_offsets_inside_the_window_match_an_unbounded_read(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    _lines(p, [f"line-{i:03d}".encode() for i in range(200)])
    unbounded = list(tail_lines(p, block_size=64))
    bounded = list(tail_lines(p, block_size=64, budget=TailBudget(max_bytes=300)))
    assert bounded == unbounded[: len(bounded)]
    assert 0 < len(bounded) < len(unbounded)


def test_an_early_stop_never_reports_a_cut(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    _lines(p, [b"x" * 50 for _ in range(100)])
    budget = TailBudget(max_bytes=200)
    gen = tail_lines(p, block_size=64, budget=budget)
    next(gen)
    gen.close()
    assert budget.cut is False


def test_no_budget_reads_everything(tmp_path: Path) -> None:
    p = tmp_path / "log.jsonl"
    _lines(p, [b"1", b"2", b"3"])
    assert [line for _, line in tail_lines(p)] == [b"3", b"2", b"1"]


def test_a_missing_file_yields_nothing_and_is_not_cut(tmp_path: Path) -> None:
    budget = TailBudget(max_bytes=10)
    assert list(tail_lines(tmp_path / "absent.jsonl", budget=budget)) == []
    assert budget.cut is False
