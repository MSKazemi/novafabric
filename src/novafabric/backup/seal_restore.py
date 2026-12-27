"""Where restored seal keys go, and whether the restored configuration can use them.

A set stores ``novaseal.yaml`` and the files it names side by side, while the
configuration names them by path. Written side by side again they were not where
capture looks, so capsules stopped being sealed without a word.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from novafabric import _bounded_yaml
from novafabric._oneline import printable
from novafabric.backup._archive import open_set
from novafabric.backup.coverage import MERKLE_DB, SEAL_CONFIG_ENV
from novafabric.backup.models import BackupMember

#: A seal configuration is a few lines; anything longer is not read as one.
_MAX_CONFIG_BYTES = 1 << 20
#: A named path gets a key written to it only with such a name, never a database's.
_KEY_SUFFIXES = (".pem", ".key", ".crt", ".cer")


@dataclass(frozen=True)
class PackedSealConfig:
    """The seal configuration of a set."""

    config: BackupMember
    #: ``key_path`` / ``cert_path`` -> the path it names and the member holding that
    #: file, None when the set does not carry it.
    files: dict[str, tuple[Path, Optional[BackupMember]]]
    #: ``merkle_db`` as written.
    merkle_db: Optional[str]


def read_packed_seal_config(
    set_path: Path, members: list[BackupMember]
) -> Optional[PackedSealConfig]:
    """The configuration among the ``seal-config`` *members*, or None when there is none."""
    packed = {PurePosixPath(m.path).name: m for m in members if m.origin == "seal-config"}
    config = next((m for name, m in packed.items() if name.endswith((".yaml", ".yml"))), None)
    if config is None:
        return None
    raw: object = None
    with open_set(set_path) as tar:
        fh = tar.extractfile(config.path)
        if fh is not None:
            with fh:
                text = fh.read(_MAX_CONFIG_BYTES)
            try:
                raw = _bounded_yaml.safe_load(text.decode("utf-8"))
            except Exception:  # noqa: BLE001 — PyYAML lets more than YAMLError out
                raw = None
    if not isinstance(raw, dict):
        return PackedSealConfig(config, {}, None)
    files: dict[str, tuple[Path, Optional[BackupMember]]] = {}
    for key in ("key_path", "cert_path"):
        if value := raw.get(key):
            named = _expanded(str(value))
            # The names ``coverage._seal_config_files`` stores two files of one name under.
            member = packed.get(f"{key}-{named.name}") or packed.get(named.name)
            files[key] = (named, None if member is config else member)
    merkle_db = raw.get("merkle_db")
    return PackedSealConfig(config, files, str(merkle_db) if merkle_db else None)


def key_destinations(seal: PackedSealConfig, home: Path, taken: set[Path]) -> dict[str, Path]:
    """Member path -> the path the configuration names, for the files that may go there.

    Only inside *home*: a path in a set must not choose what is written elsewhere.
    *taken* are the destinations of the set's other members.
    """
    found: dict[str, Path] = {}
    root = home.resolve()
    for named, member in seal.files.values():
        if member is None or not named.is_absolute() or named.suffix not in _KEY_SUFFIXES:
            continue
        try:
            target = named.resolve()
        except (OSError, RuntimeError):  # a link loop
            continue
        if target.is_relative_to(root) and target not in taken and not target.is_dir():
            # The resolved path: making the folders of "made/../.." would create "made",
            # which may be outside the home.
            found[member.path] = target
    return found


def seal_problems(
    seal: PackedSealConfig,
    home: Path,
    destinations: dict[str, Path],
    *,
    config_read_by_capture: Optional[Path],
) -> list[str]:
    """Why capture on this host would not seal as the set's configuration says.

    *destinations* maps every ``seal-config`` member path to where it was written.
    *config_read_by_capture* is None when the caller chose the configuration directory.
    """
    problems: list[str] = []
    restored = destinations[seal.config.path]
    if config_read_by_capture is not None and not _holds(config_read_by_capture, seal.config):
        problems.append(
            f"capture reads {printable(str(config_read_by_capture))}, not the restored "
            f"{printable(str(restored))} (set {SEAL_CONFIG_ENV}, or move the file)"
        )
    if not seal.files:
        problems.append(f"{printable(str(restored))} names no key that can be checked")
    for key, (named, member) in seal.files.items():
        where = f"novaseal.yaml {key} names {printable(str(named))}"
        copy = (
            f"the set's copy is at {printable(str(destinations[member.path]))}"
            if member is not None
            else "the set does not carry that file: copy it from your own key backup"
        )
        if not named.is_file():
            problems.append(f"{where}, which is not there; {copy}")
        elif member is not None and not _holds(named, member):
            problems.append(f"{where}, which is another file than the one backed up; {copy}")
    if seal.merkle_db and "://" not in seal.merkle_db and not os.environ.get(
        "NOVAFABRIC_SEAL_DB_PATH"
    ):
        log = _expanded(seal.merkle_db)
        if (home / MERKLE_DB).is_file() and not log.is_file():
            problems.append(
                f"novaseal.yaml merkle_db names {printable(str(log))}, which is not there; "
                f"the restored log is at {printable(str(home / MERKLE_DB))}"
            )
    return problems


def _expanded(value: str) -> Path:
    """*value* with ``~`` expanded; as written when its user is not known here."""
    try:
        return Path(value).expanduser()
    except RuntimeError:
        return Path(value)


def _holds(path: Path, member: BackupMember) -> bool:
    """Whether the file at *path* is byte for byte *member*."""
    try:
        if not path.is_file():  # never open a pipe
            return False
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return False
    return digest == member.sha256.removeprefix("sha256:")
