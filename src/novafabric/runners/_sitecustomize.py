"""Shared sitecustomize loader text used by every runner that wants
the captured workload's Python interpreter to install NovaFabric's
hooks at startup.

The string here is materialized to disk by the runner (e.g.
:class:`LocalRunner` writes it to a temporary directory; :class:`SlurmRunner`
writes it to the capsule directory which is on a shared filesystem
visible to every compute node). The runner then adds the directory
containing the file to ``PYTHONPATH``; Python's import machinery
auto-loads ``sitecustomize`` at interpreter startup so the hooks
install before the user's code runs.

Why string-not-importable: the loader cannot be a regular Python
module imported by the runner, because it needs to execute inside the
*captured* workload's Python — which is a separate process whose
``sys.path`` we control via ``PYTHONPATH``.

When the runner also wrote ``_nf_child_observer.py`` beside it (the local runner),
a Python child whose environment drops ``NOVAFABRIC_CAPSULE_DIR`` (an MCP stdio
server) is given that directory back on ``PYTHONPATH`` and takes the observe-only
branch: stdlib only, it records the child's file writes through the file-effects
hand-off (``replay/_child_observer.py:bootstrap_capture_child``) and nothing else.

Because it is the first ``sitecustomize`` on ``sys.path``, it shadows any other;
after installing the hooks it runs the next one, so a user's own site setup still
applies under capture.
"""
from __future__ import annotations

import textwrap

