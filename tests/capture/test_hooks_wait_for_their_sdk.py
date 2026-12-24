"""``nova capture --fast-emit`` patches an SDK when the workload imports it, and never imports one.

The default imports each installed SDK to patch it (openai, mcp, requests, aiohttp ...):
seconds of CPU for ``python -c pass``. These tests name the modules that must stay out,
and check that a call is still recorded, once, however its library came to be imported.
"""

from __future__ import annotations

import functools
import importlib
import importlib.machinery
import importlib.util
import json
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from novafabric.capture import hooks
from novafabric.capture.hooks import _import_watch
from novafabric.capture.orchestrator import CaptureOrchestrator

#: Third-party packages nothing of ours needs in a child that imports nothing.
_NOT_OURS = frozenset(
    {
        "openai", "anthropic", "mcp", "requests", "httpx", "httpx2", "aiohttp", "urllib3",
        "agents", "langchain_core", "boto3", "botocore", "networkx", "jsonschema",
        "cryptography", "typer", "rich", "uvicorn", "starlette", "fastapi", "numpy", "pandas",
    }
)

#: Sends one model call over httpx with no network. ``n`` tells the calls apart.
_CALL = """
def call(httpx, n):
    reply = {"id": "c", "object": "chat.completion", "created": 1, "model": f"m{n}",
             "choices": [{"index": 0, "finish_reason": "stop",
                          "message": {"role": "assistant", "content": "hi"}}],
             "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=reply))
    with httpx.Client(transport=transport) as client:
        client.post("https://api.openai.com/v1/chat/completions",
                    json={"model": f"m{n}", "messages": [{"role": "user", "content": "q"}]})
"""


def _capture(tmp_path: Path, body: str, fast_emit: bool = True) -> Path:
    script = tmp_path / "workload.py"
    script.write_text(_CALL + textwrap.dedent(body))
    orchestrator = CaptureOrchestrator(base_dir=tmp_path / "runs", fast_emit=fast_emit)
    result = orchestrator.run([sys.executable, str(script)])
    stderr = result.capsule_dir / "outputs" / "stderr.txt"
    assert result.exit_code == 0, stderr.read_text() if stderr.exists() else ""
    return result.capsule_dir


def _models(capsule: Path) -> list[str]:
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line)["gen_ai.request.model"] for line in lines]


@pytest.mark.parametrize("fast_emit", [False, True])
def test_only_fast_emit_replaces_functions_of_importlib(tmp_path: Path, fast_emit: bool) -> None:
    out = tmp_path / "replaced.json"
    capsule = _capture(
        tmp_path,
        f"""
        import importlib, json
        import httpx
        call(httpx, 1)
        functions = (importlib._bootstrap._load_unlocked,
                     importlib._bootstrap_external._LoaderBasics.exec_module)
        with open({str(out)!r}, "w") as f:
            json.dump([hasattr(function, "__wrapped__") for function in functions], f)
        """,
        fast_emit,
    )
    assert json.loads(out.read_text()) == [fast_emit, fast_emit]
    assert _models(capsule) == ["m1"]


def test_a_child_that_imports_nothing_loads_no_sdk(tmp_path: Path) -> None:
    out = tmp_path / "modules.json"
    _capture(
        tmp_path,
        f"""
        import json, sys
        with open({str(out)!r}, "w") as f:
            json.dump(sorted(sys.modules), f)
        """,
    )
    loaded = set(json.loads(out.read_text()))
    assert "novafabric.capture.hooks._import_watch" in loaded  # the hooks wait
    assert loaded & _NOT_OURS == set()
    assert "google.adk" not in loaded


