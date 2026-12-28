import atexit
import contextlib
import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import _cli_command_cache
import _data_roots
import _live_audit_guard
import _logger_registry  # noqa: F401 -- patches pytest's log capture on import
import pytest
from _coverage_memory import pytest_runtest_logfinish  # noqa: F401 -- a hook
from _data_roots import changed_state_files, real_state_dirs, state_files, stray_data_roots
from _directory_fixtures import (  # noqa: F401 -- fixtures
    _clean_events_env,
    _fresh_deprecation_registry,
    _self_signed_promote_fixtures,
    admin_cert_path,
    admin_key_path,
    approver_cert_path,
    approver_key_path,
    approver_subject,
    local_bundle_store,
    local_policy_store,
    no_sleep,
    proposer_cert_path,
    proposer_key_path,
    proposer_subject,
    webhook_server,
)
from _setup_traceback import pytest_runtest_makereport  # noqa: F401 -- a hook
from _shard import ShardPlugin, ShardSpec, ShardSpecError

# Real shutil.which captured at import, before any test can monkeypatch it (TEST-OPA-1).
_REAL_WHICH = shutil.which

# One colour environment for the whole session, on every machine. Typer reads
# GITHUB_ACTIONS / FORCE_COLOR / PY_COLORS once, when `typer.rich_utils` is first
# imported, and forces a colour terminal if any is set. GitHub sets the first, so
# Rich wrote ANSI escapes *inside* option names in CI only, and a plain
# `"--flag" in result.output` failed there and passed everywhere else (issue #21;
# again in v0.106.0). This must run before anything imports typer, which is why it
# sits at module level in the root conftest. Tests that exercise colour set it
# themselves. Guarded by tests/test_hermetic_colour_env.py.
os.environ["_TYPER_FORCE_DISABLE_TERMINAL"] = "1"
for _colour_var in ("FORCE_COLOR", "PY_COLORS", "COLORTERM"):
    os.environ.pop(_colour_var, None)


#: Fixtures that *start* a container. A test is a container test iff it requests
#: one of these, directly or transitively — so this set is the single place the
#: tier is defined, and derived fixtures (``pg_store``, ``age_store``,
#: ``jg_store``, …) are covered automatically by pytest's own fixture closure.
#:
#: Adding a new container fixture without adding it here is caught by
#: ``tests/docs/test_container_marker_is_complete.py``, not by review.
CONTAINER_FIXTURES = frozenset(
    {
        "postgres_url",  # tests/metadata_store/conftest.py (+ two function-scoped overrides)
        "postgres_dsn",  # tests/lineage/test_postgres_backend.py
        "age_dsn",  # tests/lineage/test_age_backend.py
        "age_compose_dsn",  # tests/deploy/test_age_compose_integration.py
        "janusgraph_endpoint",  # tests/lineage/test_janusgraph_backend.py
        "restore_target_dsn",  # tests/metadata_store/test_backup_pg_restore.py
        "oci_registries",  # tests/test_release_image_registry.py, tests/deploy/conftest.py (two registry:2)
        "live_docker_daemon",  # tests/test_runners_docker.py (live smoke)
        "nats_docker",  # tests/deploy/test_hpc_hub_{auth,delivery}.py (nats-server hub + leaf)
        "seaweedfs_s3_endpoint",  # tests/server/test_s3_capsule_store_seaweedfs.py
    }
)


def pytest_report_header() -> str:
    # Which hermetic backend can run depends on the kernel, and a run log names it nowhere else.
    return f"kernel: {platform.system()} {platform.release()}"


#: A ``str``/``bytes`` parameter longer than this gets a short id.
_LONG_PARAM = 200


