from __future__ import annotations

import json
import os
import sqlite3
import sys
import warnings
from importlib.metadata import PackageNotFoundError, version
from typing import Annotated, Any

import typer
from typer.core import TyperGroup

from novafabric._bounded_yaml import YamlLimitError
from novafabric._capsule_fs import CapsuleEntryError
from novafabric._capsule_manifest import CapsuleManifestError
from novafabric._export_refusal import CapsuleSealInvalidError, collect_export_notes
from novafabric._paths import looks_like_url, nova_home, unwritable_home_hint
from novafabric._sqlite_util import (
    DatabaseUnusableError,
    is_damaged_database,
    is_mismatched_database,
    is_unusable_database,
)
from novafabric._stored_record import StoredRecordError, named_record, undecodable_column
from novafabric._token_env import UnusableTokenError
from novafabric.buildinfo import detect_build
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli._community import VERSION_INVITE, hint_enabled
from novafabric.cli._finite import guard_decimal_options
from novafabric.cli._lazy import LazyTyper, lazy
from novafabric.cli._missing_extra import missing_extra_message
from novafabric.cli._sealed_output import guard_output_options
from novafabric.cli.help_panels import apply_help_panels, order_by_panel
from novafabric.policy import PolicyEngineWarning

# Each is imported when its command runs, or when the whole table is shown
# (cli/_lazy.py). A plain import here is paid at every start of `nova`.
capsule_phase3_app = lazy("novafabric.capsule.cli:capsule_phase3_app")
a2a_card_app = lazy("novafabric.cli.a2a_card:app")
a2a_objects_app = lazy("novafabric.cli.a2a_objects:app")
aibom_app = lazy("novafabric.cli.aibom:aibom_app")
annotate_app = lazy("novafabric.cli.annotate:annotate_app")
api_proxy_cmd = lazy("novafabric.cli.api_proxy:api_proxy_cmd")
approve_cmd = lazy("novafabric.cli.approve:approve_cmd")
asset_app = lazy("novafabric.cli.asset:asset_app")
assure_cmd = lazy("novafabric.cli.assure:assure_cmd")
assure_alarm_app = lazy("novafabric.cli.assure_alarm:app")
assure_baseline_app = lazy("novafabric.cli.assure_baseline:app")
assure_canary_app = lazy("novafabric.cli.assure_canary:app")
assure_case_cmd = lazy("novafabric.cli.assure_case:assure_case_cmd")
assure_coverage_cmd = lazy("novafabric.cli.assure_coverage:assure_coverage_cmd")
assure_impact_app = lazy("novafabric.cli.assure_impact:app")
assure_run_app = lazy("novafabric.cli.assure_run:app")
audit_app = lazy("novafabric.cli.audit:app")
audit_log_app = lazy("novafabric.cli.audit_log:app")
jobs_app = lazy("novafabric.cli.background_jobs:app")
backup_app = lazy("novafabric.cli.backup:app")
restore_cmd = lazy("novafabric.cli.backup:restore_cmd")
capsule_app = lazy("novafabric.cli.capsule:app")
capture_cmd = lazy("novafabric.cli.capture:capture_cmd")
capture_level_app = lazy("novafabric.cli.capture_level:app")
capture_ui_app = lazy("novafabric.cli.capture_ui:app")
classify_app = lazy("novafabric.cli.classify:app")
collector_app = lazy("novafabric.cli.collector:collector_app")
comment_app = lazy("novafabric.cli.comment:app")
consent_app = lazy("novafabric.cli.consent:app")
cost_app = lazy("novafabric.cli.cost:app")
cost_attribute_cmd = lazy("novafabric.cli.cost_attribute:cost_attribute_cmd")
cost_fairness_cmd = lazy("novafabric.cli.cost_fairness:cost_fairness_cmd")
cost_rollup_cmd = lazy("novafabric.cli.cost_rollup:cost_rollup_cmd")
cost_usage_breakdown_cmd = lazy("novafabric.cli.cost_usage_breakdown:cost_usage_breakdown_cmd")
daemon_app = lazy("novafabric.cli.daemon:app")
dashboard_app = lazy("novafabric.cli.dashboard:dashboard_app")
dataset_app = lazy("novafabric.cli.dataset:dataset_app")
diagnose_cmd = lazy("novafabric.cli.diagnose:diagnose_cmd")
diff_cmd = lazy("novafabric.cli.diff:diff_cmd")
doctor_cmd = lazy("novafabric.cli.doctor:doctor_cmd")
drift_app = lazy("novafabric.cli.drift:app")
dsar_app = lazy("novafabric.cli.dsar:dsar_app")
embodied_app = lazy("novafabric.cli.embodied:embodied_app")
energy_app = lazy("novafabric.cli.energy:app")
erasure_app = lazy("novafabric.cli.erasure:app")
euaiact_app = lazy("novafabric.cli.euaiact:euaiact_app")
eval_app = lazy("novafabric.cli.eval_run:eval_app")
suite_chain_app = lazy("novafabric.cli.eval_suite_chain:suite_chain_app")
events_app = lazy("novafabric.cli.events:events_app")
evidence_app = lazy("novafabric.cli.evidence:evidence_app")
experiment_app = lazy("novafabric.cli.experiment:experiment_app")
export_accessibility_claim_cmd = lazy(
    "novafabric.cli.export_accessibility:export_accessibility_claim_cmd"
)
export_adverse_action_cmd = lazy("novafabric.cli.export_adverse_action:export_adverse_action_cmd")
export_blob_cmd = lazy("novafabric.cli.export_blob:export_blob_cmd")
export_c2pa_cmd = lazy("novafabric.cli.export_c2pa:export_c2pa_cmd")
export_cat_cmd = lazy("novafabric.cli.export_cat:export_cat_cmd")
export_citizen_explanation_cmd = lazy(
    "novafabric.cli.export_citizen:export_citizen_explanation_cmd"
)
export_compliance_app = lazy("novafabric.cli.export_compliance:export_compliance_app")
export_control_attestation_cmd = lazy(
    "novafabric.cli.export_control_attestation:export_control_attestation_cmd"
)
export_election_disclosure_cmd = lazy(
    "novafabric.cli.export_election:export_election_disclosure_cmd"
)
export_aibom_cmd = lazy("novafabric.cli.export_evidence:export_aibom_cmd")
export_annex_iv_cmd = lazy("novafabric.cli.export_evidence:export_annex_iv_cmd")
export_evidence_cmd = lazy("novafabric.cli.export_evidence:export_evidence_cmd")
export_hipaa_proof_cmd = lazy("novafabric.cli.export_evidence:export_hipaa_proof_cmd")
export_nis2_cmd = lazy("novafabric.cli.export_evidence:export_nis2_cmd")
export_nist_rmf_cmd = lazy("novafabric.cli.export_evidence:export_nist_rmf_cmd")
export_ropa_cmd = lazy("novafabric.cli.export_evidence:export_ropa_cmd")
export_examiner_app = lazy("novafabric.cli.export_examiner:app")
export_model_risk_cmd = lazy("novafabric.cli.export_finance:export_model_risk_cmd")
export_foia_cmd = lazy("novafabric.cli.export_foia:export_foia_cmd")
export_cmd = lazy("novafabric.cli.export_html:export_cmd")
export_model_independence_cmd = lazy(
    "novafabric.cli.export_model_independence:export_model_independence_cmd"
)
export_part11_cmd = lazy("novafabric.cli.export_part11:export_part11_cmd")
export_public_annex_viii_cmd = lazy("novafabric.cli.export_public:export_public_annex_viii_cmd")
export_public_disclosure_cmd = lazy(
    "novafabric.cli.export_public_disclosure:export_public_disclosure_cmd"
)
export_public_incident_cmd = lazy(
    "novafabric.cli.export_public_incident:export_public_incident_cmd"
)
export_rai_scorecard_cmd = lazy("novafabric.cli.export_rai:export_rai_scorecard_cmd")
export_retention_cmd = lazy("novafabric.cli.export_retention:export_retention_cmd")
export_rocrate_cmd = lazy("novafabric.cli.export_rocrate:export_rocrate_cmd")
export_rocrate_science_cmd = lazy(
    "novafabric.cli.export_rocrate_science:export_rocrate_science_cmd"
)
export_system_card_cmd = lazy("novafabric.cli.export_system_card:export_system_card_cmd")
export_transparency_register_cmd = lazy(
    "novafabric.cli.export_transparency_register:export_transparency_register_cmd"
)
export_whistleblower_cmd = lazy("novafabric.cli.export_whistleblower:export_whistleblower_cmd")
forensics_app = lazy("novafabric.cli.forensics:forensics_app")
frontier_safety_app = lazy("novafabric.cli.frontier_safety:safety_app")
graph_app = lazy("novafabric.cli.graph:graph_app")
hitl_app = lazy("novafabric.cli.hitl:app")
hold_app = lazy("novafabric.cli.hold:app")
import_cmd = lazy("novafabric.cli.import_blob:import_cmd")
incident_app = lazy("novafabric.cli.incident:incident_app")
ingest_capsule_cmd = lazy("novafabric.cli.ingest_capsule:ingest_capsule_cmd")
init_cmd = lazy("novafabric.cli.init_:init_cmd")
insights_cmd = lazy("novafabric.cli.insights:insights_cmd")
inspect_cmd = lazy("novafabric.cli.inspect_:inspect_cmd")
insurance_app = lazy("novafabric.cli.insurance:app")
insurability_cmd = lazy("novafabric.cli.insurance_insurability:insurability_cmd")
kg_app = lazy("novafabric.cli.kg:kg_app")
label_app = lazy("novafabric.cli.label:label_app")
ledger_app = lazy("novafabric.cli.ledger:ledger_app")
lineage_app = lazy("novafabric.cli.lineage:lineage_app")
lineage_store_app = lazy("novafabric.cli.lineage_migrate:lineage_store_app")
list_cmd = lazy("novafabric.cli.list_:list_cmd")
login_cmd = lazy("novafabric.cli.login:login_cmd")
logout_cmd = lazy("novafabric.cli.login:logout_cmd")
mcp_app = lazy("novafabric.cli.mcp_:app")
mcp_proxy_cmd = lazy("novafabric.cli.mcp_proxy:mcp_proxy_cmd")
media_app = lazy("novafabric.cli.media:media_app")
memory_app = lazy("novafabric.cli.memory:memory_app")
memstore_app = lazy("novafabric.cli.memstore:memstore_app")
merkle_tree_cmd = lazy("novafabric.cli.merkle_tree:merkle_tree_cmd")
migrate_to_postgres_cmd = lazy("novafabric.cli.migrate:migrate_to_postgres_cmd")
migrate_capsule_cmd = lazy("novafabric.cli.migrate_capsule:migrate_capsule_cmd")
migrate_format_cmd = lazy("novafabric.cli.migrate_format:migrate_format_cmd")
migrate_schema_cmd = lazy("novafabric.cli.migrate_schema:migrate_schema_cmd")
model_app = lazy("novafabric.cli.model:model_app")
passport_app = lazy("novafabric.cli.passport:passport_app")
pii_app = lazy("novafabric.cli.pii_erase:app")
policy_app = lazy("novafabric.cli.policy:app")
preservation_app = lazy("novafabric.cli.preservation:preservation_app")
pricing_app = lazy("novafabric.cli.pricing:app")
promote_app = lazy("novafabric.cli.promote:promote_app")
prompt_app = lazy("novafabric.cli.prompt:prompt_app")
provenance_app = lazy("novafabric.cli.provenance:app")
query_cmd = lazy("novafabric.cli.query:query_cmd")
rebuild_app = lazy("novafabric.cli.rebuild:app")
redact_cmd = lazy("novafabric.cli.redact:redact_cmd")
subject_proof_cmd = lazy("novafabric.cli.redact:subject_proof_cmd")
redaction_xray_cmd = lazy("novafabric.cli.redaction_xray:redaction_xray_cmd")
register_cmd = lazy("novafabric.cli.register:register_cmd")
replay_cmd = lazy("novafabric.cli.replay:replay_cmd")
replay_equivalence_app = lazy("novafabric.cli.replay_equivalence:app")
report_cmd = lazy("novafabric.cli.report:report_cmd")
retention_app = lazy("novafabric.cli.retention:app")
rollback_cmd = lazy("novafabric.cli.rollback:rollback_cmd")
safety_case_app = lazy("novafabric.cli.safety_case:safety_case_app")
scan_secrets_cmd = lazy("novafabric.cli.scan_secrets:scan_secrets_cmd")
schema_app = lazy("novafabric.cli.schema:app")
science_app = lazy("novafabric.cli.science:app")
score_app = lazy("novafabric.cli.score:score_app")
seal_init_cmd = lazy("novafabric.cli.seal_init:seal_init_cmd")
seal_app = lazy("novafabric.cli.seal_propose:seal_app")
search_cmd = lazy("novafabric.cli.search:search_cmd")
serve_cmd = lazy("novafabric.cli.serve:serve_cmd")
server_app = lazy("novafabric.cli.server:server_app")
session_app = lazy("novafabric.cli.session:session_app")
settlement_app = lazy("novafabric.cli.settlement:settlement_app")
storage_scale_app = lazy("novafabric.cli.storage_scale:app")
suggest_register_cmd = lazy("novafabric.cli.suggest_register:suggest_register_cmd")
support_bundle_cmd = lazy("novafabric.cli.support_bundle:support_bundle_cmd")
toolschema_app = lazy("novafabric.cli.toolschema:app")
trend_cmd = lazy("novafabric.cli.trend:trend_cmd")
trust_path_app = lazy("novafabric.cli.trust_path:trust_path_app")
trust_radar_cmd = lazy("novafabric.cli.trust_radar:trust_radar_cmd")
unregister_cmd = lazy("novafabric.cli.unregister:unregister_cmd")
validate_cmd = lazy("novafabric.cli.validate:validate_cmd")
verify_cmd = lazy("novafabric.cli.verify:verify_cmd")
verify_envelope_cmd = lazy("novafabric.cli.verify_envelope:verify_envelope_cmd")
view_app = lazy("novafabric.cli.view:view_app")
metadata_db_app = lazy("novafabric.metadata_store.cli:metadata_db_app")