@pytest.mark.parametrize(
    "body",
    [
        "import httpx\ncall(httpx, 1)",
        # On a thread, and used on another.
        """
        import importlib, threading
        def load():
            global lib
            lib = importlib.import_module("httpx")
        for work in (load, lambda: call(lib, 1)):
            t = threading.Thread(target=work)
            t.start()
            t.join()
        """,
        # Looked for first, without importing it.
        "import importlib.util\nassert importlib.util.find_spec('httpx')\nimport httpx\ncall(httpx, 1)",
        # Reloaded: the same classes, patched once.
        "import httpx, importlib\nimportlib.reload(httpx)\ncall(httpx, 1)",
        # Only the package was forgotten: a new module object around the same classes.
        "import sys, httpx\ndel sys.modules['httpx']\nimport httpx\ncall(httpx, 1)",
        # Loaded by importlib's LazyLoader, at the first attribute access.
        """
        import importlib.util, sys
        spec = importlib.util.find_spec("httpx")
        spec.loader = importlib.util.LazyLoader(spec.loader)
        httpx = importlib.util.module_from_spec(spec)
        sys.modules["httpx"] = httpx
        spec.loader.exec_module(httpx)
        call(httpx, 1)
        """,
        # Executed by the program itself, as importlib's documentation shows it.
        """
        import importlib.util, sys
        spec = importlib.util.find_spec("httpx")
        httpx = importlib.util.module_from_spec(spec)
        sys.modules["httpx"] = httpx
        spec.loader.exec_module(httpx)
        call(httpx, 1)
        """,
        # Found by a finder in front of every other, which answers from PathFinder.
        """
        import sys
        from importlib.machinery import PathFinder
        class Front:
            find_spec = staticmethod(lambda *a: PathFinder.find_spec(*a))
        sys.meta_path.insert(0, Front)
        import httpx
        call(httpx, 1)
        """,
        # The same, and lazy.
        """
        import importlib.util, sys
        from importlib.machinery import PathFinder
        spec = PathFinder.find_spec("httpx")
        spec.loader = importlib.util.LazyLoader(spec.loader)
        httpx = importlib.util.module_from_spec(spec)
        sys.modules["httpx"] = httpx
        spec.loader.exec_module(httpx)
        call(httpx, 1)
        """,
        # The workload put the finders back as Python starts with them.
        """
        import sys
        from importlib.machinery import BuiltinImporter, FrozenImporter, PathFinder
        sys.meta_path[:] = [BuiltinImporter, FrozenImporter, PathFinder]
        import httpx
        call(httpx, 1)
        """,
        # A loader with only load_module (deprecated, and still valid).
        """
        import importlib.machinery, importlib.util, sys
        class Legacy:
            def __init__(self, real):
                self.real = real
            def load_module(self, name):
                spec = importlib.util.spec_from_file_location(name, self.real.path)
                module = sys.modules[name] = importlib.util.module_from_spec(spec)
                exec(compile(open(self.real.path).read(), self.real.path, "exec"), vars(module))
                return module
        class Finder:
            @staticmethod
            def find_spec(name, path=None, target=None):
                spec = importlib.machinery.PathFinder.find_spec(name, path)
                if name == "httpx":
                    spec.loader = Legacy(spec.loader)
                return spec
        sys.meta_path.insert(0, Finder)
        import httpx
        call(httpx, 1)
        """,
    ],
    ids=[
        "plain", "thread", "probed", "reloaded", "package-evicted", "lazy-loader",
        "executed-by-hand", "finder-in-front", "lazy-past-the-finders", "meta-path-reset",
        "load-module-only",
    ],
)
def test_a_call_is_recorded_once_however_the_library_was_imported(
    tmp_path: Path, body: str
) -> None:
    capsule = _capture(tmp_path, body)
    assert _models(capsule) == ["m1"]
    assert not (capsule / "capture-health.json").exists()


def test_a_library_imported_again_from_scratch_is_patched_again(tmp_path: Path) -> None:
    """``mock.patch.dict(sys.modules)`` forgets what was first imported inside it."""
    capsule = _capture(
        tmp_path,
        """
        import sys
        from unittest import mock
        with mock.patch.dict(sys.modules):
            import httpx as first
            call(first, 1)
        import httpx as second
        assert second.Client is not first.Client
        call(second, 2)
        call(first, 3)
        """,
    )
    assert _models(capsule) == ["m1", "m2", "m3"]


def test_every_sdk_executed_by_hand_is_patched(tmp_path: Path) -> None:
    out = tmp_path / "patched.json"
    capsule = _capture(
        tmp_path,
        f"""
        import importlib.util, json, sys
        from novafabric.capture import hooks
        found = {{}}
        for name in ("openai", "requests", "aiohttp", "urllib3", "mcp", "httpx"):
            spec = importlib.util.find_spec(name)
            if spec is None:
                continue
            sys.modules[name] = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(sys.modules[name])
            found[name] = hooks._is_patched(name)
        with open({str(out)!r}, "w") as f:
            json.dump(found, f)
        """,
    )
    found = json.loads(out.read_text())
    assert found == dict.fromkeys(found, True)
    assert {"requests", "httpx"} <= set(found)
    assert not (capsule / "capture-health.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        # Its code is run with exec, which no part of importlib sees: patched at the next
        # import, and whether a call came before that is not known.
        """
        import importlib.util, sys
        spec = importlib.util.find_spec("httpx")
        httpx = sys.modules["httpx"] = importlib.util.module_from_spec(spec)
        exec(spec.loader.get_code("httpx"), vars(httpx))
        call(httpx, 1)
        """,
        # Something took the patch off again.
        """
        import httpx
        call(httpx, 1)
        httpx.Client.send = httpx.Client.send.__wrapped__
        call(httpx, 2)
        """,
    ],
    ids=["patched-late", "patch-taken-off"],
)
def test_an_sdk_used_without_its_hook_leaves_a_gap(tmp_path: Path, body: str) -> None:
    capsule = _capture(tmp_path, body)
    assert _models(capsule) == ["m1"]
    health = json.loads((capsule / "capture-health.json").read_text())
    assert health["dropped_events"] == {"model-calls.jsonl": 1}


