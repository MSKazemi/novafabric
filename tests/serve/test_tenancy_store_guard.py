"""A SQL store that a route module uses must be declared in ``STORE_TENANCY`` (ADR-0229 D1).

The rule reads the source, so it needs no list of route modules and no judgement:
a module that ``serve`` or ``server`` imports, directly or through other modules, and
that defines a SQL table, is a store.

A store made of plain files (saved views, ratchet state, a folder of bundles) has no such
mark. It usually does have a name: a path under the NovaFabric home, or a variable that
moves it. Each such name in those modules is listed below, with its store or with why it
is none. Not seen: a folder under a directory an operator or caller chooses (the capsule
directory), a name built from another value, and state held in memory.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import novafabric
from novafabric.serve.tenancy import STORE_TENANCY

_SRC = Path(novafabric.__file__).parent.parent
_SQL_TABLE = re.compile(r"CREATE\s+(?:VIRTUAL\s+)?TABLE", re.IGNORECASE)

#: A module with its own table that belongs to a store declared under another module.
_PART_OF_ANOTHER_STORE = {
    # The metadata store is declared by its row-level security rules. Both backends
    # filter reads and tenant deletes by ``tenant_id``; the other two modules change
    # the schema of those same tables.
    "novafabric.metadata_store.sqlite": "metadata_store",
    "novafabric.metadata_store.postgres": "metadata_store",
    "novafabric.metadata_store._signature_key": "metadata_store",
    "novafabric.metadata_store.version_table": "metadata_store",
    "novafabric.object_capsule_store.rebuild": "object_capsule_store",
    # The upload queue of the object store: every row carries the tenant of its capsule.
    "novafabric.object_capsule_store.local_wal": "object_capsule_store",
    # A cache over the session manifests, with no tenant column either.
    "novafabric.session.index": "sessions",
    # ``nova pii dek`` copies a row of ``dek.db`` into a table of its own before it changes
    # one. Behind the routes only as far as the command modules import one another.
    "novafabric.pii.dek.dek_rows": "dek_store",
}

#: A module whose tables live in memory, for one question, so there is no store to declare.
_KEEPS_NOTHING = {"novafabric.query.engine"}


#: Functions that answer a folder of NovaFabric's own state.
_STATE_FOLDERS = {"nova_home", "seal_data_dir", "user_config_dir"}
#: Names that code gives the answer of one of them, when it is handed on.
_HOME_NAMES = {"home", "nova_home", "nova_data", "data_home"}
#: An environment variable that names a file or a folder.
_PATH_VARIABLE = re.compile(r"NOVA(FABRIC)?_[A-Z0-9_]*_(DIR|PATH|FILE|LOG|DB)")


#: A name under a state folder, or a variable that names a path, and the store it belongs to.
_STORE_OF_NAME: dict[str, str] = {
    "NOVAFABRIC_AUDIT_LOG_PATH": "audit_log",
    "NOVAFABRIC_CAPSULE_DIR": "capsule_dir",
    "NOVAFABRIC_DASHBOARD_AUDIT_FILE": "dashboard_audit_log",
    "NOVAFABRIC_DB_PATH": "asset_registry",
    "NOVAFABRIC_EVIDENCE_DIR": "evidence_bundle_dir",
    "NOVAFABRIC_EXPERIMENTS_DIR": "experiment_store",
    "NOVAFABRIC_INCIDENTS_DB_PATH": "incident_store",
    "NOVAFABRIC_JOBS_DB": "replay_jobs",
    "NOVAFABRIC_METADATA_DB_PATH": "metadata_store",
    "NOVAFABRIC_OTLP_LOG_DIR": "otlp_log_store",
    "NOVAFABRIC_RATCHET_DIR": "ratchet_state",
    "NOVAFABRIC_SEAL_DB_PATH": "seal_log",
    "NOVAFABRIC_SERVER_DB_PATH": "workspace_store",
    "NOVAFABRIC_SESSION_DIR": "sessions",
    "NOVAFABRIC_SPOOL_DIR": "event_spool",
    "NOVAFABRIC_TOOL_PERMISSION_DB_PATH": "tool_permission_index",
    "NOVAFABRIC_VIEWS_DIR": "saved_views",
    "NOVA_ALERTS_AUDIT_LOG": "audit_log",
    "NOVA_BACKUP_DIR": "backup_sets",
    "NOVA_BYPASS_NOTIFY_FILE": "bypass_notify_file",
    "NOVA_COLLECTOR_HEALTH_FILE": "collector_health",
    "NOVA_DASHBOARD_DUCKDB_PATH": "topology_store",
    "NOVA_EVENTS_LOG": "events_log",
    "NOVA_EVIDENCE_DUCKDB_PATH": "evidence_fabric",
    "NOVA_KG_ALIAS_DB": "kg_alias_table",
    "NOVA_KG_PATH": "knowledge_graph",
    "NOVA_KG_QUEUE_DB": "kg_review_queue",
    "NOVA_KUZU_DB_PATH": "kuzu_lineage",
    "NOVA_KUZU_PATH": "kuzu_lineage",
    "NOVA_OBJECT_STORE_PATH": "object_store_files",
    "capsules": "capsule_dir",
    "collector-health.json": "collector_health",
    "compliance/redaction_subject_idx.db": "redaction_subject_index",
    "compliance/tool_permission_idx.db": "tool_permission_index",
    "dashboard-audit.jsonl": "dashboard_audit_log",
    "dashboard.duckdb": "topology_store",
    "dashboards": "dashboards",
    "dek.db": "dek_store",
    "erasure.db": "erasure_queue",
    "evidence": "evidence_bundle_dir",
    "evidence.duckdb": "evidence_fabric",
    "evidence/erasure": "erasure_receipts",
    "experiments": "experiment_store",
    "exports": "export_dir",
    "incidents.db": "incident_store",
    "jobs.db": "replay_jobs",
    "keys": "signing_keys",
    "metadata.db": "metadata_store",
    "novaseal-merkle.db": "seal_log",
    "object_store": "object_store_files",
    "otlp-logs": "otlp_log_store",
    "otlp-requests/index.db": "otlp_resend_index",
    "promote": "promotion_bundle_store",
    "query-index.db": "query_row_cache",
    "registries": "hold_ledger",
    "registry.db": "asset_registry",
    "replays": "replay_results",
    "runs": "capsule_dir",
    "seal/ratchet": "ratchet_state",
    "server.yaml": "server_config",
    "sessions": "sessions",
    "sigstore": "sigstore_bundle_store",
    "spool": "event_spool",
    "tokens.jsonl": "issued_tokens",
    "tsa_nonces.db": "tsa_nonce_store",
    "tv5_snapshots": "topology_snapshots",
    "views": "saved_views",
}

#: Names behind the routes that are no store a route answers from, by the reason.
_NOT_A_STORE: dict[str, set[str]] = {
    "a secret or key of the server, and no record of a caller": {
        ".env",
        ".serve-token",
        ".server-token",
        "NOVAFABRIC_KEYRING_DIR",
        "NOVAFABRIC_OFFLINE_KEY_PATH",
        "NOVAFABRIC_WEBHOOKS_KEK_PATH",
        "NOVA_OBJECT_STORE_KEK_PATH",
        "NOVA_OBJECT_STORE_TENANT_KEK_DIR",
        "NOVA_TLS_CERT_PATH",
        "NOVA_TLS_KEY_PATH",
    },
    "a setting, rule file or library that an operator provides and the routes only read": {
        "NOVAFABRIC_POLICY_BUNDLE_PATH",
        "NOVAFABRIC_SERVE_ALLOW_ANY_PATH",
        "NOVA_LIBSPOOL_PATH",
        "config.yaml",
        "evidence-trusted-keys.pem",
        "masking.yaml",
        "novaseal.yaml",
        "policy/bundle",
        "promote-signers.yaml",
        "url_registry.yaml",
    },
    "set by a replay for its own child process": {
        "NOVAFABRIC_CAPTURE_OBSERVE_CAPSULE_DIR",
        "NOVAFABRIC_CAPTURE_SITE_DIR",
        "NOVAFABRIC_REPLAY_EVENTS_PATH",
        "NOVAFABRIC_REPLAY_OBSERVE_EVENTS_PATH",
        "NOVAFABRIC_REPLAY_QUEUE_PATH",
        "NOVAFABRIC_REPLAY_SITE_DIR",
        "NOVAFABRIC_REPLAY_TOOL_POLICY_PATH",
        "NOVAFABRIC_REPLAY_TOOL_QUEUE_PATH",
    },
    # The PII gate's staging is switched off, and only ``nova pii dek`` writes the row copies.
    "no route reads or writes what is in it": {"dek-row-backups", "legal_hold"},
    "the socket of the capture daemon, which holds nothing": {"run"},
}


def _file_of(module: str) -> Path | None:
    path = _SRC.joinpath(*module.split("."))
    for candidate in (path / "__init__.py", path.with_suffix(".py")):
        if candidate.is_file():
            return candidate
    return None


def _imports(module: str) -> Iterator[tuple[str, str | None]]:
    """``(module, name)`` for every import in *module*, those inside functions included."""
    source = _file_of(module)
    assert source is not None, module
    package = module.split(".")
    if source.name != "__init__.py":
        package = package[:-1]
    for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom):
            parts = package[: len(package) - node.level + 1] if node.level else []
            target = ".".join(parts + ([node.module] if node.module else []))
            for alias in node.names:
                yield target, alias.name
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, None


def _reached(module: str, name: str | None) -> str | None:
    """The module an import names: the submodule when *name* is one, else *module*."""
    if not module.startswith("novafabric"):
        return None
    if name and _file_of(f"{module}.{name}"):
        return f"{module}.{name}"
    return module if _file_of(module) else None


def _modules_behind_the_routes() -> set[str]:
    """``serve``, ``server`` and all they import, through any number of modules.

    The source is parsed, never imported. Each module is read once, so the walk ends,
    import cycles included. A parent package that Python runs on the way to a submodule
    is not followed: no import names what it re-exports.
    """
    used = set()
    for part in ("serve", "server"):
        for path in (_SRC / "novafabric" / part).rglob("*.py"):
            names = path.relative_to(_SRC).with_suffix("").parts
            used.add(".".join(names[:-1] if path.name == "__init__.py" else names))
    unread = list(used)
    while unread:
        for target, name in _imports(unread.pop()):
            found = _reached(target, name)
            if found and found not in used:
                used.add(found)
                unread.append(found)
    return used


def _sql_stores() -> set[str]:
    found = set()
    for module in _modules_behind_the_routes():
        source = _file_of(module)
        assert source is not None, module
        if _SQL_TABLE.search(source.read_text(encoding="utf-8")):
            found.add(module)
    return found


def _text(node: ast.expr, constants: dict[str, str]) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return constants.get(node.id) if isinstance(node, ast.Name) else None


def _under_state_folder(node: ast.expr, homes: set[str], constants: dict[str, str]) -> str | None:
    """The path of *node* below a state folder, as far as it is written out."""
    if isinstance(node, ast.Call):
        func = node.func
        called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
        if called in _STATE_FOLDERS:
            return ""
        # The folder of a project: ``Path(".novafabric")``.
        return "" if [_text(a, constants) for a in node.args] == [".novafabric"] else None
    if isinstance(node, ast.Name):
        return "" if node.id in homes else None
    if isinstance(node, ast.Attribute):
        return "" if node.attr == "data_home" else None
    if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)):
        return None
    segment = _text(node.right, constants)
    if segment == ".novafabric":
        return ""
    above = _under_state_folder(node.left, homes, constants)
    if above is None or segment is None:
        return above
    return f"{above}/{segment}".lstrip("/")


def _file_store_names() -> set[str]:
    """Paths below a state folder, and variables that name a path, behind the routes."""
    found: set[str] = set()
    for module in _modules_behind_the_routes():
        source = _file_of(module)
        assert source is not None, module
        tree = ast.parse(source.read_text(encoding="utf-8"))
        constants = {
            target.id: node.value.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        homes = _HOME_NAMES | {
            target.id
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign) and _under_state_folder(node.value, set(), {}) == ""
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        joins = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div)
        ]
        # ``home / "a" / "b"`` is one name, ``a/b``: the inner join is not a name of its own.
        inner = {id(node.left) for node in joins if _text(node.right, constants) is not None}
        for node in joins:
            if id(node) not in inner:
                path = _under_state_folder(node, homes, constants)
                if path:
                    found.add(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _PATH_VARIABLE.fullmatch(node.value):
                    found.add(node.value)
    return found


def test_every_sql_store_behind_the_routes_is_declared() -> None:
    declared = {decl.module for decl in STORE_TENANCY.values()}
    missing = sorted(_sql_stores() - declared - set(_PART_OF_ANOTHER_STORE) - _KEEPS_NOTHING)

    assert not missing, (
        f"serve or server imports these SQL stores and STORE_TENANCY does not declare them: "
        f"{missing}. Declare each one in serve/tenancy.py."
    )


def test_the_scan_reaches_the_stores_it_is_meant_to() -> None:
    """A scan that found nothing would pass the test above."""
    found = _sql_stores()

    # Imported inside a route function, at module level, and through a package.
    assert "novafabric.server.rbac_store" in found
    assert "novafabric.server.api_keys" in found
    assert "novafabric.jobs.store" in found
    assert "novafabric.query.content_index" in found
    # Three imports away: a route, ``retention.external``, the PostgreSQL backend.
    assert "novafabric.metadata_store.version_table" in found
    # The store that a walk of one import missed.
    assert "novafabric.trust.novaseal.nonce_store" in found


def test_a_store_several_imports_away_from_a_route_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route imports ``middle``, which reaches the store through a package: and a cycle."""
    tree = {
        "__init__.py": "",
        "serve/__init__.py": "",
        "serve/routes.py": "def route() -> None:\n    from novafabric.middle import thing\n",
        "server/__init__.py": "",
        "middle.py": "from novafabric.deeper import thing\n",
        "deeper/__init__.py": "from .inner import thing\n",
        "deeper/inner.py": "from .. import store\n",
        "store.py": 'from novafabric import middle\nDDL = "CREATE TABLE t (x)"\n',
        "unused.py": 'DDL = "CREATE TABLE u (x)"\n',
    }
    for name, source in tree.items():
        path = tmp_path / "novafabric" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_SRC", tmp_path)

    assert _sql_stores() == {"novafabric.store"}


