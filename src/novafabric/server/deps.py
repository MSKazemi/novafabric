"""FastAPI dependency providers for the NovaFabric multi-user server."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated

from fastapi import Depends, Request

from novafabric._paths import default_capsule_dir
from novafabric.metadata_store import MetadataStore as _MetadataStore
from novafabric.metadata_store import get_metadata_store
from novafabric.retention.holds import HoldLocations
from novafabric.server.capsule_store import CapsuleStore, FilesystemCapsuleStore
from novafabric.server.config import ServerConfig
from novafabric.server.errors import UnsupportedWithObjectStoreError


def get_config(request: Request) -> ServerConfig:
    """Retrieve the ServerConfig attached to the app state."""
    cfg: ServerConfig = request.app.state.config
    return cfg


def get_db_path(
    config: Annotated[ServerConfig, Depends(get_config)],
) -> Path | None:
    """Return the SQLite db path (or None for default) from config."""
    if config.db_path:
        return Path(config.db_path)
    return None


#: Route parameter type for the registry database this server was configured with
#: (``server.db_path`` / ``NOVAFABRIC_SERVER_DB_PATH``; ``None`` = the default
#: registry). Every registry-store call in a route passes it on (review server-05).
DbPath = Annotated[Path | None, Depends(get_db_path)]


def get_capsule_dir(
    config: Annotated[ServerConfig, Depends(get_config)],
) -> Path:
    """Return the capsule storage directory from config, creating it if absent."""
    capsule_dir = default_capsule_dir()
    capsule_dir.mkdir(parents=True, exist_ok=True)
    return capsule_dir


def get_hold_locations(request: Request) -> HoldLocations:
    """The app's one memory of where holds were seen; every delete check takes it."""
    locations: HoldLocations = request.app.state.hold_locations
    return locations


def get_capsule_store(
    capsule_dir: Annotated[Path, Depends(get_capsule_dir)],
    request: Request,
) -> CapsuleStore:
    """The store built at start-up, else the filesystem one over :func:`get_capsule_dir`."""
    store: CapsuleStore | None = getattr(request.app.state, "capsule_store", None)
    return store if store is not None else FilesystemCapsuleStore(capsule_dir)


def require_local_capsules(
    config: Annotated[ServerConfig, Depends(get_config)],
) -> None:
    """Refuse a route that works on a capsule directory when capsules are elsewhere.

    Without this it would act on whatever the local directory holds under that id.
    """
    if config.capsule_store.backend != "filesystem":
        raise UnsupportedWithObjectStoreError(
            "this operation is not supported when capsules are kept in an object store"
        )


@lru_cache(maxsize=1)
def _cached_metadata_store() -> _MetadataStore:
    store = get_metadata_store()
    store.bootstrap()
    return store


def get_metadata_store_dep() -> _MetadataStore:
    """FastAPI dependency: returns the configured MetadataStore singleton."""
    return _cached_metadata_store()