@pytest.mark.parametrize(
    "body",
    [
        # The user's own package and module, named as an SDK is.
        """
        import pathlib, sys
        mine = pathlib.Path(__file__).parent / "mine"
        (mine / "mcp").mkdir(parents=True)
        (mine / "mcp" / "__init__.py").write_text("X = 1")
        (mine / "requests.py").write_text("def get(): return 1")
        sys.path.insert(0, str(mine))
        import mcp, requests
        assert mcp.X == requests.get() == 1
        """,
        # A test suite's stand-in, with a spec.
        """
        import importlib.util, sys
        from importlib.machinery import ModuleSpec
        openai = importlib.util.module_from_spec(ModuleSpec("openai", None))
        openai.OpenAI = object
        sys.modules["openai"] = openai
        import json.tool
        """,
    ],
    ids=["own-modules", "stand-in"],
)
def test_a_module_that_only_has_an_sdks_name_leaves_no_gap(tmp_path: Path, body: str) -> None:
    capsule = _capture(tmp_path, body)
    assert not (capsule / "capture-health.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        # The workload replaced the method, for example with a mock it never took off.
        "import requests\nrequests.Session.send = lambda self, *a, **k: None",
        # A version of the SDK without the class the hook patches.
        """
        import requests
        del requests.Session
        """,
    ],
    ids=["method-replaced", "class-moved"],
)
def test_the_sdk_itself_without_its_hook_leaves_a_gap(tmp_path: Path, body: str) -> None:
    pytest.importorskip("requests")
    capsule = _capture(tmp_path, body)
    health = json.loads((capsule / "capture-health.json").read_text())
    assert health["dropped_events"] == {"model-calls.jsonl": 1}


def test_an_sdk_is_imported_at_startup_when_importlib_cannot_be_watched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from novafabric.capture.capsule import CapsuleWriter

    _import_watch._reset_for_testing()
    bootstrap: Any = importlib._bootstrap  # type: ignore[attr-defined]
    # Still works, but is not the function we know how to replace.
    monkeypatch.setattr(bootstrap, "_load_unlocked", functools.partial(bootstrap._load_unlocked))
    before = httpx.Client.send
    writer = CapsuleWriter("run", tmp_path)
    writer.open()
    token = hooks.install_all(writer=writer, parent_span_id="p" * 16, process_wide=True)
    try:
        assert not hooks._deferred_layer
        assert httpx.Client.send is not before
    finally:
        hooks.uninstall_all(token)


def test_a_hook_that_cannot_patch_its_sdk_is_counted(tmp_path: Path) -> None:
    capsule = _capture(
        tmp_path,
        """
        from novafabric.capture.hooks import _httpx
        def broken(self):
            raise RuntimeError("cannot patch")
        _httpx.HttpxHook.install = broken
        import httpx
        call(httpx, 1)
        """,
    )
    health = json.loads((capsule / "capture-health.json").read_text())
    assert health["dropped_events"] == {"model-calls.jsonl": 1}


def test_an_sdk_imported_before_the_hooks_is_patched_at_once(tmp_path: Path) -> None:
    import httpx

    from novafabric.capture.capsule import CapsuleWriter

    before = httpx.Client.send
    writer = CapsuleWriter("run", tmp_path)
    writer.open()
    token = hooks.install_all(writer=writer, parent_span_id="p" * 16, process_wide=True)
    try:
        assert httpx.Client.send is not before
    finally:
        hooks.uninstall_all(token)
    assert httpx.Client.send is before