def pytest_make_parametrize_id(val: object, argname: str) -> str | None:
    """Keep a long parameter value out of the test id.

    pytest escapes the whole value into the id (up to 4 MB here) and keeps it in the node
    id, name and keywords, in every xdist worker and in the controller.
    """
    if not isinstance(val, str | bytes) or len(val) <= _LONG_PARAM:
        return None
    raw = val if isinstance(val, bytes) else val.encode("utf-8", "surrogatepass")
    return f"{argname}-{len(val)}-{hashlib.sha256(raw).hexdigest()[:12]}"


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("shard", "split the suite across CI jobs (tests/_shard.py)")
    group.addoption(
        "--shard",
        metavar="I/N",
        default=None,
        help="run only shard I of N (duration-balanced, by test file)",
    )
    group.addoption(
        "--shard-manifest",
        metavar="PATH",
        default=None,
        help="write the node ids this run selected to PATH, one per line",
    )


#: ``NOVA_*`` names with one of these endings say where the product writes, or what it runs.
_NOVA_SINK_SUFFIXES = ("_PATH", "_DIR", "_DB", "_LOG", "_FILE", "_COMMAND", "_INVENTORY")
#: ...except this one, which CI sets to collect a test's own transcript.
_NOVA_TEST_OPT_INS = frozenset({"NOVA_MCP_INSPECTOR_LOG"})


def _redirect_the_home(home: Path) -> None:
    """Point ``HOME``, the base of every default data location, at *home*.

    Never undone, like the rest of the process isolation. Tool caches and tool settings
    that live under the real home stay where they are.
    """
    real = Path.home()
    os.environ.setdefault("XDG_CACHE_HOME", str(real / ".cache"))
    for name, sub in (
        ("DOCKER_CONFIG", ".docker"),
        ("GOPATH", "go"),
        ("CARGO_HOME", ".cargo"),
        ("RUSTUP_HOME", ".rustup"),
    ):
        if (real / sub).is_dir():
            os.environ.setdefault(name, str(real / sub))
    home.mkdir()
    os.environ["HOME"] = str(home)
    # Unset, both fall back to ``HOME``. A test that moves ``HOME`` then moves them too.
    os.environ.pop("XDG_CONFIG_HOME", None)
    os.environ.pop("XDG_STATE_HOME", None)
    _data_roots.PROCESS_HOME = home.resolve()


def _isolate_the_process(config: pytest.Config) -> None:
    """Point ``HOME`` and the data variables of the whole test process at a throwaway directory.

    The fixtures below cover fixtures and tests, not test-module import, nor a thread or
    exit handler that outlives the session: there their undo restores what was here before,
    so this is never undone. An xdist controller runs no test and is left alone, so that its
    workers still start from the shell's values, which the live-data guards are built from.
    Guarded by ``tests/test_hermetic_process_env.py``.
    """
    if config.getoption("dist", "no") != "no" and not hasattr(config, "workerinput"):
        return
    home = tempfile.mkdtemp(prefix="nova-test-process-")
    # Registered before any test module is imported, so it runs after their exit handlers.
    atexit.register(shutil.rmtree, home, ignore_errors=True)
    _redirect_the_home(Path(home) / "user-home")
    # These configure live-service tests and are read at module level; no product code
    # reads the ``SLURM`` ones, which the Slurm test bed sets for the live tests.
    _apply_hermetic_env(
        pytest.MonkeyPatch(),
        Path(home),
        keep=("NOVAFABRIC_TEST_", "NOVAFABRIC_AGE_TEST_", "NOVAFABRIC_SLURM_"),
    )