def _get_version() -> str:
    try:
        return version("novafabric")
    except PackageNotFoundError:
        return "unknown"


def _version_callback(value: bool) -> None:
    if value:
        # "build <sha>" only for a stamped release build; a source checkout's git commit is
        # labelled as not a release build; otherwise "build unknown". One line, so
        # `awk '{print $2}'` still reads the version.
        typer.echo(f"novafabric {_get_version()} ({detect_build().describe()})")
        # stdout stays one line for scripts; the invitation is stderr, terminal only.
        if sys.stderr.isatty() and hint_enabled():
            typer.echo(VERSION_INVITE, err=True)
        raise typer.Exit()


#: Exit code of any command stopped by a capsule file that is present but unusable,
#: or by a capsule that holds a link (never followed).
EXIT_CAPSULE_FILE_UNUSABLE = 2


def _input_error(exc: Exception) -> str:
    """One line for an input that is missing, the wrong kind of file or not readable."""
    if isinstance(exc, UnicodeDecodeError):
        return f"an input file is not UTF-8 text ({exc.reason} at byte {exc.start})"
    if isinstance(exc, OSError):
        # A read through a file descriptor names the number, not the path.
        named = f": {exc.filename}" if isinstance(exc.filename, (str, os.PathLike)) else ""
        if named and looks_like_url(exc.filename):
            named = ": a URL was given as a path (not shown: it may hold a password)"
        return f"{exc.strerror or exc}{named}"
    return str(exc)