def test_every_waiting_hook_says_which_method_it_patches() -> None:
    # These patch nothing: they register a sink with a NovaFabric module.
    sinks = {"novafabric.capture.record", "google.adk", "agents", "langchain_core"}
    assert set(hooks._PATCHED_METHOD) == {row[0] for row in hooks._BUILT_IN_HOOKS} - sinks


@pytest.mark.parametrize("sdk", sorted(hooks._PATCHED_METHOD))
def test_the_named_method_is_one_the_hook_patches(sdk: str) -> None:
    """A wrong name would patch a re-imported SDK twice, and record its calls twice."""
    where, class_name, _method = hooks._PATCHED_METHOD[sdk]
    try:
        importlib.import_module(where)
    except ImportError:
        pytest.skip(f"{sdk} is not installed")
    path, hook_name = next(row[1:] for row in hooks._BUILT_IN_HOOKS if row[0] == sdk)
    assert not hooks._is_patched(sdk)
    hook = getattr(importlib.import_module(path), hook_name)(writer=None, parent_span_id="")
    hook.install()
    try:
        assert hooks._is_patched(sdk), class_name
    finally:
        hook.uninstall()
    assert not hooks._is_patched(sdk)


# --------------------------------------------------------------------------- #
# Noticing the load, with once=False
# --------------------------------------------------------------------------- #


@pytest.fixture
def sdk_dir(tmp_path: Path) -> Iterator[Path]:
    """A directory on ``sys.path``; what is imported from it is forgotten afterwards."""
    known, meta_path = set(sys.modules), list(sys.meta_path)
    _import_watch._reset_for_testing()
    sys.path.insert(0, str(tmp_path))
    importlib.invalidate_caches()
    yield tmp_path
    sys.path.remove(str(tmp_path))
    _import_watch._reset_for_testing()
    sys.meta_path[:] = meta_path
    for name in set(sys.modules) - known:
        if name.startswith("wait_"):
            del sys.modules[name]


def _wait_for(name: str) -> list[ModuleType]:
    fired: list[ModuleType] = []
    _import_watch.register_post_import_hook(name, fired.append, once=False)
    return fired


def test_a_namespace_package_is_noticed(sdk_dir: Path) -> None:
    (sdk_dir / "wait_ns").mkdir()
    fired = _wait_for("wait_ns")
    importlib.import_module("wait_ns")
    assert fired == [sys.modules["wait_ns"]]


def test_a_callback_is_used_up_only_when_it_succeeds(sdk_dir: Path) -> None:
    """Loaded unseen and still empty, then complete: tried at each, and not in between."""
    for n in range(4):
        (sdk_dir / f"wait_tick{n}.py").write_text("")
    tries: list[bool] = []
    late: list[bool] = []

    def patch(module: ModuleType) -> bool:
        tries.append(hasattr(module, "Client"))
        return tries[-1]

    _import_watch.register_post_import_hook(
        "wait_half", patch, once=False, late=lambda: late.append(True)
    )
    module = sys.modules["wait_half"] = ModuleType("wait_half")
    module.__spec__ = importlib.machinery.ModuleSpec("wait_half", None)
    importlib.import_module("wait_tick0")
    importlib.import_module("wait_tick1")  # nothing new in it: not tried
    assert (tries, late) == ([False], [])
    module.Client = object  # type: ignore[attr-defined]
    importlib.import_module("wait_tick2")
    importlib.import_module("wait_tick3")
    assert (tries, late) == ([False, True], [True])


def test_an_sdk_still_being_executed_is_left_alone(sdk_dir: Path) -> None:
    """Its own imports end before its code does: a hook would find half of it."""
    (sdk_dir / "wait_inner.py").write_text("")
    (sdk_dir / "wait_outer.py").write_text("import wait_inner\nREADY = True\n")
    fired: list[bool] = []
    _import_watch.register_post_import_hook(
        "wait_outer", lambda m: fired.append(hasattr(m, "READY")), once=False
    )
    spec = importlib.util.find_spec("wait_outer")
    assert spec is not None and spec.loader is not None
    module = sys.modules["wait_outer"] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert fired == [True]


def test_what_a_callback_imports_is_handled_after_it_and_is_not_late(sdk_dir: Path) -> None:
    (sdk_dir / "wait_a.py").write_text("")
    (sdk_dir / "wait_b.py").write_text("")
    order: list[str] = []

    def patch_a(_module: ModuleType) -> bool:
        importlib.import_module("wait_b")
        order.append("a")
        return True

    late = functools.partial(order.append, "late")
    _import_watch.register_post_import_hook("wait_a", patch_a, once=False, late=late)
    _import_watch.register_post_import_hook(
        "wait_b", lambda _m: order.append("b"), once=False, late=late
    )
    importlib.import_module("wait_a")
    assert order == ["a", "b"]


