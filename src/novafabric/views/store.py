"""File store for saved views — plain files under ``.novafabric/views/`` (ADR-0130 D2).

One small human-readable file per view (YAML default, JSON equally valid),
intended to be committed to the project repo. The file is the source of truth;
there is no database. Saving is **fail-closed**: the embedded query object must
compile through the ADR-0129 parser before anything is written. A broken view
file fails only its own command and never blocks any other operation.

A view file that is a link is neither read nor written: the directory travels with
a project, so a link in it can point anywhere. Deleting removes the link itself. Nothing
is saved or removed through a project's ``.novafabric`` or ``.novafabric/views`` that is
a link either.
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

import yaml

from novafabric import _bounded_yaml
from novafabric._decode_error import without_document
from novafabric._safe_path import atomic_write_bytes
from novafabric.query.parser import validate_query_object
from novafabric.views.errors import (
    ViewExistsError,
    ViewLinkError,
    ViewNotFoundError,
    ViewParseError,
    ViewScanLimitError,
)
from novafabric.views.model import SavedView, is_valid_view_id

logger = logging.getLogger(__name__)

#: Recognized on-disk view file suffixes, in resolution order.
VIEW_SUFFIXES: tuple[str, ...] = (".yaml", ".yml", ".json")

_SLUG_RUN_RE = re.compile(r"[^a-z0-9]+")

#: One save or delete at a time in this process: each looks before it writes, and the
#: server runs them in threads.
_WRITE_LOCK = threading.Lock()


def default_views_dir() -> Path:
    """Project-level views directory: ``$PWD/.novafabric/views``.

    Override with ``NOVAFABRIC_VIEWS_DIR``. Follows the existing project-config
    convention (``.novafabric/`` in the working directory, ADR-0029/ADR-0130);
    created lazily on first ``nova view save``.
    """
    env = os.environ.get("NOVAFABRIC_VIEWS_DIR")
    return Path(env) if env else Path.cwd() / ".novafabric" / "views"


def slugify_view_name(name: str) -> str:
    """Derive a ``view_id`` slug from a human-facing name (spec §Edge cases).

    Lowercase; runs of non-``[a-z0-9]`` collapse to a single ``-``; leading and
    trailing ``-`` trimmed. Raises :class:`ViewParseError` when nothing usable
    remains (the caller should ask for an explicit ``--view-id``).
    """
    slug = _SLUG_RUN_RE.sub("-", name.lower()).strip("-")
    if not slug or not is_valid_view_id(slug):
        raise ViewParseError(
            f"cannot derive a view id from name {name!r}; pass an explicit --view-id"
        )
    return slug


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


#: A larger file is not a saved view: a query and a few display settings.
MAX_VIEW_BYTES = 2 * 1024 * 1024


def read_view_file(path: Path) -> SavedView:
    """Load one view file into a validated :class:`SavedView` (fail closed)."""
    try:
        if path.stat().st_size > MAX_VIEW_BYTES:
            raise ViewParseError(
                f"view file {path} is over the size limit of {MAX_VIEW_BYTES // 2**20} MiB"
            )
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ViewParseError(f"cannot read view file {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        # A ValueError, not an OSError: uncaught, one such file crashed every
        # listing and name lookup instead of being skipped like a corrupt one.
        raise ViewParseError(
            f"view file {path} is not UTF-8 text: {exc}"
        ) from without_document(exc)
    try:
        if path.suffix.lower() == ".json":
            obj = json.loads(text)
        else:
            obj = _bounded_yaml.safe_load(text)
    except (json.JSONDecodeError, yaml.YAMLError) as exc:
        raise ViewParseError(f"view file {path} is not valid JSON/YAML: {exc}") from exc
    # Both parsers raise a plain ValueError for an integer past Python's
    # 4300-digit conversion limit, and RecursionError for deep nesting. Uncaught,
    # one such file crashed every listing and name lookup, like a non-UTF-8 one.
    except RecursionError as exc:
        raise ViewParseError(f"view file {path} is nested too deeply to parse") from exc
    except ValueError as exc:
        raise ViewParseError(f"view file {path} cannot be parsed: {exc}") from exc
    if not isinstance(obj, dict):
        raise ViewParseError(f"view file {path} must contain a single saved-view object")
    try:
        view = SavedView.model_validate(obj)
        # YAML can hold what JSON cannot (bytes that are no text, a number too
        # large to print, a lone surrogate), and every listing hashes and sends
        # the JSON form: one such file must not stop the others.
        json.dumps(view.to_document(), ensure_ascii=False).encode()
        return view
    except RecursionError as exc:
        raise ViewParseError(f"view file {path} is nested too deeply to validate") from exc
    except ValueError as exc:
        raise ViewParseError(f"view file {path} is not a valid saved view: {exc}") from exc


#: View ids named in a "no such view" error.
_KNOWN_SHOWN = 20


def _view_files(views_dir: Path) -> list[Path]:
    """All candidate view files, sorted for deterministic listings. No link is one."""
    if not views_dir.is_dir():
        return []
    return sorted(
        p
        for p in views_dir.iterdir()
        if p.suffix in VIEW_SUFFIXES and not p.is_symlink() and p.is_file()
    )


def _view_links(views_dir: Path) -> list[Path]:
    """The links that stand where a view file would, sorted."""
    if not views_dir.is_dir():
        return []
    return sorted(p for p in views_dir.iterdir() if p.suffix in VIEW_SUFFIXES and p.is_symlink())


def _link_error(path: Path) -> str:
    return f"view file {path} is a link; a linked view file is not read or written"


def _check_views_dir(base: Path) -> None:
    """Refuse to write or delete through a ``.novafabric/views`` that is a link.

    A cloned project can carry such a link, and it can lead anywhere. ``.novafabric`` in
    the home directory is the user's own, so a link there is theirs; a directory of any
    other name is one the user named, and is followed.

    Raises:
        ViewLinkError: ``.novafabric`` or ``views`` in it is a link.
    """
    lexical = Path(os.path.abspath(base))
    store = lexical.parent
    if lexical.name != "views" or store.name != ".novafabric":
        return
    if os.path.realpath(store.parent) == os.path.realpath(os.path.expanduser("~")):
        return
    for part in (store, lexical):
        if part.is_symlink():
            raise ViewLinkError(
                f"{part} is a link, so nothing is saved or removed there; to use the "
                "directory it leads to, name that directory with --views-dir or "
                "NOVAFABRIC_VIEWS_DIR"
            )


def count_view_files(views_dir: Path) -> int:
    """How many files :func:`list_views` would read."""
    return len(_view_files(views_dir))


def _paths_for_id(views_dir: Path, view_id: str) -> list[Path]:
    """The names a view file with stem ``view_id`` can have, present or not.

    A reference with a directory part (``../x``, ``/etc/x``) is not a file stem:
    it has none, so no lookup or delete leaves *views_dir*. It can still match a
    view's ``name`` in the scan of :func:`resolve_view_file`.
    """
    # A longer name is no file name: the system call would fail, not answer "no".
    if view_id != Path(view_id).name or len(view_id.encode()) > 250:
        return []
    return [views_dir / f"{view_id}{suffix}" for suffix in VIEW_SUFFIXES]


def _files_for_id(views_dir: Path, view_id: str) -> list[Path]:
    """Existing files, no links, whose stem is ``view_id`` (any recognized suffix)."""
    return [
        p for p in _paths_for_id(views_dir, view_id) if not p.is_symlink() and p.is_file()
    ]


def _links_for_id(views_dir: Path, view_id: str) -> list[Path]:
    return [p for p in _paths_for_id(views_dir, view_id) if p.is_symlink()]


def resolve_view_file(
    ref: str,
    views_dir: Path | None = None,
    *,
    by_id_only: bool = False,
    most: int | None = None,
    on_file: Callable[[], None] | None = None,
) -> Path:
    """Find the file for a view referenced by ``view_id`` or ``name``.

    ``by_id_only`` never matches a ``name``: a caller that deletes by an exact id
    (the HTTP route) must not remove another view that merely carries that name
    (review misc-1-07).

    Filename-stem match wins first (the spec says the stem SHOULD equal
    ``view_id``); otherwise every parseable view file is scanned for a matching
    ``view_id`` or ``name`` inside (``view_id`` inside the file wins over the
    filename). Corrupt files are skipped during the scan — they fail only their
    own direct commands, never an unrelated lookup. A file that is a link is not
    scanned. At most *most* files are scanned, by name, and *on_file* is called
    before each: it may raise to stop the lookup.

    Raises:
        ViewNotFoundError: no view has this id or name; :class:`ViewScanLimitError`
            when there are more files than *most* and the rest were not read. A file
            named *ref* that is a link is not a view.
    """
    base = views_dir if views_dir is not None else default_views_dir()
    direct = _files_for_id(base, ref)
    if direct:
        return direct[0]
    linked = _links_for_id(base, ref)
    if linked:
        raise ViewNotFoundError(_link_error(linked[0]))
    files = _view_files(base)
    for path in files[:most]:
        if on_file is not None:
            on_file()
        try:
            view = read_view_file(path)
        except ViewParseError:
            continue
        if ref == view.view_id or (not by_id_only and ref == view.name):
            return path
    if most is not None and len(files) > most:
        raise ViewScanLimitError(
            f"no saved view named {ref!r} in the first {most:,} view files of {base}; "
            "ask for it by its file name"
        )
    stems = [p.stem for p in files]
    known = ", ".join(stems[:_KNOWN_SHOWN]) or "none"
    if len(stems) > _KNOWN_SHOWN:
        known += f" and {len(stems) - _KNOWN_SHOWN:,} more"
    raise ViewNotFoundError(
        f"no saved view named {ref!r} in {base} (known views: {known})"
    )


def load_view(ref: str, views_dir: Path | None = None) -> SavedView:
    """Load a saved view by ``view_id`` or ``name`` (envelope-validated)."""
    return read_view_file(resolve_view_file(ref, views_dir))


def list_views(
    views_dir: Path | None = None, *, most: int | None = None
) -> tuple[list[SavedView], list[str]]:
    """All parseable views plus warnings for files that failed to parse.

    A missing views directory is an empty listing, not an error; a corrupt
    file is reported as a warning and skipped (non-blocking, ADR-0130). At most *most*
    files are read, by name; the last warning then says that there are more. A file
    that is a link is left out, with a warning.
    """
    base = views_dir if views_dir is not None else default_views_dir()
    views: list[SavedView] = []
    warnings: list[str] = [_link_error(p) for p in _view_links(base)[:most]]
    files = _view_files(base)
    for path in files[:most]:
        try:
            views.append(read_view_file(path))
        except ViewParseError as exc:
            warnings.append(str(exc))
    views.sort(key=lambda v: v.view_id)
    if most is not None and len(files) > most:
        warnings.append(
            f"only the first {most:,} of {len(files):,} view files are listed; "
            "`nova view list` lists all of them"
        )
    return views, warnings


def save_view(
    view: SavedView,
    views_dir: Path | None = None,
    *,
    as_json: bool = False,
    force: bool = False,
) -> Path:
    """:func:`_save_view`, not interleaved with another save or delete of this process."""
    with _WRITE_LOCK:
        return _save_view(view, views_dir, as_json=as_json, force=force)


def _save_view(
    view: SavedView,
    views_dir: Path | None = None,
    *,
    as_json: bool = False,
    force: bool = False,
) -> Path:
    """Persist a saved view — fail closed, refuse silent overwrites.

    The embedded ``query`` object must compile through the ADR-0129 parser
    (:func:`novafabric.query.parser.validate_query_object`) **before** anything
    touches disk; an invalid query is a
    :class:`~novafabric.query.errors.QueryParseError` and nothing is written.

    An existing ``view_id`` is refused unless ``force``; on ``force`` the
    original ``created_at`` is preserved, ``updated_at`` is set, and any
    old file for the same ``view_id`` in another format is removed. The file is
    replaced as a whole, keeping its permissions.

    Raises:
        ViewExistsError: the view exists and ``force`` is not set.
        ViewLinkError: a file of this ``view_id``, or a project's views directory, is
            a link.
    """
    validate_query_object(view.query, source=f"saved view {view.view_id!r}")

    base = views_dir if views_dir is not None else default_views_dir()
    _check_views_dir(base)
    from novafabric.capsule._held import check_held_output  # noqa: PLC0415
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(base)
    linked = _links_for_id(base, view.view_id)
    if linked:
        check_held_output(*linked)  # under a hold, that is the reason given
        raise ViewLinkError(_link_error(linked[0]))
    existing = _files_for_id(base, view.view_id)
    if existing and not force:
        raise ViewExistsError(
            f"view {view.view_id!r} already exists ({existing[0]}); "
            "use --force to overwrite, or pass a different --view-id"
        )
    if existing:
        try:
            previous = read_view_file(existing[0])
            view = view.model_copy(
                update={"created_at": previous.created_at, "updated_at": _now_iso()}
            )
        except ViewParseError:
            # The old file is corrupt — a forced save simply replaces it.
            logger.warning("overwriting corrupt view file %s", existing[0])

    path = base / f"{view.view_id}.{'json' if as_json else 'yaml'}"
    check_held_output(path, *existing)

    base.mkdir(parents=True, exist_ok=True)
    document = view.to_document()
    if as_json:
        text = json.dumps(document, indent=2) + "\n"
    else:
        text = yaml.safe_dump(document, sort_keys=False)
    mode = stat.S_IMODE(path.lstat().st_mode) if path in existing else None
    # Replaced by a rename: a link or a second name at *path* is never written through.
    atomic_write_bytes(path, text.encode("utf-8"), mode=mode)
    for old in existing:
        if old != path:
            old.unlink()
    return path


def delete_view(ref: str, views_dir: Path | None = None, *, by_id_only: bool = False) -> Path:
    """Remove the file backing a saved view; returns the removed path.

    With ``by_id_only`` only a view whose id (or file stem) is *ref* is removed. A link
    named *ref*, with no view file of that name, is removed itself.
    """
    base = views_dir if views_dir is not None else default_views_dir()
    _check_views_dir(base)
    with _WRITE_LOCK:
        linked = _links_for_id(base, ref)
        if linked and not _files_for_id(base, ref):
            path = linked[0]
        else:
            path = resolve_view_file(ref, base, by_id_only=by_id_only)
        path.unlink()
    return path