def pytest_configure(config: pytest.Config) -> None:
    _isolate_the_process(config)
    # Reuse the built click command across CliRunner.invoke calls (most of the CLI
    # tests' time was rebuilding an identical ~1,100-command tree). See the module.
    _cli_command_cache.install()
    if os.environ.get("NOVA_REQUIRE_DOCKER") == "1":
        # Container fixtures skip without a daemon. Where CI must have one, that
        # skip would hide every test behind it, so the run stops here instead.
        import _docker_image

        if not _docker_image.docker_daemon_answers():
            raise pytest.UsageError("NOVA_REQUIRE_DOCKER=1 but no Docker daemon answers")
    shard = config.getoption("--shard")
    manifest = config.getoption("--shard-manifest")
    if shard or manifest:
        try:
            spec = ShardSpec.parse(shard) if shard else None
        except ShardSpecError as exc:
            raise pytest.UsageError(str(exc)) from exc
        config.pluginmanager.register(
            ShardPlugin(spec, Path(manifest) if manifest else None), "novafabric-shard"
        )
    config.addinivalue_line(
        "markers",
        "real_opa: do NOT force NoopEngine — let get_policy_engine() select the "
        "real OpaEngine when the opa binary is installed.",
    )
    config.addinivalue_line(
        "markers",
        "bwrap_e2e: runs a real bubblewrap sandbox. CI's integration job runs these "
        "as root and fails on a skip.",
    )
    config.addinivalue_line(
        "markers",
        "ray_e2e: installs Ray Serve from PyPI and runs the Ray Serve example for real "
        "(Linux, uv, passwordless sudo, network). Skipped unless selected with -m ray_e2e.",
    )
    config.addinivalue_line(
        "markers",
        "container: needs a live Docker daemon (testcontainers, or the docker "
        "CLI). Applied automatically to any test whose fixture closure includes "
        "a container fixture; deselect with -m 'not container' (what `make "
        "test-fast` does). CI's unit job runs the tier in full.",
    )


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Mark every test whose fixture closure starts a container.

    Tiering used to be done with ``--ignore=tests/metadata_store``, which is a
    *directory*-level instrument for a *dependency*-level property: 17 of that
    directory's 20 test files never touch Docker, and skipping them is how a
    docstring regression survived seven passes of the fast gate. Keying on the
    fixture closure instead means the marker follows what a test actually needs,
    and nobody has to remember to decorate anything.
    """
    for item in items:
        needed = CONTAINER_FIXTURES.intersection(getattr(item, "fixturenames", ()))
        if not needed:
            continue
        item.add_marker(pytest.mark.container)
        # ...and pin it to an xdist group keyed by the container(s) it needs.
        #
        # Container fixtures here are module- or session-scoped, but under xdist
        # every worker has its own session, so a module whose tests scatter across
        # N workers starts N copies of the same container. tests/metadata_store
        # already solved this for its Postgres (see that conftest's own hook); the
        # reasoning was never extended to the heavier fixtures, and measurement on
        # 2026-09-09 showed why it must be: `-n 4` over the container tier started
        # THREE simultaneous janusgraph JVMs at 3.4-4.4 GiB each -- 12.1 GiB of a
        # 12.8 GiB peak, plus up to 4 concurrent Postgres containers. A JVM sizes
        # its default max heap to a fraction of host RAM, so this scales with the
        # machine and is worst exactly where it hurts: CI's unit job runs this tier
        # in full on a 16 GB hosted runner, and had been dying there -- six runs
        # killed by a runner shutdown signal at exactly [ 38%], zero FAILED tests,
        # which is where the lineage container modules begin.
        #
        # Keying the group on the fixture set means one container per fixture
        # instead of one per (fixture x worker), and it follows what a test
        # actually needs -- the same principle as the marker above, so a new
        # container fixture is covered the moment it is added to CONTAINER_FIXTURES.
        # An explicit xdist_group already on the item (tests/metadata_store,
        # tests/jobs) is left alone: it is more specific than anything inferred here.
        #
        # `tryfirst` on this hook is load-bearing. pytest-xdist reads the
        # `xdist_group` mark in its OWN pytest_collection_modifyitems
        # (xdist/remote.py) and encodes it into the item's nodeid; a conftest
        # implementation without `tryfirst` runs after that, so a mark added here
        # would never be seen and this whole block would be inert while still
        # looking correct. Measured on the janusgraph module, `-n 4
        # --dist=loadgroup`: without `tryfirst` 4 containers and 119 s, with it
        # 1 container and 53 s. Over the whole container tier the peak container
        # footprint went 13.38 GiB -> 4.48 GiB and the tier 317 s -> 109 s.
        if item.get_closest_marker("xdist_group") is None:
            item.add_marker(
                pytest.mark.xdist_group("container-" + "-".join(sorted(needed)))
            )


def _apply_hermetic_env(
    monkeypatch: pytest.MonkeyPatch, home: Path, *, keep: tuple[str, ...] = ()
) -> None:
    """Strip every ``NOVAFABRIC_*`` var and ``NOVA_*`` write target; point data under *home*.

    Names starting with one of *keep* are left in place.
    """
    for key in list(os.environ):
        if key.startswith("NOVAFABRIC_") and not key.startswith(keep):
            monkeypatch.delenv(key, raising=False)
        if key.startswith("NOVA_") and key.endswith(_NOVA_SINK_SUFFIXES):
            if key not in _NOVA_TEST_OPT_INS:
                monkeypatch.delenv(key, raising=False)
    # Databases a capsule delete connects to, and with an opt-in deletes from. By name:
    # other ``NOVA_*_DSN`` and ``_URL`` names are how a live test gets its server.
    for key in ("NOVA_DSN", "NOVA_JANUSGRAPH_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home / ".nova-home-hermetic"))
    # ``TestClient``'s host name. An ``insecure_no_auth`` server answers only listed names.
    monkeypatch.setenv("NOVAFABRIC_SERVER_ALLOWED_HOSTS", "testserver")
    # Not a NOVAFABRIC_* name, so the loop above misses it: the compose bundle's data root
    # (``kg/`` resolves from it) would otherwise be whatever the developer's shell exports.
    monkeypatch.setenv("NOVA_DATA_DIR", str(home / ".nova-data-hermetic"))
    monkeypatch.setenv(
        "NOVAFABRIC_AUDIT_LOG_PATH",
        str(home / ".nova-home-hermetic" / "audit-hermetic.jsonl"),
    )
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".xdg-data-hermetic"))
    # The promote keyring is user-global (~/.config), not under NOVAFABRIC_HOME:
    # without this a test that mints a key writes the developer's real keyring.
    monkeypatch.setenv("NOVAFABRIC_KEYRING_DIR", str(home / ".keyring-hermetic"))


@pytest.fixture(scope="session", autouse=True)
def _hermetic_session_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """The hermetic environment for everything that runs *outside* a test function.

    Pytest sets up module- and session-scoped fixtures **before** function-scoped
    autouse fixtures, so ``_hermetic_novafabric_env`` below never covered them: a
    module-scoped fixture saw the developer's shell. Two of them ran
    ``nova export-evidence`` (``tests/seal/test_verify_evidence_bundle_signatures.py``,
    ``tests/serve/test_evidence_verify_matches_cli.py``), and every full run appended
    ``actor: cli`` ``policy.allow`` entries to the live
    ``~/.local/share/novafabric/audit.jsonl`` (review r6, 2026-10-23). This applies the
    same environment for the whole session; the per-test fixture still gives each test
    its own directories on top of it. Guarded by
    ``tests/audit/test_live_audit_log_guard.py``.
    """
    mp = pytest.MonkeyPatch()
    _apply_hermetic_env(mp, tmp_path_factory.mktemp("session-hermetic"))
    try:
        yield
    finally:
        mp.undo()


@pytest.fixture(scope="session", autouse=True)
def _live_audit_log_guard() -> None:
    """Opening the live audit log raises inside the session (``tests/_live_audit_guard.py``).

    ``_live_audit_guard`` is imported at the top of this file, before any fixture
    changes the environment, so the paths it protects are the developer's own.
    """
    _live_audit_guard.install()


@pytest.fixture(autouse=True)
def _fail_on_live_audit_log_access(_live_audit_log_guard: None) -> Iterator[None]:
    """Fail the test that opened the live audit log, even if the code swallowed the error.

    Attempts made while module-scoped fixtures were set up for this test are reported
    here too, because they are recorded before this fixture's teardown runs.
    """
    yield
    violations = _live_audit_guard.take_violations()
    if violations:
        pytest.fail("; ".join(violations), pytrace=False)


@pytest.fixture(autouse=True)
def _docker_run_follows_a_faked_subprocess_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test that fakes ``subprocess.run`` also answers the Docker runner's ``docker run``.

    The runner starts that one client with ``Popen`` so it can cap the output. While
    ``subprocess.run`` is not faked, the real function is used.
    """
    from novafabric.runners import _docker

    real_run, real_bounded = subprocess.run, _docker._run_bounded

    def route(argv: list[str], *, timeout: float, env: dict[str, str]) -> Any:
        if subprocess.run is real_run:
            return real_bounded(argv, timeout=timeout, env=env)
        return subprocess.run(argv, capture_output=True, timeout=timeout, env=env), {}

    monkeypatch.setattr(_docker, "_run_bounded", route)


