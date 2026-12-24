"""``nova capture`` patches an SDK when the workload imports it, and never imports one itself.

Every captured run used to import each installed SDK to patch it (openai, mcp, requests,
aiohttp ...): seconds of CPU for ``python -c pass``. These tests name the modules that
must stay out, and check that a call is still recorded, once, however its library came
to be imported.
"""

from __future__ import annotations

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
from novafabric.capture.hooks import _deferred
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


def _capture(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "workload.py"
    script.write_text(_CALL + textwrap.dedent(body))
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run([sys.executable, str(script)])
    stderr = result.capsule_dir / "outputs" / "stderr.txt"
    assert result.exit_code == 0, stderr.read_text() if stderr.exists() else ""
    return result.capsule_dir


def _models(capsule: Path) -> list[str]:
    lines = (capsule / "model-calls.jsonl").read_text().splitlines()
    return [json.loads(line)["gen_ai.request.model"] for line in lines]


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
    assert "novafabric.capture.hooks._requests" in loaded  # the hooks are there, waiting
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
    ],
    ids=["plain", "thread", "probed", "reloaded", "package-evicted", "lazy-loader"],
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


def test_the_workload_cannot_change_the_url_registry_before_it_imports(tmp_path: Path) -> None:
    empty = tmp_path / "registry.yaml"
    empty.write_text("patterns: []\n")
    capsule = _capture(
        tmp_path,
        f"""
        import os
        os.environ["NOVAFABRIC_URL_REGISTRY"] = {str(empty)!r}
        import httpx
        call(httpx, 1)
        """,
    )
    assert _models(capsule) == ["m1"]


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
    waiting = {row[0] for row in hooks._BUILT_IN_HOOKS} - hooks._IMPORT_FREE_HOOKS
    assert set(hooks._PATCHED_METHOD) == waiting
    assert hooks._REGISTRY_HOOKS <= waiting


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
# The finder, with once=False
# --------------------------------------------------------------------------- #


@pytest.fixture
def sdk_dir(tmp_path: Path) -> Iterator[Path]:
    """A directory on ``sys.path``; what is imported from it is forgotten afterwards."""
    known, meta_path = set(sys.modules), list(sys.meta_path)
    _deferred._reset_for_testing()
    sys.path.insert(0, str(tmp_path))
    importlib.invalidate_caches()
    yield tmp_path
    sys.path.remove(str(tmp_path))
    _deferred._reset_for_testing()
    sys.meta_path[:] = meta_path
    for name in set(sys.modules) - known:
        if name.startswith("wait_"):
            del sys.modules[name]


def _wait_for(name: str) -> list[ModuleType]:
    fired: list[ModuleType] = []
    _deferred.register_post_import_hook(name, fired.append, once=False)
    return fired


def test_a_namespace_package_is_noticed_at_the_next_import(sdk_dir: Path) -> None:
    (sdk_dir / "wait_ns").mkdir()
    (sdk_dir / "wait_ns" / "part.py").write_text("VALUE = 1\n")
    fired = _wait_for("wait_ns")
    importlib.import_module("wait_ns")
    assert fired == []  # it has no code to run after
    importlib.import_module("wait_ns.part")
    assert fired == [sys.modules["wait_ns"]]


def test_a_module_another_finder_loaded_is_noticed_at_the_next_import(sdk_dir: Path) -> None:
    (sdk_dir / "wait_other.py").write_text("")
    (sdk_dir / "wait_next.py").write_text("")
    fired = _wait_for("wait_other")

    class Ahead:
        @staticmethod
        def find_spec(name: str, path: Any = None, target: Any = None) -> Any:
            if name != "wait_other":
                return None
            return importlib.machinery.PathFinder.find_spec(name, path, target)

    sys.meta_path.insert(0, Ahead())
    importlib.import_module("wait_other")
    assert fired == []
    importlib.import_module("wait_next")
    assert fired == [sys.modules["wait_other"]]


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