def test_the_exceptions_are_still_needed() -> None:
    found = _sql_stores()

    for module, store in _PART_OF_ANOTHER_STORE.items():
        assert module in found, f"{module} no longer needs an exception"
        assert store in STORE_TENANCY
    assert _KEEPS_NOTHING <= found


def test_a_module_that_keeps_nothing_only_opens_memory_databases() -> None:
    for module in _KEEPS_NOTHING:
        source = _file_of(module)
        assert source is not None, module
        opened = {
            ast.unparse(node.args[0])
            for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "connect"
        }
        assert opened == {"':memory:'"}, module


def test_every_file_store_name_behind_the_routes_is_classified() -> None:
    listed = set(_STORE_OF_NAME).union(*_NOT_A_STORE.values())
    missing = sorted(_file_store_names() - listed)

    assert not missing, (
        f"new file or folder names behind serve or server: {missing}. Declare the store in "
        "serve/tenancy.py and add the name to _STORE_OF_NAME here, or add it to _NOT_A_STORE "
        "under the reason why it holds nothing a route answers with."
    )


def test_the_listed_file_store_names_are_current() -> None:
    not_stores = set().union(*_NOT_A_STORE.values())

    assert sorted((set(_STORE_OF_NAME) | not_stores) - _file_store_names()) == []
    assert sorted(set(_STORE_OF_NAME) & not_stores) == []
    assert sorted(set(_STORE_OF_NAME.values()) - set(STORE_TENANCY)) == []


def test_a_new_file_store_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = {
        "__init__.py": "",
        "server/__init__.py": "",
        "serve/__init__.py": "",
        "serve/routes.py": "from novafabric import store\n",
        "store.py": (
            "from pathlib import Path\n"
            'FILE = "by-constant.jsonl"\n'
            "def paths() -> None:\n"
            '    nova_home() / "called"\n'
            "    base = _paths.nova_home()\n"
            '    base / "nested" / "file.db"\n'
            "    home / FILE\n"
            '    seal_data_dir() / "seals" / run_id\n'
            '    Path(".novafabric") / "of-the-project"\n'
            '    Path.cwd() / ".novafabric" / "also-of-the-project"\n'
            '    os.environ.get("NOVA_NEW_STORE_DIR")\n'
            '    elsewhere / "not-state"\n'
        ),
    }
    for name, source in tree.items():
        path = tmp_path / "novafabric" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_SRC", tmp_path)

    assert _file_store_names() == {
        "called",
        "nested/file.db",
        "by-constant.jsonl",
        "seals",
        "of-the-project",
        "also-of-the-project",
        "NOVA_NEW_STORE_DIR",
    }
