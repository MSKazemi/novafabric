"""Masker registration: entry points + dotted import paths (ADR-0135 D2).

Two stdlib-only, Tier-A registration paths:

1. **Entry point** — a package advertises maskers under the
   ``novafabric.maskers`` entry-point group::

       [project.entry-points."novafabric.maskers"]
       acme-case-id = "novafabric_acme.masking:AcmeCaseIdMasker"

2. **Dotted import path** — ``masking.yaml`` names
   ``pkg.module:ClassName`` (or ``pkg.module.ClassName``) directly.

Registration is **fail-closed**: a masker that cannot be loaded or does not
satisfy :class:`~novafabric.masking._models.MaskerProtocol` raises
:class:`MaskerRegistrationError` at capture start — before the workload
runs — so a mis-configured pipeline can never silently skip expected
masking.
"""
from __future__ import annotations

import logging
import os
import sys
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from importlib import import_module, metadata
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType
from typing import Any

from novafabric.masking._models import MaskerProtocol, MaskerSpec

logger = logging.getLogger(__name__)

ENTRY_POINT_GROUP = "novafabric.maskers"


class MaskerRegistrationError(Exception):
    """A configured masker could not be loaded or is invalid."""


@dataclass(frozen=True)
class LoadedMasker:
    """A resolved masker instance paired with its config spec."""

    masker: MaskerProtocol
    spec: MaskerSpec
    #: Read once, at load: an attribute of a masker is the masker's code too.
    masker_id: str = field(init=False)
    masker_version: str = field(init=False)
    pattern_id: str = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "masker_id", str(self.masker.masker_id))
        object.__setattr__(self, "masker_version", str(self.masker.masker_version))
        object.__setattr__(self, "pattern_id", str(self.masker.pattern_ids[0]))


def inside(path: str | Path, root: Path) -> bool:
    """Is *path* -- as named, or where its links lead -- under *root*?"""
    real = root.resolve()
    return Path(path).absolute().is_relative_to(real) or Path(path).resolve().is_relative_to(real)


def _code_paths(origin: object, has_location: bool, locations: Any) -> Iterator[str]:
    """Where a module's code, and that of its submodules, comes from."""
    if isinstance(origin, str) and (has_location or os.path.isabs(origin)):
        yield origin
    yield from (entry for entry in locations or () if isinstance(entry, str))


#: Names a guard refused at any time in this process. A masker may have carried on
#: without one and kept that choice in a module that outlives the run, so from then on
#: no masker is loaded or called again. Never cleared.
_REFUSED_IMPORTS: set[str] = set()
#: Names a guard on this thread is looking up right now.
_LOOKING_UP = threading.local()


def refused_imports() -> list[str]:
    """The names refused so far in this process."""
    return sorted(_REFUSED_IMPORTS)


def _module_dict(module: object) -> Mapping[str, Any]:
    """*module*'s attributes, read without running it: a lazy module imports itself
    on any attribute access."""
    try:
        attrs: Mapping[str, Any] = object.__getattribute__(module, "__dict__")
    except AttributeError:
        return {}
    return attrs


