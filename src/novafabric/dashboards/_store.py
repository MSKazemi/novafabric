# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""File-backed widget/dashboard storage — ADR-0235 D3/D4.

There is no database. ``$NOVAFABRIC_HOME/dashboards`` holds ``*.widget.json``
and ``*.dashboard.json``, and that directory *is* the storage — deleting it
removes every user dashboard with nothing left behind to migrate.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from novafabric._decode_error import without_document
from novafabric._json_depth import (
    MAX_JSON_NESTING,
    NestingTooDeepError,
    check_nesting,
    loads_bounded,
)
from novafabric._paths import dashboards_dir
from novafabric._safe_path import fsync_dir
from novafabric.dashboards._models import (
    Dashboard,
    DashboardError,
    Widget,
    WidgetValidationError,
    load_dashboard,
    load_widget,
)

__all__ = ["DashboardStore", "apply_path", "default_store", "load_document", "source_files"]

WIDGET_SUFFIX = ".widget.json"
DASHBOARD_SUFFIX = ".dashboard.json"


_Item = TypeVar("_Item")


@dataclass(frozen=True)
class DashboardStore:
    """Widgets and dashboards on disk under one root."""

    root: Path

    # -- reads ------------------------------------------------------------

    def widget_path(self, widget_id: str) -> Path:
        return self.root / f"{widget_id}{WIDGET_SUFFIX}"

    def dashboard_path(self, dashboard_id: str) -> Path:
        return self.root / f"{dashboard_id}{DASHBOARD_SUFFIX}"

    def list_widgets(self) -> list[Widget]:
        return [self._read_widget(p) for p in sorted(self.root.glob(f"*{WIDGET_SUFFIX}"))]

    def list_dashboards(self) -> list[Dashboard]:
        return [
            self._read_dashboard(p) for p in sorted(self.root.glob(f"*{DASHBOARD_SUFFIX}"))
        ]

    def scan(self) -> tuple[list[Widget], list[Dashboard], list[str]]:
        """``(widgets, dashboards, problems)``: one bad file does not hide the others."""
        problems: list[str] = []

        def read(suffix: str, load: Callable[[Path], _Item]) -> list[_Item]:
            items: list[_Item] = []
            for path in sorted(self.root.glob(f"*{suffix}")):
                try:
                    items.append(load(path))
                except DashboardError as exc:
                    text = str(exc)
                    problems.append(text if path.name in text else f"{path}: {text}")
            return items

        widgets = read(WIDGET_SUFFIX, self._read_widget)
        dashboards = read(DASHBOARD_SUFFIX, self._read_dashboard)
        return widgets, dashboards, problems

    def get_widget(self, widget_id: str) -> Widget:
        path = self.widget_path(widget_id)
        if not path.is_file():
            raise DashboardError(f"no widget {widget_id!r} in {self.root}")
        return self._read_widget(path)

    def get_dashboard(self, dashboard_id: str) -> Dashboard:
        path = self.dashboard_path(dashboard_id)
        if not path.is_file():
            raise DashboardError(f"no dashboard {dashboard_id!r} in {self.root}")
        return self._read_dashboard(path)

    def _read_widget(self, path: Path) -> Widget:
        return load_widget(_read_json(path))

    def _read_dashboard(self, path: Path) -> Dashboard:
        return load_dashboard(_read_json(path))

    # -- writes -----------------------------------------------------------

    def save_widget(self, widget: Widget) -> tuple[Path, bool]:
        """Write *widget*. Returns ``(path, changed)``.

        ``changed`` is False when the bytes on disk already match, which is what
        makes ``nova dashboard apply`` idempotent (D3) — applying the same file
        twice must not churn mtimes, since something will eventually watch them.
        """
        _check_writable(widget.raw, f"widget {widget.id!r}")
        return _write_if_changed(self.widget_path(widget.id), widget.to_json())

    def save_dashboard(self, dashboard: Dashboard) -> tuple[Path, bool]:
        _check_writable(dashboard.raw, f"dashboard {dashboard.id!r}")
        return _write_if_changed(self.dashboard_path(dashboard.id), dashboard.to_json())

    def unresolved_widget_ids(self, dashboard: Dashboard) -> tuple[str, ...]:
        """Referenced widget ids with no file. Reported, never silently skipped.

        A dashboard that renders three of its four panels and says nothing is
        the same class of defect ADR-0234 exists to prevent: a partial answer
        presented as a whole one.
        """
        return tuple(
            widget_id
            for widget_id in dashboard.widget_ids
            if not self.widget_path(widget_id).is_file()
        )


def default_store() -> DashboardStore:
    """The store under ``$NOVAFABRIC_HOME/dashboards``; the first save creates it.

    Raises:
        OSError: the directory cannot be used (its home is a file, no permission).
            Listing it would report that as "no dashboards".
    """
    root = dashboards_dir()
    with contextlib.suppress(FileNotFoundError):
        root.stat()
    return DashboardStore(root=root)