def _json_input_error(exc: BaseException) -> str | None:
    """One line when *exc* is the JSON decoder refusing an input, else ``None``.

    Two of its limits are not a ``JSONDecodeError``: too deep a nesting is a
    ``RecursionError`` and a number of more than 4,300 digits a plain ``ValueError``.
    Only an error raised in the decoder itself counts, so a defect of ours that raises
    the same types is not reported as bad input.
    """
    trace = exc.__traceback__
    if trace is None:
        return None
    while trace.tb_next is not None:
        trace = trace.tb_next
    if trace.tb_frame.f_globals.get("__name__") != "json.decoder":
        return None
    if isinstance(exc, RecursionError):
        return "an input is not usable JSON: it is nested too deeply"
    if isinstance(exc, json.JSONDecodeError):
        return f"an input is not valid JSON: {exc}"
    return "an input is not usable JSON: it holds a number with too many digits"


def _is_undecodable_text(exc: ValueError) -> bool:
    """Whether *exc* is text with a lone surrogate that could not be written as UTF-8.

    Python puts an argument byte that is not UTF-8 into the text as one (``\\udcff``), and
    a JSON file can hold one as an escape. Pydantic reports it in a type of its own.
    """
    from pydantic_core import PydanticSerializationError  # noqa: PLC0415

    if isinstance(exc, UnicodeEncodeError):
        # Rich adds advice about the terminal's encoding to the reason.
        return exc.reason.startswith("surrogates not allowed")
    return isinstance(exc, PydanticSerializationError) and "surrogates not allowed" in str(exc)


