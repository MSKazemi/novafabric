"""The capture's own imports do not hide a module that the workload has in its folder."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from novafabric.capture.hooks._own_modules import forget_hidden_modules


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    """``(installed, workload)``. The program is ``workload/main.py``."""
    installed, workload = tmp_path / "installed", tmp_path / "workload"
    for folder in (installed, workload):
        folder.mkdir()
    for name in ("own_a", "own_b", "own_c"):
        (installed / name).mkdir()
        (installed / name / "__init__.py").write_text("")
        (installed / name / "sub.py").write_text("")
    (workload / "main.py").write_text("")
    monkeypatch.syspath_prepend(str(installed))
    monkeypatch.setattr(sys, "argv", [str(workload / "main.py")])
    monkeypatch.setattr(sys, "modules", dict(sys.modules))
    return installed, workload


def _loaded(*names: str) -> set[str]:
    """Import *names* and the ``sub`` of each; what was loaded before that."""
    before = set(sys.modules)
    for name in names:
        # Not import_module: that reads the interpreter's own reference to sys.modules.
        spec = importlib.util.find_spec(name)
        assert spec is not None
        sys.modules[name] = importlib.util.module_from_spec(spec)
        sys.modules[f"{name}.sub"] = sys.modules[name]
    return before


def _left() -> set[str]:
    return {name for name in sys.modules if name.startswith("own_")}


def test_only_what_the_workload_has_itself_is_forgotten(folders: tuple[Path, Path]) -> None:
    _, workload = folders
    (workload / "own_a.py").write_text("raise RuntimeError('must not run yet')")
    (workload / "own_b").mkdir()  # data, not a package
    before = _loaded("own_a", "own_b", "own_c")
    forget_hidden_modules(before)
    assert _left() == {"own_b", "own_b.sub", "own_c", "own_c.sub"}


def test_what_was_loaded_before_the_capture_stays(folders: tuple[Path, Path]) -> None:
    (folders[1] / "own_a.py").write_text("")
    _loaded("own_a")
    forget_hidden_modules(set(sys.modules))
    assert _left() == {"own_a", "own_a.sub"}


def test_the_same_file_found_through_pythonpath_stays(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", [str(folders[0] / "main.py")])
    forget_hidden_modules(_loaded("own_a"))
    assert _left() == {"own_a", "own_a.sub"}


@pytest.mark.parametrize("argv", [["-c"], ["-m"], [""], ["-"], []])
def test_the_folder_is_the_current_one_without_a_script(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    (folders[1] / "own_a.py").write_text("")
    before = _loaded("own_a")
    monkeypatch.setattr(sys, "argv", argv)
    forget_hidden_modules(before)
    assert _left() == {"own_a", "own_a.sub"}
    monkeypatch.chdir(folders[1])
    forget_hidden_modules(before)
    assert _left() == set()


def test_the_folder_is_that_of_the_linked_script_or_a_folder_that_is_run(
    folders: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folders[1] / "own_a.py").write_text("")
    (tmp_path / "link.py").symlink_to(folders[1] / "main.py")
    for program in (tmp_path / "link.py", folders[1]):
        before = _loaded("own_a")
        monkeypatch.setattr(sys, "argv", [str(program)])
        forget_hidden_modules(before)
        assert _left() == set()


def test_novafabric_the_standard_library_and_a_missing_folder(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("novafabric", "json"):
        (folders[1] / f"{name}.py").write_text("")
    forget_hidden_modules(set())
    assert "novafabric" in sys.modules and "json" in sys.modules
    monkeypatch.setattr(sys, "argv", [str(folders[1] / "gone" / "main.py")])
    forget_hidden_modules(set())