class _CapsuleImportGuard:
    """A ``sys.meta_path`` entry that refuses a module found under *root*.

    It asks the finders after it where a module would come from, as the import
    system would, and raises when that is under *root*. It never supplies one.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        #: Names refused so far. A masker can catch the ImportError and carry on
        #: without what it asked for, so the caller reads this as well.
        self.refused: list[str] = []

    def find_spec(
        self, name: str, path: Sequence[str] | None = None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        # A finder that itself asks all the others (replay watches for late imports
        # that way) asks this one back: answer once, or the two recurse.
        busy: set[str] = _LOOKING_UP.__dict__.setdefault("names", set())
        if name in busy:
            return None
        busy.add(name)
        try:
            self._refuse_from_root(name, path, target)
        finally:
            busy.discard(name)
        return None

    def _refuse_from_root(
        self, name: str, path: Sequence[str] | None, target: ModuleType | None
    ) -> None:
        for finder in list(sys.meta_path):
            if isinstance(finder, _CapsuleImportGuard):
                continue
            find = getattr(finder, "find_spec", None)
            spec = None if find is None else find(name, path, target)
            if spec is None:
                continue
            files = _code_paths(spec.origin, spec.has_location, spec.submodule_search_locations)
            if any(inside(file, self._root) for file in files):
                self.refused.append(name)
                _REFUSED_IMPORTS.add(name)
                raise ImportError(
                    f"module {name!r} is inside the source capsule; refusing to import it",
                    name=name,
                )
            break


_META_PATH_LOCK = threading.Lock()


@contextmanager
def import_guard(root: Path | None) -> Iterator[list[str]]:
    """Refuse imports from *root* while the block runs; yields the names refused."""
    if root is None:
        yield []
        return
    guard = _CapsuleImportGuard(root)
    # A new list, never an edit in place: another thread may be walking the old one.
    with _META_PATH_LOCK:
        sys.meta_path = [guard, *sys.meta_path]
    try:
        yield guard.refused
    finally:
        with _META_PATH_LOCK:
            sys.meta_path = [finder for finder in sys.meta_path if finder is not guard]


def _imported_from(root: Path) -> list[str]:
    """Modules already imported from *root*: no finder is asked about those again."""
    found: list[str] = []
    for name, module in list(sys.modules.items()):
        attrs = _module_dict(module)
        try:
            locations = list(attrs.get("__path__") or ())
        except Exception:  # noqa: BLE001 — some packages fake a __path__ that raises
            locations = []
        files = _code_paths(attrs.get("__file__"), True, locations)
        if any(inside(file, root) for file in files):
            found.append(name)
    return found


def _module_files(module_name: str) -> Iterator[str]:
    """The files importing *module_name* would execute, found without importing it."""
    search: list[str] | None = None
    name = ""
    for part in module_name.split("."):
        name = f"{name}.{part}" if name else part
        spec = _module_dict(sys.modules.get(name)).get("__spec__")
        if spec is None:
            # The import system's own search; `importlib.util.find_spec` would
            # import the parent package first.
            for finder in sys.meta_path:
                if isinstance(finder, _CapsuleImportGuard):
                    continue
                find = getattr(finder, "find_spec", None)
                spec = None if find is None else find(name, search)
                if spec is not None:
                    break
        if spec is None:
            return
        if spec.has_location and spec.origin:
            yield spec.origin
        search = list(spec.submodule_search_locations or ())


def _refuse_untrusted(module_name: str, untrusted_root: Path | None) -> None:
    """Refuse, before any import, a masker whose code would come from *untrusted_root*."""
    if untrusted_root is None:
        return
    # On the import path, the root could also supply what the masker imports.
    if any(inside(entry or ".", untrusted_root) for entry in sys.path):
        raise MaskerRegistrationError(
            f"masker module {module_name!r} is not imported: the source capsule is on "
            "this process's import path"
        )
    try:
        planted = [f for f in _module_files(module_name) if inside(f, untrusted_root)]
    except Exception as exc:  # unknown is not safe
        raise MaskerRegistrationError(
            f"masker module {module_name!r} could not be located: {exc}"
        ) from exc
    if planted:
        raise MaskerRegistrationError(
            f"masker module {module_name!r} is inside the source capsule; refusing to import it"
        )


def _load_entry_point(name: str, untrusted_root: Path | None = None) -> Any | None:
    """Return the loaded entry-point target for ``name``, or None."""
    try:
        eps = metadata.entry_points(group=ENTRY_POINT_GROUP)
    except Exception as exc:  # noqa: BLE001 — defensive, importlib quirks
        logger.warning("novafabric.masking: entry_points lookup failed (%s)", exc)
        return None
    for ep in eps:
        if ep.name == name:
            if untrusted_root is not None:
                # A received directory named like a distribution can register one.
                registered = getattr(ep.dist, "_path", None)
                if registered is not None and inside(str(registered), untrusted_root):
                    raise MaskerRegistrationError(
                        f"masker entry point {name!r} is registered inside the source "
                        "capsule; refusing to load it"
                    )
                _refuse_untrusted(ep.module, untrusted_root)
            try:
                return ep.load()
            except Exception as exc:
                raise MaskerRegistrationError(
                    f"masker entry point {name!r} failed to load: {exc}"
                ) from exc
    return None


def _load_import_path(path: str, untrusted_root: Path | None = None) -> Any | None:
    """Resolve ``pkg.mod:Attr`` or ``pkg.mod.Attr``; None when not importable."""
    module_name: str
    attr: str
    if ":" in path:
        module_name, _, attr = path.partition(":")
    elif "." in path:
        module_name, _, attr = path.rpartition(".")
    else:
        return None
    if not module_name or not attr:
        return None
    _refuse_untrusted(module_name, untrusted_root)
    try:
        module = import_module(module_name)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing and (module_name == missing or module_name.startswith(missing + ".")):
            return None  # the configured module itself does not exist
        # The module exists but one of ITS imports is missing: name that, not
        # "not found", or the operator chases the wrong cause.
        raise MaskerRegistrationError(
            f"masker module {module_name!r} failed to import: {exc}"
        ) from exc
    except Exception as exc:
        # ImportError from inside the module, SyntaxError, or any error its
        # top-level code raises: a registration error (exit 2), not a traceback.
        raise MaskerRegistrationError(
            f"masker module {module_name!r} failed to import: {exc}"
        ) from exc
    try:
        return getattr(module, attr)
    except AttributeError:
        return None


def _validate_masker(obj: Any, spec: MaskerSpec) -> MaskerProtocol:
    """Check the plugin contract; raise MaskerRegistrationError otherwise."""
    masker_id = getattr(obj, "masker_id", None)
    masker_version = getattr(obj, "masker_version", None)
    pattern_ids = getattr(obj, "pattern_ids", None)
    mask = getattr(obj, "mask", None)
    problems: list[str] = []
    if not isinstance(masker_id, str) or not masker_id:
        problems.append("missing non-empty str attribute 'masker_id'")
    if not isinstance(masker_version, str) or not masker_version:
        problems.append("missing non-empty str attribute 'masker_version'")
    # A bare str is a Sequence of 1-char strings ("email" -> pattern "e"); a
    # generator passes all() once and then has no [0] for the finding.
    if (
        not isinstance(pattern_ids, Sequence)
        or isinstance(pattern_ids, str)
        or not pattern_ids
        or not all(isinstance(p, str) and p for p in pattern_ids)
    ):
        problems.append("missing non-empty 'pattern_ids' sequence of str")
    if not callable(mask):
        problems.append("missing callable 'mask(field, value, context)'")
    if problems:
        raise MaskerRegistrationError(
            f"masker {spec.id!r} does not satisfy the masker contract: "
            + "; ".join(problems)
        )
    if spec.version is not None and spec.version != masker_version:
        logger.warning(
            "novafabric.masking: masker %r version mismatch: config expects %r, "
            "masker declares %r",
            spec.id, spec.version, masker_version,
        )
    return obj  # type: ignore[no-any-return]


def resolve_masker(spec: MaskerSpec, untrusted_root: Path | None = None) -> MaskerProtocol:
    """Resolve one masker spec to a validated masker instance.

    Resolution order: entry-point name in ``novafabric.maskers``, then
    dotted import path. A class target is instantiated with no arguments.
    No code under *untrusted_root* is imported.
    """
    target = _load_entry_point(spec.id, untrusted_root)
    if target is None:
        target = _load_import_path(spec.id, untrusted_root)
    if target is None:
        raise MaskerRegistrationError(
            f"masker {spec.id!r} not found: no '{ENTRY_POINT_GROUP}' entry point "
            f"and not an importable dotted path"
        )
    if isinstance(target, type):
        try:
            target = target()
        except Exception as exc:
            raise MaskerRegistrationError(
                f"masker {spec.id!r} could not be instantiated: {exc}"
            ) from exc
    return _validate_masker(target, spec)


def load_maskers(
    specs: list[MaskerSpec], untrusted_root: Path | None = None
) -> list[LoadedMasker]:
    """Resolve every configured masker, preserving declared order.

    With *untrusted_root* set, neither a masker nor anything it imports may come
    from there. Once such an import has been refused, no masker is loaded again in
    this process.

    Raises:
        MaskerRegistrationError: a masker cannot be loaded or is invalid, or an
            import from a source capsule was refused, now or earlier.
    """
    if specs and (earlier := refused_imports()):
        raise MaskerRegistrationError(
            "an import from a source capsule was refused earlier in this process, "
            f"module(s) {', '.join(map(repr, earlier))}; a masker may still hold what "
            "it fell back to, so none is loaded until the process is restarted"
        )
    loaded: list[LoadedMasker] = []
    planted: list[str] = []
    with import_guard(untrusted_root) as refused:
        for spec in specs:
            try:
                masker = resolve_masker(spec, untrusted_root)
                loaded.append(LoadedMasker(masker=masker, spec=spec))
            except (MaskerRegistrationError, KeyboardInterrupt):
                raise
            except BaseException as exc:
                # Its code runs on import, on construction and on each attribute read;
                # an exit raised there must not end the command as if it had succeeded.
                raise MaskerRegistrationError(
                    f"masker {spec.id!r} failed to load: {type(exc).__name__}: {exc}"
                ) from exc
        if untrusted_root is not None:
            # A refusal the masker caught, or a module that was imported before.
            planted = sorted({*refused, *_imported_from(untrusted_root)})
    # Another thread may have been refused while these loaded.
    if specs:
        planted = planted or refused_imports()
    if planted:
        raise MaskerRegistrationError(
            "the maskers would use code from the source capsule, module(s) "
            f"{', '.join(map(repr, planted))}; refusing to run them"
        )
    return loaded
