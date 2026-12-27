"""A library that raises while its capture hook is installed loses only its own recording.

Installing a hook imports the library it patches, and a library can raise any exception
on import. Every test puts a made-up library that does so in front of the real hooks.
"""
from __future__ import annotations

import contextvars
import importlib
import json
import logging
import sys
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture import _locks, hooks
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._plugin import (
    DiscoveredHook,
    HookPluginInfo,
    install_discovered_plugins,
)
from novafabric.capture.hooks._url_registry import UrlRegistryError
from novafabric.capture.hooks._urllib import UrllibHook
from novafabric.sdk import agent

_DETAIL = "detail-from-inside-the-library"
_SPAN = "0" * 16

#: A hook that patches one thing, then imports its library: what fails half way.
_HOOK_SOURCE = """
import importlib
import types

TARGET = types.SimpleNamespace(call="original")


class Hook:
    def __init__(self, writer, parent_span_id):
        pass

    def install(self):
        TARGET.call = "patched"
        importlib.import_module("{sdk}")

    def uninstall(self):
        TARGET.call = "original"
"""


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv(hooks.STRICT_ENV_VAR, raising=False)
    monkeypatch.setattr(hooks, "_warned_hooks", set())
    hooks.uninstall_all()
    yield
    hooks.uninstall_all()


@pytest.fixture
def broken_library(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[[str], str]]:
    """Add a library that raises *statement* on import, and its hook, before the real ones.

    Returns the name of the hook module, whose ``TARGET`` stands for what it patches.
    """
    added: list[str] = []

    def add(statement: str) -> str:
        sdk, hook = f"broken_sdk_{len(added)}", f"broken_hook_{len(added)}"
        lib = tmp_path / "lib"
        lib.mkdir(exist_ok=True)
        (lib / f"{sdk}.py").write_text(statement + "\n")
        (lib / f"{hook}.py").write_text(_HOOK_SOURCE.format(sdk=sdk))
        monkeypatch.syspath_prepend(str(lib))
        importlib.invalidate_caches()
        monkeypatch.setattr(
            hooks, "_BUILT_IN_HOOKS", ((sdk, hook, "Hook"), *hooks._BUILT_IN_HOOKS)
        )
        added.extend((sdk, hook))
        return hook

    yield add
    for name in added:
        sys.modules.pop(name, None)


def _writer(root: Path, run_id: str) -> CapsuleWriter:
    writer = CapsuleWriter(run_id=run_id, base_dir=root)
    writer.open()
    return writer


def _installed_names() -> set[str]:
    return {type(hook).__name__ for hook in hooks._installed}


