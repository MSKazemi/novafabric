"""Two places where capture swallowed a failure and left no trace of what was lost."""
from __future__ import annotations

import importlib.metadata
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture import env, hooks
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.event_recorder import EventRecorder, set_current_recorder
from novafabric.capture.hooks import _deferred, _fail_open, _import_watch

_SECRET = "text-an-exception-message-may-quote"


class _Dist:
    def __init__(self, name: str) -> None:
        self.metadata = {"Name": name, "Version": "1.0"}


class _BrokenDist:
    @property
    def metadata(self) -> Any:
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, _SECRET)


def test_one_unreadable_distribution_does_not_drop_the_rest(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(
        importlib.metadata,
        "distributions",
        lambda: iter([_Dist("alpha"), _BrokenDist(), _Dist("omega")]),
    )

    with caplog.at_level(logging.WARNING, logger="novafabric.capture.env"):
        packages = env._read_installed_packages()

    assert [p["name"] for p in packages] == ["alpha", "omega"]
    assert "1 installed distribution" in caplog.text
    assert "UnicodeDecodeError" in caplog.text
    assert _SECRET not in caplog.text


def test_a_failed_package_listing_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _listing() -> Iterator[_Dist]:
        yield _Dist("alpha")
        raise OSError(_SECRET)

    monkeypatch.setattr(importlib.metadata, "distributions", _listing)

    with caplog.at_level(logging.WARNING, logger="novafabric.capture.env"):
        packages = env._read_installed_packages()

    assert [p["name"] for p in packages] == ["alpha"]
    assert "incomplete" in caplog.text
    assert "OSError" in caplog.text
    assert _SECRET not in caplog.text


@pytest.fixture()
def recorder(tmp_path: Path) -> Iterator[EventRecorder]:
    _deferred._reset_for_testing()
    _fail_open._warned.clear()
    active = EventRecorder(tmp_path, "run-1", "capsule-1")
    set_current_recorder(active)
    yield active
    set_current_recorder(None)
    _fail_open._warned.clear()
    _deferred._reset_for_testing()


def _failing_hook(_module: object) -> None:
    raise RuntimeError(_SECRET)


def test_a_hook_that_fails_on_a_later_import_is_counted(
    recorder: EventRecorder,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    (tmp_path / "late_tool_sdk.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    _deferred.register_post_import_hook("late_tool_sdk", _failing_hook)

    try:
        with caplog.at_level(logging.WARNING):
            import late_tool_sdk  # type: ignore[import-not-found]

        assert late_tool_sdk.VALUE == 1  # the workload's import goes on
    finally:
        sys.modules.pop("late_tool_sdk", None)
    assert recorder.drop_counts == {"tool-calls.jsonl": 1}
    assert "late_tool_sdk" in caplog.text
    assert _SECRET not in caplog.text


def test_a_hook_that_fails_on_an_imported_module_is_counted(
    recorder: EventRecorder, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _deferred.register_post_import_hook("sys", _failing_hook)

    assert recorder.drop_counts == {"tool-calls.jsonl": 1}
    assert _SECRET not in caplog.text


def test_a_hook_that_does_not_uninstall_is_logged(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _Stuck:
        def uninstall(self) -> None:
            raise RuntimeError(_SECRET)

    monkeypatch.setattr(hooks, "_installed", [_Stuck()])
    monkeypatch.setattr(hooks, "_recorder_set_by_install", None)

    with caplog.at_level(logging.WARNING, logger="novafabric.capture.hooks"):
        hooks._remove_layer()

    assert "did not uninstall (RuntimeError)" in caplog.text
    assert _SECRET not in caplog.text


_FAILING_HOOK = f"""
class Hook:
    def __init__(self, writer, parent_span_id):
        pass
    def install(self):
        raise RuntimeError({_SECRET!r})
    def uninstall(self):
        pass
"""


@pytest.mark.parametrize(
    ("case", "hook_source"),
    [
        ("imported_later", _FAILING_HOOK),
        ("already_imported", _FAILING_HOOK),
        ("imports_not_watched", _FAILING_HOOK),
        ("hook_module_broken", f"raise ImportError({_SECRET!r})\n"),
    ],
    ids=["imported_later", "already_imported", "imports_not_watched", "hook_module_broken"],
)
def test_a_tool_hook_that_fails_to_install_with_fast_emit_is_counted(
    case: str,
    hook_source: str,
    recorder: EventRecorder,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sdk, hook = f"sdk_{case}", f"hook_{case}"
    (tmp_path / f"{sdk}.py").write_text("VALUE = 1\n")
    (tmp_path / f"{hook}.py").write_text(hook_source)
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(hooks, "_BUILT_IN_HOOKS", ((sdk, hook, "Hook"),))
    if case == "imports_not_watched":
        monkeypatch.setattr(hooks, "_can_watch_imports", lambda: False)
    writer = CapsuleWriter("run", tmp_path)
    writer.open()

    try:
        if case == "already_imported":
            importlib.import_module(sdk)
        with caplog.at_level(logging.WARNING):
            hooks.install_all_deferred(writer, parent_span_id="0" * 16)
            assert importlib.import_module(sdk).VALUE == 1  # the workload goes on
    finally:
        hooks.uninstall_all()
        _import_watch._reset_for_testing()
        sys.modules.pop(sdk, None)
        sys.modules.pop(hook, None)

    assert recorder.drop_counts == {"tool-calls.jsonl": 1}
    assert sdk in caplog.text
    assert _SECRET not in caplog.text
