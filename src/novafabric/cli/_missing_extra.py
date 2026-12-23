"""Turn an ``ImportError`` for an optional dependency into one line naming its extra.

Commands import optional packages lazily, at many depths, so the guard lives in one
place (the root group) rather than at every import.
"""

from __future__ import annotations

from novafabric.cli._extras import install_command

#: Import name → extras that provide it. Where two unrelated features share a
#: package, both are listed: the import name cannot say which one was wanted.
MODULE_EXTRAS: dict[str, tuple[str, ...]] = {
    "a2a": ("a2a",),
    "agents": ("openai-agents",),
    "alembic": ("server",),
    "asyncpg": ("server",),
    "azure": ("worm-azure", "seal-azure"),
    "blake3": ("scale",),
    "boto3": ("worm-s3", "seal-aws"),
    "botocore": ("worm-s3", "seal-aws"),
    "cachetools": ("scale-kg",),
    "clickhouse_connect": ("clickhouse",),
    "community": ("serve",),
    "duckdb": ("query",),
    "fastapi": ("server",),
    "fastavro": ("avro",),
    "google": ("worm-gcs", "seal-gcp"),
    "gremlin_python": ("janusgraph",),
    "jwt": ("server",),
    "kuzu": ("lineage-kuzu",),
    "lxml": ("saml",),
    "multipart": ("server",),
    "nats": ("nats",),
    "opentelemetry.proto": ("otlp",),
    "presidio_analyzer": ("compliance",),
    "prometheus_client": ("server",),
    "psycopg": ("server",),
    "psycopg_pool": ("server",),
    "pyarrow": ("scale",),
    "pyiceberg": ("scale",),
    "pynvml": ("energy-gpu",),
    "pyshacl": ("spkg",),
    "rdflib": ("spkg",),
    "signxml": ("saml",),
    "sigstore": ("sigstore",),
    "sqlalchemy": ("server",),
    "starlette": ("server",),
    "uvicorn": ("server",),
    "watchdog": ("watch",),
    "weasyprint": ("compliance",),
    "zstandard": ("ocs-compress",),
}

# Under these command groups a shared package comes from a more specific extra.
_BY_COMMAND: dict[str, dict[str, str]] = {
    "serve": dict.fromkeys(("fastapi", "starlette", "uvicorn", "duckdb", "pyarrow"), "serve"),
    "lineage-store": {"pyarrow": "lineage-migration"},
}


def missing_extra_message(exc: ImportError, command: str | None) -> str | None:
    """The one-line refusal for *exc*, or ``None`` when it is not about an extra.

    ``None`` means a real defect (or a package no extra provides): the caller must
    let it propagate.
    """
    name = exc.name or ""
    top = name.split(".")[0]
    key = "opentelemetry.proto" if name.startswith("opentelemetry.proto") else top
    extras = MODULE_EXTRAS.get(key)
    if extras is None:
        # Modules that already wrote their own hint (no ``name`` set).
        return f"error: {exc}" if "novafabric[" in str(exc) else None
    override = _BY_COMMAND.get(command or "", {}).get(key)
    if override:
        extras = (override,)
    commands = "  or  ".join(install_command(extra) for extra in extras)
    return f"error: '{name}' is not installed. Install it with: {commands}"