def _check_writable(document: Any, what: str) -> None:
    """Refuse to write what :func:`_read_json` would refuse to read back."""
    try:
        check_nesting(document)
    except NestingTooDeepError as exc:
        raise WidgetValidationError(f"{what} is nested too deeply: {exc}") from exc


def _read_json(path: Path) -> Any:
    """Parse *path* as UTF-8 JSON; every failure is a :class:`DashboardError`.

    Callers catch ``DashboardError`` only, so a raw ``UnicodeDecodeError`` (a
    UTF-16 file from a Windows editor) or ``OSError`` (a directory named
    ``x.widget.json``, an unreadable file) escaped as a traceback.

    ``json.loads`` can also raise a plain ``ValueError`` for well-formed JSON
    (an integer literal longer than Python's 4300-digit conversion limit) and
    ``RecursionError`` for deeply nested arrays or objects. Both are one bad
    file, so both become the same per-file error rather than a traceback that
    takes every listing down with it.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise WidgetValidationError(f"{path} is not UTF-8 text: {exc}") from without_document(exc)
    except OSError as exc:
        raise DashboardError(f"cannot read {path}: {exc}") from exc
    try:
        return loads_bounded(text)
    except json.JSONDecodeError as exc:
        raise WidgetValidationError(f"{path} is not valid JSON: {exc}") from exc
    except RecursionError as exc:
        raise WidgetValidationError(
            f"{path} is nested too deeply to parse: the limit is {MAX_JSON_NESTING} levels"
        ) from exc
    except ValueError as exc:
        raise WidgetValidationError(f"{path} cannot be parsed: {exc}") from exc


def _write_if_changed(path: Path, content: str) -> tuple[Path, bool]:
    """Write *content* atomically, and only when it differs from what is on disk.

    The bytes go to a uniquely named temp file in the *same directory* (so
    ``os.replace`` is a same-filesystem rename), are flushed to disk, and then
    replace the target; the directory is fsynced so the rename survives a crash.
    A failure at any point removes the temp file and leaves the old target
    untouched: a reader sees the old document or the new one, never a partial
    one, and a failed write leaves nothing behind.
    """
    # A target that is not UTF-8 cannot match *content*: overwrite it. Raising
    # here would abort after earlier documents were already written.
    with contextlib.suppress(UnicodeDecodeError):
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            return path, False
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)  # mkstemp is 0600; these are shareable documents
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise
    fsync_dir(path.parent)
    return path, True


def source_files(source: Path) -> list[Path]:
    """The files ``apply`` and ``validate`` act on for *source*.

    A file is taken as given; a directory contributes its ``*.widget.json`` and
    ``*.dashboard.json`` entries. A missing path or a directory with no such
    files is a :class:`DashboardError`: checking nothing is not a success.
    """
    if source.is_dir():
        files = sorted(
            p for p in source.iterdir() if p.name.endswith((WIDGET_SUFFIX, DASHBOARD_SUFFIX))
        )
        if not files:
            raise DashboardError(
                f"no dashboard files found: no *{WIDGET_SUFFIX} or "
                f"*{DASHBOARD_SUFFIX} files in {source}"
            )
        return files
    if source.is_file():
        return [source]
    raise DashboardError(f"{source} does not exist")


def load_document(path: Path) -> tuple[str, Widget | Dashboard]:
    """Read and validate one source file. Returns ``(kind, document)``.

    A file is a dashboard when its name ends in ``.dashboard.json`` or it
    carries the ``$novafabricDashboard`` sentinel; anything else is a widget.
    """
    document = _read_json(path)
    if path.name.endswith(DASHBOARD_SUFFIX) or (
        isinstance(document, dict) and document.get("$novafabricDashboard")
    ):
        return "dashboard", load_dashboard(document)
    return "widget", load_widget(document)


def apply_path(source: Path, store: DashboardStore) -> list[tuple[Path, bool, str]]:
    """Apply one file or a directory of them. Returns ``(path, changed, kind)`` rows.

    **Validate everything before writing anything.** A directory that is half
    applied because the fifth file was malformed leaves the operator with a
    state that matches neither the old nor the new definition, and no obvious
    way back — so parsing is done up front and writes only start once every
    document has been accepted. Two documents of the same kind with the same
    ``id`` are refused as well: they target one store file.
    """
    files = source_files(source)

    parsed: list[tuple[str, Widget | Dashboard]] = []
    # The store file name comes from the document's ``id``, not the source file
    # name, so two sources with one id would write the same file: the later one
    # silently replaces the earlier while both are reported as written.
    sources: dict[tuple[str, str], Path] = {}
    for path in files:
        kind, item = load_document(path)
        earlier = sources.setdefault((kind, item.id), path)
        if earlier != path:
            raise WidgetValidationError(
                f"{earlier.name} and {path.name} both define {kind} {item.id!r}; "
                "one would overwrite the other"
            )
        parsed.append((kind, item))

    results: list[tuple[Path, bool, str]] = []
    for kind, item in parsed:
        if isinstance(item, Widget):
            written, changed = store.save_widget(item)
        else:
            written, changed = store.save_dashboard(item)
        results.append((written, changed, kind))
    return results