HOOK_LOADER: str = textwrap.dedent("""\
    import os as _os, sys as _sys
    _before = frozenset(_sys.modules)
    _capsule_dir = _os.environ.get("NOVAFABRIC_CAPSULE_DIR", "")
    _span_id = _os.environ.get("NOVAFABRIC_SPAN_ID", "0" * 16)
    if _capsule_dir:
        try:
            from pathlib import Path as _P
            from novafabric.capture.capsule import CapsuleWriter as _CW
            # Before the program can change directory: the writer, the recorder and
            # the exit-time hand-off of lost records all use this path. A relative one
            # stays so when its absolute form cannot be reached.
            _abs = str(_P(_capsule_dir).absolute())
            if _os.path.isdir(_abs):
                _capsule_dir = _abs
            # The directory as the capture was given it, when that was relative: it
            # still reaches the capsule after the program renames its own directory.
            _named = _os.environ.get("NOVAFABRIC_CAPSULE_DIR_AS_NAMED", "")
            if _named and _os.path.basename(_named) == _os.path.basename(_capsule_dir):
                if not _os.path.isdir(_capsule_dir) and _os.path.isdir(_named):
                    _capsule_dir = str(_P(_named).absolute())
                    # A child that reads the variable (a capture proxy) must not
                    # record into, and so recreate, the old path.
                    _os.environ["NOVAFABRIC_CAPSULE_DIR"] = _capsule_dir
                try:
                    from novafabric._capsule_fs import alias_capsule_root as _acr
                except ImportError:  # an older NovaFabric than this loader
                    pass
                else:
                    _acr(_P(_capsule_dir), _named)
            _run_id = _P(_capsule_dir).name
            _w = _CW(run_id=_run_id, base_dir=_P(_capsule_dir).parent)
            _w._dir = _P(_capsule_dir)
            # --fast-emit (ADR-0092 slice B): register import-triggered hooks so
            # an unused SDK is never imported at startup just to be patched.
            # Default (unset/"0"): eager install_all, present SDKs imported now.
            if _os.environ.get("NOVAFABRIC_FAST_EMIT") == "1":
                from novafabric.capture.hooks import install_all_deferred as _ia
            else:
                from novafabric.capture.hooks import install_all as _ia
            _ia(writer=_w, parent_span_id=_span_id, process_wide=True)
            # The workload's folder is not on sys.path yet: what was imported for the
            # hooks must not hide a module of the same name in it.
            from novafabric.capture.hooks._own_modules import forget_hidden_modules as _fhm
            _fhm(_before)
            # M14: this process's recorder is never finalized here; at exit,
            # hand its drop counts to the orchestrator via a capsule file,
            # which merges them into capture-health.json. Fail-open.
            from novafabric.capture.workload_health import register_workload_flush as _rwf
            _rwf(_P(_capsule_dir))
            # Which hooks are active. A NovaFabric older than this loader (an image) has
            # no such function: the capsule then says that nothing was reported.
            try:
                from novafabric.capture.workload_hooks import start_hooks_report as _shr
            except ImportError:
                pass
            else:
                _shr(_P(_capsule_dir))
            # ADR-0321 amendment: the files this process writes, digested by the
            # orchestrator after the run, so replay can compare file effects.
            from novafabric.capture.file_effects import install_file_write_observer as _ifw
            _ifw(_P(_capsule_dir))
        except Exception as _e:
            print(f"[novafabric] hook install failed: {_e}", file=_sys.stderr)
            # Nothing observes this process: a started marker that is never followed
            # by a hand-off makes the file-effects record incomplete.
            try:
                open(_os.path.join(
                    _capsule_dir, ".file-effects.workload.%d.started" % _os.getpid()
                ), "x").close()
            except OSError:
                pass
        # Capture side: a Python child whose environment drops the capture
        # variables (an MCP stdio server) loads the observe-only bootstrap and
        # records its file writes. Only where the runner wrote the bootstrap
        # beside this loader (the local runner); inert elsewhere.
        # Our own module, in a throwaway directory: leave no bytecode cache there
        # (it would be listed as a file the workload's import wrote).
        _dwb, _sys.dont_write_bytecode = _sys.dont_write_bytecode, True
        try:
            import _nf_child_observer as _nfo
        except ImportError:
            _nfo = None
        finally:
            _sys.dont_write_bytecode = _dwb
        if _nfo is not None:
            try:
                _nfo.start_capture_propagation(
                    _capsule_dir, _os.path.dirname(_os.path.abspath(__file__))
                )
            except Exception as _e:
                print(f"[novafabric] child observation not started: {_e}", file=_sys.stderr)
    elif _os.environ.get("NOVAFABRIC_CAPTURE_OBSERVE_CAPSULE_DIR", ""):
        # Observe-only (stdlib, no novafabric import): file writes, handed off to
        # the capsule like the full hooks' (capture/file_effects.py).
        try:
            import _nf_child_observer as _nfo
            _nfo.bootstrap_capture_child(__file__)
        except Exception as _e:
            print(f"[novafabric] child file observer failed: {_e}", file=_sys.stderr)

    # Python imports exactly one ``sitecustomize``: this one, because the runner put
    # its directory first. Run the one it shadows — the user's, the venv's or the
    # distro's — so the workload under capture is the program the user ran (review
    # capture-runners-09). Same contract as ``site.py``: an error is reported and
    # the workload still starts.
    def _chain_shadowed_sitecustomize():
        import importlib.machinery as _im
        import importlib.util as _iu
        # Every loader directory seen so far is skipped, so two loaders on the
        # path (a capture nested in a capture) never chain back into each other.
        _seen = _sys.__dict__.setdefault("_novafabric_loader_dirs", set())
        _seen.add(_os.path.dirname(_os.path.abspath(__file__)))
        _rest = [
            _p for _p in _sys.path
            if _os.path.abspath(_p or _os.curdir) not in _seen
        ]
        _spec = _im.PathFinder.find_spec("sitecustomize", _rest)
        if _spec is None or _spec.loader is None:
            return
        _mod = _iu.module_from_spec(_spec)
        _sys.modules["sitecustomize"] = _mod
        try:
            _spec.loader.exec_module(_mod)
        except Exception as _e:
            print(
                "Error in sitecustomize; set PYTHONVERBOSE for traceback:\\n"
                f"{type(_e).__name__}: {_e}",
                file=_sys.stderr,
            )

    try:
        _chain_shadowed_sitecustomize()
    except Exception as _e:
        print(f"[novafabric] could not run the shadowed sitecustomize: {_e}", file=_sys.stderr)
""")