def _is_path_error(exc: OSError | RuntimeError) -> bool:
    """Whether *exc* says that a named path cannot be used.

    No permission, a link loop, a name that is too long, a file where a directory
    is needed. An ``OSError`` that names no file (a socket, a full disk under an
    open file) is not one: its text alone would not say what to change.
    """
    if isinstance(exc, OSError):
        named = isinstance(exc.filename, (str, os.PathLike))
        return named and not isinstance(exc, ConnectionError)
    # Path.resolve() before Python 3.13 reports a link loop this way.
    return str(exc).startswith("Symlink loop from ")


class _NovaGroup(TyperGroup):
    """The root ``nova`` group: one fail-closed rule for every sub-command.

    A required capsule file (``capsule.yaml``, ``capsule.json``, a primary
    stream) that is present but unusable raises
    :class:`~novafabric._capsule_fs.CapsuleRequiredFileError`; a capsule whose
    Merkle root, subjects or copy would have to follow a symbolic link raises
    :class:`~novafabric._capsule_fs.CapsuleLinkError`; a capsule file swapped
    for a FIFO or device raises
    :class:`~novafabric._capsule_fs.CapsuleSpecialFileError`. All three are a
    :class:`~novafabric._capsule_fs.CapsuleEntryError`. A command that does not
    catch one ends here: one ``error:`` line on stderr and exit code
    :data:`EXIT_CAPSULE_FILE_UNUSABLE`, never a traceback and never exit 0.
    A YAML file over the loader's limits
    (:class:`~novafabric._bounded_yaml.YamlLimitError`) ends the same way, and so does a
    stored record that cannot be read (:class:`~novafabric._stored_record.StoredRecordError`).

    Every output option of every sub-command also refuses a file a capsule's seal
    covers (:mod:`novafabric.cli._sealed_output`), and every decimal option refuses
    ``nan`` and an infinity (:mod:`novafabric.cli._finite`).
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # The sub-commands are built before this group, so this reaches all of them.
        guard_output_options(self)
        guard_decimal_options(self)

    def invoke(self, ctx: Any) -> Any:  # typer's vendored click Context
        import yaml  # noqa: PLC0415

        # Read now: dispatch clears these before the sub-command runs.
        command = next(iter([*ctx._protected_args, *ctx.args]), None)
        with collect_export_notes() as notes:
            try:
                return super().invoke(ctx)
            except (CapsuleEntryError, YamlLimitError) as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from exc
            except (
                CapsuleManifestError,
                UnicodeDecodeError,
                FileNotFoundError,
                IsADirectoryError,
                NotADirectoryError,
                yaml.YAMLError,
            ) as exc:
                # An input file that no command-specific check caught.
                typer.echo(f"error: {_input_error(exc)}", err=True)
                raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from exc
            except SealedCapsuleError as exc:
                # A writer refused a directory or file inside a sealed capsule.
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(code=2) from exc
            except CapsuleSealInvalidError as exc:
                # An export that carries files or signs refuses a broken seal.
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(code=2) from exc
            except StoredRecordError as exc:
                typer.echo(f"error: {named_record(exc)}", err=True)
                raise typer.Exit(code=1) from None
            except ValueError as exc:
                if (reason := _json_input_error(exc)) is not None:
                    typer.echo(f"error: {reason}", err=True)
                    raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from None
                if _is_undecodable_text(exc):
                    typer.echo(
                        "error: an argument or an input holds text that is not UTF-8", err=True
                    )
                    raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from None
                # A refused Merkle log location or token variable: the message
                # leaves out the secret, which a traceback would show. Or a damaged key.
                from novafabric.trust.keyring import KeyUnusableError  # noqa: PLC0415
                from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
                    MerkleLocationError,
                )

                if not isinstance(
                    exc, (KeyUnusableError, MerkleLocationError, UnusableTokenError)
                ):
                    raise
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(code=2) from exc
            except ImportError as exc:
                # A command that needs an extra this install does not have.
                message = missing_extra_message(exc, command)
                if message is None:
                    raise
                typer.echo(message, err=True)
                raise typer.Exit(code=1) from exc
            except sqlite3.OperationalError as exc:
                if (column := undecodable_column(exc)) is not None:
                    # A list or another read that does not know the record.
                    typer.echo(
                        f"error: a stored record cannot be read (its {column} is not UTF-8 text)",
                        err=True,
                    )
                    raise typer.Exit(code=1) from None
                if is_mismatched_database(exc):
                    typer.echo(
                        f"error: cannot use a database: {exc}. It does not have the tables "
                        "this command expects: it is another application's file, from "
                        "another release, or damaged. Check the databases in "
                        f"NOVAFABRIC_HOME ({nova_home()}) and any database path you set.",
                        err=True,
                    )
                    raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from exc
                # A store under a home (or at a path) this user may not write to.
                if not is_unusable_database(exc):
                    raise
                text = str(exc)
                if not isinstance(exc, DatabaseUnusableError):
                    # Raised past the open, where SQLite no longer names the file.
                    text = (
                        f"cannot use a database: {exc}. Check that you may write to "
                        f"NOVAFABRIC_HOME ({nova_home()}) and to any database path you set."
                    )
                typer.echo(f"error: {text}", err=True)
                raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from exc
            except sqlite3.DatabaseError as exc:
                # The file is there and readable, but its content is not a database.
                if not is_damaged_database(exc):
                    raise
                typer.echo(
                    f"error: cannot use a database: {exc}. It is damaged, or another kind "
                    f"of file. Check the databases in NOVAFABRIC_HOME ({nova_home()}) and "
                    "any database path you set.",
                    err=True,
                )
                raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from exc
            except (OSError, RuntimeError) as exc:
                if (reason := _json_input_error(exc)) is not None:
                    typer.echo(f"error: {reason}", err=True)
                    raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from None
                from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
                    MerkleLogUnreachableError,
                )

                if isinstance(exc, MerkleLogUnreachableError):
                    typer.echo(f"error: {exc}", err=True)
                    raise typer.Exit(code=2) from exc
                if not _is_path_error(exc):
                    raise
                hint = unwritable_home_hint(exc) if isinstance(exc, OSError) else ""
                typer.echo(f"error: {_input_error(exc)}{hint and f'. {hint}'}", err=True)
                raise typer.Exit(code=EXIT_CAPSULE_FILE_UNUSABLE) from exc
            finally:
                # stderr: stdout may carry the exported document.
                for note in notes:
                    typer.echo(f"note: {note}", err=True)

    def list_commands(self, ctx: Any) -> list[str]:
        """Top-level commands in help-panel order (``cli/help_panels.py``)."""
        return order_by_panel(super().list_commands(ctx))


_python_format_warning = warnings.formatwarning


def _format_warning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    line: str | None = None,
) -> str:
    """A missing ``opa`` is one plain line; every other warning keeps Python's format."""
    if issubclass(category, PolicyEngineWarning):
        return f"warning: {message}\n"
    return _python_format_warning(message, category, filename, lineno, line)