_EVIDENCE_TESTS = Path(__file__).parent / "evidence"


@pytest.fixture(autouse=True)
def _capsule_seals_verify(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Evidence tests treat both capsules of a measured pair as sealed and verifying.

    Sealing a fixture capsule is the same for every test that needs a pair, so it is
    stubbed here; a test about the seal opts out with ``@pytest.mark.real_seal`` and
    seals its capsules with ``_seal_capsule.seal_in_place``.

    Here, not in ``tests/evidence/conftest.py``: pytest binds a conftest's fixtures to
    the first node it builds for that directory. Naming a file of ``tests/`` between two
    evidence files builds a second node, whose tests would get none of them.
    The ``real_seal`` marker is registered there.
    """
    if not request.path.is_relative_to(_EVIDENCE_TESTS):
        return
    if request.node.get_closest_marker("real_seal"):
        return
    from novafabric.replay._capsule_seal import CapsuleSeal

    monkeypatch.setattr(
        "novafabric.evidence.measured_outcome.read_capsule_seal",
        lambda _capsule_dir: CapsuleSeal("verified"),
    )


@pytest.fixture(autouse=True)
def _hermetic_novafabric_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Hermetic ``NOVAFABRIC_*`` environment for every test (suite-health 2026-07-15).

    A developer shell that exports real data paths (e.g. ``NOVAFABRIC_HOME=~/novafabric-data/nova``,
    ``NOVAFABRIC_CAPSULE_DIR=…``) leaks the developer's live registry/capsule store into any test
    that resolves paths through ``novafabric._paths`` without overriding every var — tests then
    *read* real role assignments (test_serve_admin) and *write* capsules into the real store
    (tests/daemon). CI has none of these vars, so the breakage is dev-machine-only. Stripping the
    whole prefix makes every test see the same clean environment CI sees; tests that need a var
    set it afterwards via their own ``monkeypatch.setenv``, which always wins over this fixture.

    ``NOVAFABRIC_HOME`` is then *pointed at a per-test tmp dir* rather than merely deleted:
    with it unset, path resolution falls back to the real ``~/.novafabric`` (e.g. the topology
    store's ``dashboard.duckdb``), which both touches real user data and makes parallel xdist
    workers fight over one DuckDB file lock.
    """
    # The hash-chained audit log: every layer of its precedence
    # (novafabric.audit.resolve_audit_log_path) is pointed at this test's tmp dir —
    # the explicit override, NOVAFABRIC_HOME, and XDG_DATA_HOME below it — so no
    # test can append to the developer's real ~/.local/share/novafabric/audit.jsonl
    # (it held `test-user` entries from test runs before 2026-10-09) or slurp it into
    # a backup set (ADR-0216). Guarded by tests/audit/test_audit_log_path.py and
    # tests/audit/test_live_audit_log_guard.py.
    _apply_hermetic_env(monkeypatch, tmp_path)
    # The registry-schema DDL memo (init-once-per-db, B4) must not leak across
    # tests: a test that deletes/replaces a db file another test path shared
    # would otherwise skip re-initialisation.
    from novafabric.registry.store import reset_schema_memo

    reset_schema_memo()


@pytest.fixture(autouse=True)
def _default_serve_port_counts_as_free(monkeypatch: pytest.MonkeyPatch) -> None:
    """A developer's own ``nova serve`` on 4321 does not refuse the one a test runs.

    Tests that run the command replace the server, so nothing binds the port. The check
    itself is tested on ports a test takes (tests/cli/test_port_in_use_is_said_first.py),
    and every port but the default still goes through it.
    """
    from novafabric.cli import serve

    real = serve.address_in_use
    monkeypatch.setattr(
        serve, "address_in_use", lambda host, port: port != 4321 and real(host, port)
    )


@pytest.fixture(autouse=True)
def _service_data_dir_warns_afresh() -> Iterator[None]:
    """The once-per-process warning latch of the seal bundle store directory starts and ends
    every test unset, so test order (and the order xdist gives a worker) never hides or fakes
    the "logged once" result. ``novafabric.promote.service_data_dir._warned`` is module state.
    """
    from novafabric.promote import service_data_dir

    service_data_dir._warned = False
    yield
    service_data_dir._warned = False


_REAL_STATE_DIRS = real_state_dirs()
_REAL_STATE_BEFORE = state_files(_REAL_STATE_DIRS)


@pytest.fixture(scope="session", autouse=True)
def _real_state_gains_no_files() -> Iterator[None]:
    """The account's own NovaFabric directories gain or change no file during the session.

    This also covers a child process started without ``HOME``, which falls back to the
    account's home. A command whose default store is fixed at import cannot see the per-test environment;
    this names every file such a test leaves behind. Guarded by
    ``tests/test_data_roots_stay_under_tmp.py``.
    """
    yield
    changed = changed_state_files(_REAL_STATE_BEFORE, state_files(_REAL_STATE_DIRS))
    if changed:
        pytest.fail(
            f"the session added or changed {len(changed)} file(s) under the real NovaFabric "
            f"state directory (a process outside the suite can cause this too): "
            + ", ".join(changed[:5]),
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _data_roots_stay_under_tmp(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[None]:
    """No test ends with a data root outside the test tmp area.

    The root, the capsule store and ``NOVA_DATA_DIR`` are checked as the test leaves them,
    so a test that points one at a developer's live store, or removes the override and
    falls back to ``~/.novafabric``, fails by name. ``monkeypatch`` is requested so this
    teardown runs before the test's own environment changes are undone. Guarded by
    ``tests/test_data_roots_stay_under_tmp.py``.
    """
    yield
    stray = stray_data_roots(
        [tmp_path_factory.getbasetemp().resolve(), Path(tempfile.gettempdir()).resolve()]
    )
    if stray:
        pytest.fail("a data root is outside the test tmp area: " + "; ".join(stray), pytrace=False)


@pytest.fixture(autouse=True)
def _no_alert_delivery_outlives_its_test(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A background alert delivery (ADR-0192) ends before its test is torn down.

    Left running, it reads the environment and imports modules while later tests change
    both. ``monkeypatch`` is requested so that it is undone only after the join.
    """
    yield
    for thread in threading.enumerate():
        if thread.name == "nova-alert-delivery":
            thread.join(timeout=30)
            if thread.is_alive():
                pytest.fail("an alert delivery thread was still running 30 s after the test")


@pytest.fixture(autouse=True)
def _isolated_capture_recorder() -> Iterator[None]:
    """No test inherits, or bequeaths, a capture recorder (ADR-0254 Stage 0).

    ``capture.event_recorder`` keeps a **module-level** ``_current_recorder`` plus a
    ``ContextVar``. Neither was reset between tests, so a test that set a recorder and did
    not clear it left it visible to every later test in the same process. Measured
    2026-08-28 across ``tests/capture``, ``tests/test_capture_hooks.py`` and
    ``tests/adapters``: **113 tests finished with recorder state still set.**

    That is what made the suite un-subsettable. Under ``pytest-xdist`` the *selection*
    decides which tests share a worker, so changing the selection changes who inherits
    whose leftover recorder — which is why a reduced pre-merge selection failed three
    ``EventRecorder`` tests on one run and passed the identical command on the next.
    Speed work (test impact analysis, a smaller pre-merge tier, re-sharding) all works by
    changing the selection, so all of it depends on this fixture existing.

    Resetting **before** each test is the half that protects; resetting after keeps the
    report honest for anything that inspects state at session end.

    This is test hygiene, not a substitute for ADR-0224 phase 2 — production code still
    has a process-global recorder, and concurrent in-process captures still need the
    task-scoped fix.

    ``capture.hooks`` is reset for the same reason and was missed the first time: it is a
    *sibling* module with the identical process-global pattern, and resetting only
    ``event_recorder`` verified one instance of the pattern rather than the pattern. A
    leak detector run over the whole ``test-fast`` selection (12,010 tests, 2026-08-28)
    found exactly one surviving global — ``_recorder_set_by_install``, left set by a test
    that calls ``install_all_deferred`` and never ``uninstall_all``. Its blast radius is
    contained by the identity guard in ``clear_current_recorder`` (a stale handle can no
    longer blank a recorder it does not own), so this closes a real leak rather than a
    live failure.
    """
    from novafabric.capture import event_recorder as _er
    from novafabric.capture import hooks as _hooks

    def _reset() -> None:
        _er._current_recorder = None
        # Revokes every capture scope in every context, then empties this one.
        _er.unbind_all_captures()
        _hooks._scope_bindings.clear()
        _hooks._truncated_participants.clear()
        # Only these two. ``_installed`` is deliberately NOT cleared: it holds live
        # hook objects whose ``uninstall()`` is the only way to undo them, so emptying
        # the list would strand installed hooks — a worse failure than the leak. The
        # detector found no evidence it leaks, so it is left alone.
        _hooks._recorder_set_by_install = None
        _hooks._hook_owner = None
        _hooks._lifecycle.reset()
        _hooks._deferred_layer = False
        # A test that installs the import-deferred layer has replaced two functions of
        # importlib; the next test must not import through them.
        import_watch = sys.modules.get("novafabric.capture.hooks._import_watch")
        if import_watch is not None:
            import_watch._reset_for_testing()

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _default_noop_policy_engine(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[None]:
    """Default the policy engine to NoopEngine (allow-all) — CI parity (TEST-OPA-1).

    ``get_policy_engine()`` returns a real ``OpaEngine`` iff the ``opa`` binary is on
    PATH. CI never installs opa, so gated operations run under ``NoopEngine``; but a
    dev machine *with* opa installed flips every un-seeded gated test to a policy
    DENY. We hide ``opa`` from ``shutil.which`` by default so the suite passes
    regardless of whether opa is installed locally.

    Unaffected (intentionally): tests that inject their own engine via
    ``patch("…service.get_policy_engine", …)`` and tests that construct
    ``OpaEngine()`` directly (which resolves ``opa`` through the OS, not
    ``shutil.which``). Opt out with ``@pytest.mark.real_opa``.
    """
    if request.node.get_closest_marker("real_opa"):
        yield
        return

    def _which(
        cmd: str, mode: int = os.F_OK | os.X_OK, path: str | None = None
    ) -> str | None:
        if cmd == "opa":
            return None
        return _REAL_WHICH(cmd, mode, path)

    monkeypatch.setattr(shutil, "which", _which)
    yield


@pytest.fixture
def opa_sandbox_stub(monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """Stand in for ``_opa_sandbox.prepare()`` in tests that mock ``subprocess.run``.

    Every ``opa`` NovaFabric starts is resolved and restricted first (serve-01),
    which itself runs ``opa capabilities``. A test that mocks ``subprocess.run``
    to play ``opa eval`` uses this so its mock sees only the evaluation call.
    The stub executable is the bare name ``opa``, so a mocked
    ``FileNotFoundError`` still maps to ``OpaNotFoundError``.
    """
    from novafabric.policy import _opa_sandbox

    stub = _opa_sandbox.OpaSandbox(
        executable="opa", capabilities=Path("/nonexistent/opa-capabilities.json")
    )
    monkeypatch.setattr(_opa_sandbox, "prepare", lambda: stub)
    yield stub


@pytest.fixture
def tmp_db(tmp_path: Path) -> Path:
    return tmp_path / "test_registry.db"


@pytest.fixture
def fixtures_dir() -> Path:
    return Path(__file__).parent / "fixtures"


@pytest.fixture
def valid_model_yaml(fixtures_dir: Path) -> Path:
    return fixtures_dir / "valid_model.yaml"


@pytest.fixture
def valid_agent_yaml(fixtures_dir: Path) -> Path:
    return fixtures_dir / "valid_agent.yaml"


@pytest.fixture(scope="session", autouse=True)
def _materialise_promote_keys() -> None:
    """Mint the promote/seal fixture keys when they are absent.

    `.gitignore` carries a blanket `*.pem` — the right default, since it is what
    stops a real key being committed by accident. It also drops the six fixture
    keys under `tests/fixtures/promote/keys/`, so every `tests/promote` test
    failed on a clone of the public repository while passing for anyone with the
    untracked files already on disk (issue #24).

    `tests/fixtures/promote/generate_keys.py` has always been able to produce
    them; its docstring says "Run once". Nothing ever ran it, so a public clone
    got no keys and a confusing `EnvelopeError` instead. This runs it on demand.

    Allow-listing the six paths was the alternative, and it trades the default
    away: for a project whose premise is verifiable provenance, committing
    private-key material — even throwaway material — costs more to explain than
    it is worth. Files already present are left untouched, so a maintainer's
    working tree does not churn.

    **Exactly one process may generate.** ``scope="session"`` is per *worker*
    under pytest-xdist, so every worker runs this, and on CI the keys are always
    absent (they are untracked) — so every CI run raced. Two workers each saw
    "not all present" and both generated; the second overwrote the first's
    ``admin.pem`` between another test signing with the old key and verifying
    against the new one. The symptom was ``DSSE signature verification failed:
    signature mismatch`` in ``tests/promote``, hitting a *different* set of tests
    on each run — which is what a race looks like from the outside, and why it
    survived two green runs before showing up.

    So one worker wins an ``O_CREAT | O_EXCL`` lock and generates while the rest
    wait for the files instead of writing their own. No new dependency: an
    exclusive create is atomic on every filesystem this suite runs on.
    """
    keys = Path(__file__).parent / "fixtures" / "promote" / "keys"
    expected = [
        f"{role}{suffix}"
        for role in ("admin", "approver", "proposer")
        for suffix in (".pem", "_cert.pem")
    ]

    def _complete() -> bool:
        return all((keys / name).exists() for name in expected)

    if _complete():
        return

    keys.mkdir(parents=True, exist_ok=True)
    lock = keys / ".generating.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        # Another worker holds it. Wait for the keys rather than racing to write
        # them. Bounded, so a stale lock from a killed run reports itself instead
        # of hanging the suite until the 300 s pytest-timeout fires.
        deadline = time.monotonic() + 60.0
        while time.monotonic() < deadline:
            if _complete():
                return
            time.sleep(0.05)
        raise RuntimeError(
            f"timed out waiting for another worker to mint the promote keys in "
            f"{keys}; if a previous run was killed mid-generation, delete {lock}"
        )

    try:
        # Loaded by path rather than imported as `fixtures.promote.generate_keys`:
        # `pythonpath=tests` lets an `__init__.py` under tests/ shadow an installed
        # distribution of the same name, and `fixtures` is exactly that kind of name.
        import importlib.util  # noqa: PLC0415

        script = Path(__file__).parent / "fixtures" / "promote" / "generate_keys.py"
        spec = importlib.util.spec_from_file_location("_promote_generate_keys", script)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for role in module.NAMES:
            module.generate_key_and_cert(role)
    finally:
        os.close(fd)
        # Released only once the keys are on disk, so a waiter that sees the lock
        # disappear also sees a complete, self-consistent set.
        with contextlib.suppress(OSError):
            lock.unlink()