@pytest.mark.parametrize("error", ["TypeError", "RuntimeError"])
def test_agent_call_runs_and_the_capsule_says_a_recording_is_missing(
    error: str,
    broken_library: Callable[[str], str],
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    hook = broken_library(f"raise {error}({_DETAIL!r})")
    ran: list[int] = []

    @agent("a", "1", capsule_dir=tmp_path / "store")
    def work() -> int:
        ran.append(1)
        return 7

    with caplog.at_level(logging.WARNING, logger="novafabric.capture"):
        assert work() == 7

    assert ran == [1]
    assert sys.modules[hook].TARGET.call == "original"
    [capsule] = (tmp_path / "store").iterdir()
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["status"] == "success"
    assert manifest["metadata"]["wire_capture"] == "scoped-truncated"
    health = json.loads((capsule / "capture-health.json").read_text())
    assert health["dropped_events"] == {"tool-calls.jsonl": 1}
    replayability = json.loads((capsule / "replayability.json").read_text())
    assert "tool_call_not_recorded" in {r["code"] for r in replayability["reasons"]}
    assert error in caplog.text
    assert _DETAIL not in caplog.text


def test_the_other_hooks_are_still_installed(
    broken_library: Callable[[str], str], tmp_path: Path
) -> None:
    broken_library(f"raise TypeError({_DETAIL!r})")
    token = hooks.install_all(_writer(tmp_path, "run"), _SPAN)

    assert {"Hook", "HttpxHook"} & _installed_names() == {"HttpxHook"}
    assert hooks.wire_capture_state(token) == "scoped-truncated"


def test_a_capture_that_joins_the_layer_is_marked_too(
    broken_library: Callable[[str], str], tmp_path: Path
) -> None:
    broken_library(f"raise TypeError({_DETAIL!r})")
    first = hooks.install_all(_writer(tmp_path, "one"), _SPAN)
    other = contextvars.Context()
    second = other.run(hooks.install_all, _writer(tmp_path, "two"), _SPAN)

    assert other.run(hooks.wire_capture_state, second) == "scoped-truncated"
    assert hooks.wire_capture_state(first) == "scoped-truncated"
    other.run(hooks.uninstall_all, second)


def test_the_next_layer_starts_without_the_earlier_failure(
    broken_library: Callable[[str], str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = hooks._BUILT_IN_HOOKS
    broken_library(f"raise TypeError({_DETAIL!r})")
    hooks.uninstall_all(hooks.install_all(_writer(tmp_path, "one"), _SPAN))
    monkeypatch.setattr(hooks, "_BUILT_IN_HOOKS", real)

    token = hooks.install_all(_writer(tmp_path, "two"), _SPAN)

    assert hooks.wire_capture_state(token) == "installed"


@pytest.mark.parametrize(
    ("statement", "raised"),
    [
        ("raise KeyboardInterrupt", KeyboardInterrupt),
        ("raise SystemExit(3)", SystemExit),
        (
            "from novafabric.capture.hooks import ConcurrentCaptureRefused\n"
            "raise ConcurrentCaptureRefused('refused')",
            hooks.ConcurrentCaptureRefused,
        ),
    ],
    ids=["interrupt", "exit", "refused"],
)
def test_what_is_not_a_library_error_is_raised_and_leaves_nothing_installed(
    statement: str,
    raised: type[BaseException],
    broken_library: Callable[[str], str],
    tmp_path: Path,
) -> None:
    hook = broken_library(statement)

    with pytest.raises(raised):
        hooks.install_all(_writer(tmp_path, "run"), _SPAN)
    # The release may still be on the worker thread.
    assert _locks.drain_deferred(10.0)

    assert sys.modules[hook].TARGET.call == "original"
    assert hooks._installed == []
    assert hooks.current_hook_owner() is None


def test_a_malformed_url_registry_still_fails_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "url_registry.yaml"
    registry.write_text("patterns: [unclosed")
    monkeypatch.setenv("NOVAFABRIC_URL_REGISTRY", str(registry))

    with pytest.raises(UrlRegistryError, match="url_registry.yaml"):
        hooks.install_all(_writer(tmp_path, "run"), _SPAN)
    assert _locks.drain_deferred(10.0)

    assert hooks._installed == []
    assert hooks.current_hook_owner() is None


def test_a_plugin_that_raises_half_way_is_uninstalled(tmp_path: Path) -> None:
    state: list[str] = []

    class Plugin:
        def __init__(self, writer: Any, parent_span_id: str) -> None:
            pass

        def install(self) -> None:
            state.append("patched")
            raise TypeError(_DETAIL)

        def uninstall(self) -> None:
            state.remove("patched")

    found = DiscoveredHook(info=HookPluginInfo(name="p"), cls=Plugin, entry_point_value="x")

    assert install_discovered_plugins(
        _writer(tmp_path, "run"), _SPAN, discovered=[found]
    ) == []
    assert state == []


def test_urllib_hook_installed_half_way_leaves_the_redirect_method_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redirect = urllib.request.HTTPRedirectHandler.redirect_request
    do_open = urllib.request.AbstractHTTPHandler.do_open
    monkeypatch.setattr(urllib.request.AbstractHTTPHandler, "do_open", do_open)
    hook = UrllibHook(writer=None, parent_span_id=_SPAN)  # type: ignore[arg-type]
    hook._original_do_open = do_open  # the first of its two patches was made

    hook.uninstall()

    assert urllib.request.HTTPRedirectHandler.redirect_request is redirect


def test_a_plugin_that_does_not_install_marks_the_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Plugin:
        def __init__(self, writer: object, parent_span_id: str) -> None:
            pass

        def install(self) -> None:
            raise TypeError(_DETAIL)

        def uninstall(self) -> None:
            pass

    found = DiscoveredHook(info=HookPluginInfo(name="p"), cls=Plugin, entry_point_value="x")
    monkeypatch.setattr(
        "novafabric.capture.hooks._plugin.discover_plugin_hooks", lambda: [found]
    )

    token = hooks.install_all(_writer(tmp_path, "run"), _SPAN)

    assert hooks.wire_capture_state(token) == "scoped-truncated"


@pytest.mark.parametrize(("installed", "state"), [(True, "scoped-truncated"), (False, "installed")])
def test_an_import_error_the_hook_catches_itself_marks_the_capture(
    installed: bool, state: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only for the installed SDK: a module of the workload's own with that name is left."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "half_sdk.py").write_text("raise ImportError('missing dependency')\n")
    (lib / "half_hook.py").write_text(
        "class Hook:\n"
        "    def __init__(self, writer, parent_span_id):\n"
        "        pass\n\n"
        "    def install(self):\n"
        "        try:\n"
        "            import half_sdk  # noqa: F401\n"
        "        except ImportError:\n"
        "            return\n\n"
        "    def uninstall(self):\n"
        "        pass\n"
    )
    monkeypatch.syspath_prepend(str(lib))
    importlib.invalidate_caches()
    monkeypatch.setattr(
        hooks, "_BUILT_IN_HOOKS", (("half_sdk", "half_hook", "Hook"), *hooks._BUILT_IN_HOOKS)
    )
    monkeypatch.setitem(hooks._PATCHED_METHOD, "half_sdk", ("half_sdk", "Client", "send"))
    monkeypatch.setattr(
        hooks, "_in_distribution", lambda sdk, file: installed and sdk == "half_sdk"
    )

    try:
        token = hooks.install_all(_writer(tmp_path, "run"), _SPAN)

        assert hooks.wire_capture_state(token) == state
    finally:
        sys.modules.pop("half_hook", None)