app = LazyTyper(
    name="novafabric",
    help="Capture, replay, audit, and govern AI agent runs.",
    no_args_is_help=True,
    cls=_NovaGroup,
    epilog=(
        "A command whose output depends on a capsule file (capsule.yaml, a call "
        "stream) that is present but unusable (a link, FIFO or directory), or on "
        "a capsule that holds a link, prints one 'error:' line, writes nothing "
        "and exits 2."
    ),
)


@app.callback()
def _root(
    version: Annotated[
        bool,
        typer.Option(
            "--version", "-V",
            help="Show NovaFabric version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Capture, replay, audit, and govern AI agent runs."""
    # Here, not at import: only a command line owns the process's warning output.
    warnings.formatwarning = _format_warning

app.command("init")(init_cmd)
app.command(
    "capture",
    context_settings={"allow_extra_args": True, "allow_interspersed_args": False},
)(capture_cmd)
app.command("register")(register_cmd)
app.command("suggest-register")(suggest_register_cmd)
app.command("list")(list_cmd)
app.command("inspect")(inspect_cmd)
app.command("ingest-capsule")(ingest_capsule_cmd)
app.command("import")(import_cmd)
app.command(
    "mcp-proxy",
    context_settings={"allow_extra_args": True, "allow_interspersed_args": False},
)(mcp_proxy_cmd)
app.add_typer(
    mcp_app,
    name="mcp",
    help="Scan MCP servers for supply-chain risks; serve local capsule evidence over MCP.",
)
app.command("api-proxy")(api_proxy_cmd)
app.command("verify-envelope")(verify_envelope_cmd)
app.command("merkle-tree")(merkle_tree_cmd)
app.add_typer(
    dashboard_app,
    name="dashboard",
    help="Manage dashboards and widgets as portable JSON files (experimental, ADR-0235).",
)
app.add_typer(
    forensics_app,
    name="forensics",
    help="Read-only incident forensics over sealed evidence (experimental, ADR-0155).",
)
app.add_typer(
    dsar_app,
    name="dsar",
    help="Read-only subject-rights (DSAR) assembly over sealed evidence (experimental, ADR-0161).",
)
app.add_typer(
    drift_app,
    name="drift",
    help="Offline drift detection over sealed capsule windows (experimental, ADR-0147).",
)
app.add_typer(
    assure_baseline_app,
    name="assure-baseline",
    help="Pin and re-verify golden baselines for drift detection (experimental, ADR-0147).",
)
app.add_typer(
    a2a_card_app,
    name="a2a-card",
    help="Portable A2A Agent Card evidence (experimental, ADR-0149 NF-171).",
)
app.add_typer(
    a2a_objects_app,
    name="a2a-objects",
    help="A2A Task/Message/Artifact object mapping (experimental, ADR-0149 NF-172).",
)
app.add_typer(
    assure_run_app,
    name="assure-run",
    help="Record and check continuous-assurance runs (experimental, ADR-0147 NF-159).",
)
app.add_typer(
    replay_equivalence_app,
    name="replay-equivalence",
    help="Behavioral-equivalence verdict over two trajectories (experimental, ADR-0144).",
)
app.add_typer(
    assure_impact_app,
    name="assure-impact",
    help="Model-update impact report over C3 verdicts (experimental, ADR-0147 NF-154).",
)
app.add_typer(
    assure_alarm_app,
    name="assure-alarm",
    help="Standing production regression alarm (experimental, ADR-0147 NF-156).",
)
app.add_typer(
    assure_canary_app,
    name="assure-canary",
    help="Record a canary replay of a pinned baseline (experimental, ADR-0147 NF-153).",
)
app.add_typer(
    capture_ui_app,
    name="capture-ui",
    help=(
        "Computer-use evidence: GUI actions and observations "
        "(experimental, ADR-0148 D3)."
    ),
)
app.add_typer(
    provenance_app,
    name="provenance",
    help=(
        "Per-artifact content provenance: bind C2PA manifests to captured media "
        "hashes (experimental, ADR-0148 D1)."
    ),
)
app.add_typer(
    toolschema_app,
    name="toolschema",
    help="Tool-schema replay-impact analysis over historical payloads (experimental, ADR-0148).",
)
app.add_typer(
    daemon_app,
    name="daemon",
    help="Control the warm capture daemon (resident emitter).",
)
app.add_typer(
    promote_app,
    name="promote",
    help="Promote an asset through the lifecycle (direct or maker-checker).",
)
app.add_typer(
    prompt_app,
    name="prompt",
    help=(
        "Prompt versioning: register, get, list, history, diff + "
        "composition: compose, tree (experimental, ADR-0112/0115)."
    ),
)
app.add_typer(
    label_app,
    name="label",
    help=(
        "Deployment labels: set, get, list, history + protected-label "
        "maker-checker: protect, propose-move, approve-move, status "
        "(experimental, ADR-0113/0114)."
    ),
)
app.add_typer(backup_app, name="backup")
app.command("restore")(restore_cmd)
app.command("approve")(approve_cmd)
app.command("rollback")(rollback_cmd)
app.command("unregister")(unregister_cmd)
app.add_typer(eval_app, name="eval", help="Run and manage evaluation suites.")
# NF-230 (ADR-0154, experimental). Registered here, not in eval_run.py, to keep that file free.
eval_app.add_typer(suite_chain_app, name="suite-chain")
app.add_typer(
    experiment_app,
    name="experiment",
    help="Dataset-experiment harness: run, list, show, compare (experimental, ADR-0120).",
)
app.add_typer(
    media_app,
    name="media",
    help=(
        "Content-addressed media on model calls: list "
        "(experimental, ADR-0125)."
    ),
)
app.add_typer(
    session_app,
    name="session",
    help=(
        "Group N independent runs into one multi-turn session: new, add, "
        "list, reindex, show, export, verify-bundle, import (experimental, "
        "ADR-0122); replay them in order (experimental, ADR-0123)."
    ),
)
app.add_typer(
    events_app,
    name="events",
    help="Lifecycle event log and outbound webhooks (experimental, opt-in).",
)
app.command("export-evidence")(export_evidence_cmd)
app.add_typer(
    evidence_app,
    name="evidence",
    help="Completeness assertion, criterion bindings, re-performance attestation (experimental).",
)
app.command("export-annex-iv")(export_annex_iv_cmd)
app.command("export-nis2")(export_nis2_cmd)
app.command("export-ropa")(export_ropa_cmd)
app.command("export-aibom")(export_aibom_cmd)
app.command("export-hipaa-proof")(export_hipaa_proof_cmd)
app.command("export-nist-rmf")(export_nist_rmf_cmd)
app.add_typer(
    export_examiner_app,
    name="export-examiner",
    help="Export examiner-mode evidence packages (BagIt, FDA PCCP, ISO 42001).",
)
app.command("export")(export_cmd)
app.command("export-blob")(export_blob_cmd)
app.command("export-rocrate")(export_rocrate_cmd)
app.command("export-rocrate-science")(export_rocrate_science_cmd)
app.command("export-c2pa")(export_c2pa_cmd)
app.command("export-model-risk")(export_model_risk_cmd)
app.command("export-model-independence")(export_model_independence_cmd)
app.command("export-retention")(export_retention_cmd)
app.command("export-adverse-action")(export_adverse_action_cmd)
app.command("export-cat")(export_cat_cmd)
app.command("export-public-annex-viii")(export_public_annex_viii_cmd)
app.command("export-transparency-register")(export_transparency_register_cmd)
app.command("export-public-disclosure")(export_public_disclosure_cmd)
app.command("export-foia")(export_foia_cmd)
app.command("export-whistleblower")(export_whistleblower_cmd)
app.command("export-citizen-explanation")(export_citizen_explanation_cmd)
app.command("export-public-incident")(export_public_incident_cmd)
app.command("export-election-disclosure")(export_election_disclosure_cmd)
app.command("export-accessibility-claim")(export_accessibility_claim_cmd)
app.command("export-control-attestation")(export_control_attestation_cmd)
app.command("export-rai-scorecard")(export_rai_scorecard_cmd)
app.command("export-part11")(export_part11_cmd)
app.command("export-system-card")(export_system_card_cmd)
app.add_typer(
    export_compliance_app,
    name="export-compliance",
    help=(
        "Export EU AI Act / ISO / NIST compliance evidence (ADR-0107): "
        "genai-profile, iso42001, gpai53, pmm."
    ),
)
app.add_typer(
    euaiact_app,
    name="euaiact",
    help="EU AI Act Article 12 compliance: structured log export for authority access requests.",
)
app.add_typer(
    aibom_app,
    name="aibom",
    help="AI Bill of Materials (AI-SBOM) — CycloneDX ML-BOM v1.7 status and coverage.",
)
app.add_typer(
    dataset_app,
    name="dataset",
    help="Dataset supply-chain provenance (signed provenance cards, NF-058).",
)
app.add_typer(
    incident_app,
    name="incident",
    help="Incident records with EU AI Act Art. 73 deadline clock (experimental).",
)
app.add_typer(
    collector_app,
    name="collector",
    help="Event-buffer operations: offset-replay rebuild (experimental, ADR-0020).",
)
app.add_typer(
    comment_app,
    name="comment",
    help="Append-only comments on capsule evidence (experimental, ADR-0121).",
)
app.add_typer(
    annotate_app,
    name="annotate",
    help="Human annotation queues — route subjects to reviewers, emit HUMAN scores "
    "(experimental, ADR-0118).",
)
app.add_typer(
    score_app,
    name="score",
    help="Submit externally-computed scores for a capsule, append-only "
    "(experimental, ADR-0119).",
)
app.command("diff")(diff_cmd)
app.command("diagnose")(diagnose_cmd)
app.command("insights")(insights_cmd)
app.command("redact")(redact_cmd)
app.command("subject-proof")(subject_proof_cmd)
app.command("replay")(replay_cmd)
app.command("report")(report_cmd)
app.command("query")(query_cmd)
app.add_typer(
    view_app,
    name="view",
    help="Saved views: named, persisted nova query definitions (experimental, ADR-0130).",
)
app.command("trend")(trend_cmd)
app.command("scan-secrets")(scan_secrets_cmd)
app.command("search")(search_cmd)
app.command("assure")(assure_cmd)
app.command("assure-case")(assure_case_cmd)
app.command("assure-coverage")(assure_coverage_cmd)
app.command("trust-radar")(trust_radar_cmd)
app.command("redaction-xray")(redaction_xray_cmd)
app.command("validate")(validate_cmd)
app.command("verify")(verify_cmd)
app.command("serve")(serve_cmd)
app.add_typer(lineage_app, name="lineage")
app.add_typer(memory_app, name="memory")
app.add_typer(
    graph_app,
    name="graph",
    help="Execution-graph projections from captured capsules (experimental, ADR-0124).",
)
app.add_typer(
    lineage_store_app,
    name="lineage-store",
    help=(
        "Lineage store migration (into a SQLite lineage store) and deployment "
        "profiles (KuzuDB, JanusGraph)."
    ),
)
app.add_typer(
    hold_app,
    name="hold",
    help="Place and release legal holds to prevent capsule deletion.",
)
app.add_typer(
    hitl_app,
    name="hitl",
    help="Human-agent accountability evidence, read-only (experimental, ADR-0150).",
)
app.add_typer(
    consent_app,
    name="consent",
    help="ISO/IEC TS 27560-shaped consent receipts: record, show, verify (experimental, ADR-0150).",
)
app.add_typer(
    retention_app,
    name="retention",
    help="Apply data-retention policy bindings: plan, apply, status, explain (ADR-0134).",
)
app.add_typer(
    asset_app,
    name="asset",
    help="Asset lifecycle operations (diff, etc.).",
)
app.add_typer(capsule_app, name="capsule")
app.add_typer(
    rebuild_app,
    name="rebuild-metadata-db",
    help="Rebuild the metadata database from the manifest chain log (disaster recovery).",
)
app.add_typer(policy_app, name="policy", help="Manage and test OPA Rego promotion policies.")
app.add_typer(
    audit_app,
    name="audit",
    help="Map capsule evidence to regulatory controls and report coverage gaps.",
)
app.add_typer(audit_log_app, name="audit-log")
# ADR-0301: explicit first-run sealing setup (local, self-asserted identity).
seal_app.command("init")(seal_init_cmd)
app.add_typer(
    seal_app,
    name="seal",
    help="NovaSeal cryptographic signing (init, propose, approve, verify).",
)
app.command("doctor")(doctor_cmd)
app.command("support-bundle")(support_bundle_cmd)
app.add_typer(
    server_app,
    name="server",
    help="Manage the multi-user REST API server.",
)
app.command("login")(login_cmd)
app.command("logout")(logout_cmd)
app.command("migrate-to-postgres")(migrate_to_postgres_cmd)
app.command("migrate")(migrate_capsule_cmd)
# NF-332 (ADR-0165 P2): record a format-migration hop in facets.preservation.
app.command("migrate-format")(migrate_format_cmd)
# NF-333/334 (ADR-0165 P3, record-only): crypto re-seal events + LTV renewal chain.
app.add_typer(
    preservation_app,
    name="preservation",
    help="Record/verify crypto re-seals and LTV timestamp renewals (ADR-0165, experimental).",
)
app.command("migrate-schema")(migrate_schema_cmd)

app.add_typer(
    capsule_phase3_app,
    name="run",
    help="Parent/child capsule operations for distributed runs.",
)
app.add_typer(
    metadata_db_app,
    name="db",
    help="Manage the metadata database (migrations, schema upgrades).",
)
app.add_typer(
    classify_app,
    name="classify",
    help="Classify an AI system's risk tier (EU AI Act, NIST AI RMF, OMB M-24-10).",
)
app.add_typer(
    safety_case_app,
    name="safety-case",
    help="Compile/verify/export an evidence-grounded safety case (ADR-0095).",
)
# ADR-0170 P2 (NF-383/384/386) + P4 NF-390: risk-transfer evidence — records, never decides.
# `insurability` lives in its own module and is attached to the group here.
insurance_app.command("insurability")(insurability_cmd)
app.add_typer(
    insurance_app,
    name="insurance",
    help="Risk-transfer evidence: liability chain, SLA breach, coverage trigger, "
    "insurability classification (experimental, ADR-0170). Never decides fault, "
    "coverage or a payout.",
)
# ADR-0164 P2 (NF-323) + P3 (NF-322/329): agentic-science provenance — record-only.
app.add_typer(
    science_app,
    name="science",
    help=(
        "Agentic-science provenance: reproducibility receipt, lab experiment, "
        "instrument provenance (experimental, ADR-0164)."
    ),
)
# ADR-0163 P3 (NF-315): A2A payment-provenance chain walk — record-only.
app.add_typer(
    settlement_app,
    name="settlement",
    help="Settlement-provenance evidence: A2A payment-chain walk (experimental, "
    "ADR-0163). Never moves money or decides a dispute.",
)
# ADR-0167 P2 (NF-352/357): frontier-safety evidence readers — record-only.
app.add_typer(
    frontier_safety_app,
    name="safety",
    help="Frontier-safety evidence: control decisions, tripwires, alignment signals "
    "(experimental, ADR-0167).",
)
# ADR-0168 P2 (NF-363): transitive cross-org trust path — show / offline verify.
app.add_typer(
    trust_path_app,
    name="trust-path",
    help="Transitive cross-org trust path: show / offline-verify against pinned "
    "anchors (experimental, ADR-0168).",
)
app.add_typer(
    ledger_app,
    name="ledger",
    help="Adversary-anchored accountability ledger: anchor/verify/status (ADR-0094).",
)
app.add_typer(
    kg_app,
    name="kg",
    help="Capsule Knowledge Graph: ingest, query, and inspect (requires novafabric\\[scale-kg]).",
)
app.add_typer(
    jobs_app,
    name="jobs",
    help="Durable background jobs: list, status and cancel (ADR-0242, experimental).",
)

# Top-level `nova new-run-id` shortcut (FR-27)
app.command(
    "new-run-id",
    help="Print a fresh run ID for NOVAFABRIC_GLOBAL_RUN_ID. `nova capture` puts that ID on its "
    "--emit-spool events, not in the capsule.",
)(lazy("novafabric.capsule.cli:capsule_phase3_app.registered_commands.0.callback"))


app.add_typer(
    schema_app,
    name="schema",
    help="List capsule event schema types.",
)
cost_app.command("fairness")(cost_fairness_cmd)
# NF-148 (ADR-0146 D3): wasted/failure-spend attribution over captured run cost + status.
cost_app.command("attribute")(cost_attribute_cmd)
# NF-142 (ADR-0146 P2): acted-as delegation cost rollup — report-only, no facet written.
cost_app.command("rollup")(cost_rollup_cmd)
# ADR-0132 D3/D4: token usage-type composition over the manifest usage_totals aggregate.
cost_app.command("usage-breakdown")(cost_usage_breakdown_cmd)
app.add_typer(
    cost_app,
    name="cost",
    help="Report LLM cost attribution per run.",
)
app.add_typer(
    pricing_app,
    name="pricing",
    help="Local model-pricing catalog: list, show, add (ADR-0133, experimental).",
)
app.add_typer(
    energy_app,
    name="energy",
    help="Energy-Anchored Action Receipts: measure/attest/verify/report (ADR-0093).",
)
app.add_typer(
    storage_scale_app,
    name="storage",
    help="Inspect and validate WORM storage objects.",
)
app.add_typer(
    erasure_app,
    name="erasure",
    help="Request and track GDPR PII erasure for a data subject.",
)
app.add_typer(
    pii_app,
    name="pii",
    help=(
        "GDPR Art.17 crypto-shredding (ADR-0069/0314) — experimental: erasure makes PII "
        "unreadable only in capsules captured with --pii-subject."
    ),
)
# NF-179 (ADR-0149): portable agent-passport projection — offline green/amber/red.
app.add_typer(passport_app, name="passport")
# ADR-0162 P2 (NF-303/NF-310): embodied ODD record + trajectory chain, offline.
app.add_typer(embodied_app, name="embodied")
# ADR-0171 P2 (NF-392/395/396): shared-store access ledger + cross-run derivation.
app.add_typer(memstore_app, name="memstore")
# ADR-0152 P2 (NF-202/206): checkpoint-chain show/verify over model_provenance, offline.
app.add_typer(model_app, name="model")

# `nova policy capture-level get/set` — nested under existing policy typer
policy_app.add_typer(
    capture_level_app,
    name="capture-level",
    help=(
        "Show or validate the capture level (experimental; read from NOVA_CAPTURE_LEVEL, "
        "nothing is stored)."
    ),
)

# Group `nova --help` into panels, once the commands are there.
app.when_loaded(apply_help_panels)

if __name__ == "__main__":
    app()