def test_a_callback_can_reach_a_submodule_through_its_package(sdk_dir: Path) -> None:
    """Python binds it only after the load, and again for a new module object."""
    (sdk_dir / "wait_pkg").mkdir()
    (sdk_dir / "wait_pkg" / "__init__.py").write_text("")
    (sdk_dir / "wait_pkg" / "sub.py").write_text("")
    bound: list[bool] = []
    _import_watch.register_post_import_hook(
        "wait_pkg.sub", lambda m: bound.append(sys.modules["wait_pkg"].sub is m), once=False
    )
    importlib.import_module("wait_pkg.sub")
    del sys.modules["wait_pkg.sub"]
    importlib.import_module("wait_pkg.sub")
    assert bound == [True, True]


def test_two_copies_of_the_module_both_fire(sdk_dir: Path) -> None:
    """Evicted from ``sys.modules`` and imported anew, a second copy watches the same import."""
    (sdk_dir / "wait_two.py").write_text("")
    spec = importlib.util.find_spec(_import_watch.__name__)
    assert spec is not None and spec.loader is not None
    second = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(second)
    fired: list[str] = []
    _import_watch.register_post_import_hook("wait_two", lambda m: fired.append("first"))
    second.register_post_import_hook("wait_two", lambda m: fired.append("second"))
    try:
        importlib.import_module("wait_two")
        assert sorted(fired) == ["first", "second"]
    finally:
        second._reset_for_testing()


def test_a_reset_gives_importlib_its_functions_back(sdk_dir: Path) -> None:
    bootstrap: Any = importlib._bootstrap  # type: ignore[attr-defined]
    before = bootstrap._load_unlocked
    _wait_for("wait_reset")
    assert bootstrap._load_unlocked is not before
    _import_watch._reset_for_testing()
    assert bootstrap._load_unlocked is before


def test_imports_can_be_watched_on_this_python() -> None:
    """If this fails on a new Python, every SDK is imported at startup again."""
    assert _import_watch.can_watch()


def test_an_import_error_and_a_warning_look_as_they_do_without_us(sdk_dir: Path) -> None:
    (sdk_dir / "wait_error.py").write_text("raise RuntimeError('theirs')\n")
    (sdk_dir / "wait_warn.py").write_text(
        "import warnings\nwarnings.warn('old', DeprecationWarning, stacklevel=2)\n"
    )
    _wait_for("wait_error")
    with pytest.raises(RuntimeError, match="theirs") as failure:
        import wait_error  # type: ignore[import-not-found]  # noqa: F401
    files = [Path(entry.path).name for entry in failure.traceback]
    assert files == [Path(__file__).name, "wait_error.py"]
    with pytest.warns(DeprecationWarning) as caught:
        import wait_warn  # type: ignore[import-not-found]  # noqa: F401
    assert Path(caught[0].filename).name == Path(__file__).name


def test_a_missing_module_stays_missing_and_a_stand_in_does_not_count(sdk_dir: Path) -> None:
    (sdk_dir / "wait_next2.py").write_text("")
    fired = _wait_for("wait_absent")
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("wait_absent")
    sys.modules["wait_absent"] = ModuleType("wait_absent")  # a test double
    importlib.import_module("wait_next2")
    assert fired == []


def test_a_failed_import_is_tried_again(sdk_dir: Path) -> None:
    source = sdk_dir / "wait_broken.py"
    source.write_text("raise ImportError('half installed')\n")
    fired = _wait_for("wait_broken")
    with pytest.raises(ImportError, match="half installed"):
        importlib.import_module("wait_broken")
    assert fired == []
    source.write_text("VALUE = 'installed now'\n")
    importlib.invalidate_caches()
    importlib.import_module("wait_broken")
    assert len(fired) == 1


def test_the_module_sees_its_own_loader(sdk_dir: Path) -> None:
    (sdk_dir / "wait_loader.py").write_text("SEEN = type(__loader__), type(__spec__.loader)\n")
    fired = _wait_for("wait_loader")
    module = importlib.import_module("wait_loader")
    real = importlib.machinery.SourceFileLoader
    assert len(fired) == 1
    assert module.SEEN == (real, real)
    assert type(module.__loader__) is real
    assert module.__spec__ is not None and type(module.__spec__.loader) is real
