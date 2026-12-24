"""Keeps the capture's imports from hiding a module of the workload's own.

The hooks are installed before Python puts the workload's folder on ``sys.path``. By
default that imports every installed SDK and what it needs, and ``import requests`` in a
workload with its own ``requests.py`` would then be answered from ``sys.modules`` with the
installed package. Stdlib only (ADR-0024).
"""
from __future__ import annotations

import os
import sys
from collections.abc import Collection
from importlib.machinery import PathFinder

#: Never forgotten: the hooks import their own parts while the workload runs.
_OURS = frozenset({"novafabric", "sitecustomize", "_nf_child_observer"})


def _workload_folder() -> str | None:
    """What Python is about to put first on ``sys.path``; None for ``-P`` or an unknown one."""
    if sys.flags.safe_path:
        return None
    program = sys.argv[0] if sys.argv else ""
    try:
        if program in ("", "-", "-c", "-m"):
            return os.getcwd()
        return program if os.path.isdir(program) else os.path.dirname(os.path.realpath(program))
    except OSError:
        return None


def forget_hidden_modules(before: Collection[str]) -> None:
    """Forget each module loaded since *before* that the workload has one of its own for.

    *before* is what ``sys.modules`` held when the capture began. The workload's import
    then finds its own module, as it does without capture. What was imported here keeps
    the forgotten module. The standard library is left alone: the hooks import parts of it
    while the workload runs, which would then run the workload's file.
    """
    folder = _workload_folder()
    if folder is None:
        return
    loaded = {name.partition(".")[0] for name in tuple(sys.modules) if name not in before}
    try:
        there = {entry.partition(".")[0] for entry in os.listdir(folder)}
    except OSError:  # gone, not readable, or a zip archive
        return
    for name in (loaded & there) - sys.stdlib_module_names - _OURS:
        spec = PathFinder.find_spec(name, [folder])
        if spec is None or spec.loader is None:  # a folder that is no package hides nothing
            continue
        known = getattr(sys.modules.get(name), "__spec__", None)
        if spec.origin and spec.origin == getattr(known, "origin", None):
            continue  # the same file, by way of PYTHONPATH
        for module in tuple(sys.modules):
            if module == name or module.startswith(name + "."):
                sys.modules.pop(module, None)
