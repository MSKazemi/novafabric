"""Exception text goes into an answer only where a reviewer listed it as safe.

The sweep reads every ``except ... as exc`` clause and every function that takes an error
in ``nova serve`` and ``nova server``, and finds each use of the error's own text
(``str(exc)``, ``f"{exc}"``, ``exc.args``...) outside a log call, an audit entry and
:mod:`novafabric.serve.safe_errors`. Such a use passes only when it is listed here:

* :data:`OWN_SENTENCES`: a NovaFabric class whose messages are sentences written for the
  caller. They name what the request named and hold no server path, no text of a library
  and nothing that is stored.
* :data:`REVIEWED`: one place, for a class that Python or a library raises too.

A function takes an error when a parameter is annotated with an error class. A parameter
with no annotation, or ``object`` or ``Any``, counts too when it is named like an error or
a call in the two packages hands it one.

A new one fails. Answer with ``client_error_text`` or ``withheld_text``; list it only after
reading every message the class is raised with.

``traceback.format_exc()``, ``sys.exc_info()`` and the like read the error without being
given it, and a traceback names files of the server. So every such call in the two
packages, outside a log call, is listed in :data:`REVIEWED_TRACEBACKS`.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator, Mapping
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "novafabric"

OWN_SENTENCES = frozenset(
    """
    AirGappedError ApprovalNoteTooLongError AssetNotFoundError BadRequestError
    BlankWorkspaceError
    BundleTooLargeError BypassRefusedError CapsuleNotSealedError CapsuleRejectedError
    CapsuleSealBrokenError CapsuleSystemError ConflictError ContentIndexUnavailableError
    DuplicateAssetError DuplicateUserNameError ForbiddenError IdempotencyConflictError
    IncidentNotFoundError IncidentTransitionError InvalidCursorError InvalidEventTypeError
    InvalidLifecycleTransitionError InvalidPeriodRangeError InvalidRegistryNameError
    InvalidRoleError InvalidWebhookUrlError KGCapsuleError LastAdminError
    ManifestTooLargeError NotFoundError NotRedeliverableError OTLPIngestError
    ObjectLockNotSupportedError PayloadTooLargeError PreconditionFailedError
    QueryExecutionError QueryParseError QuotaExceededError RatchetError RebuildSourceError
    RegistrationStatusError RevokedKeyError RollbackError RotateOverlapError
    RunIdConflictError SamlValidationError SamlVerifierUnavailableError ScopeNotEmptyError
    ScopeRequiredError ScoreConfigViolation SecretUnavailableError SessionRefusedError
    SlugConflictError StorageWriteError StoredRecordError StreamRefusedError
    SubmissionInvalidError TicketBundleMismatchError TicketInvalidError TooManyStreamsError
    UnknownQueryEngineError UnknownScopeError UnknownWebhookError UnknownWorkspaceError
    UnregisterBlockedError UnsafePathSegmentError UnsupportedWithObjectStoreError
    WorkspaceBindingError YamlLimitError _Forbidden _Refusal _Unauthenticated
    """.split()
)

#: ``file::function::class`` -> why its text may be used there.
REVIEWED: dict[str, str] = {
    "serve/app.py::_kg_unavailable::Exception": (
        "KGUnavailableError and KGBusyError: caller-safe texts of the gateway"
    ),
    "serve/app.py::_redact_and_write::Exception": "for the audit entry; the answer is a fixed text",
    "serve/app.py::_validate::JSONDecodeError": (
        "what is wrong inside the capsule's own file; an OS error is withheld"
    ),
    "serve/app.py::_validate::ValidationError": (
        "what is wrong inside the capsule's own file; an OS error is withheld"
    ),
    "serve/app.py::_validate::ValueError": (
        "what is wrong inside the capsule's own file; an OS error is withheld"
    ),
    "serve/app.py::_validate::YAMLError": (
        "what is wrong inside the capsule's own file; an OS error is withheld"
    ),
    "serve/app.py::api_incidents_create::ValueError": (
        "the submitted fields only; the store is opened after this clause"
    ),
    "serve/app.py::compliance_audit_bundle_endpoint::CapsuleSealInvalidError": (
        "a reason code of the seal check"
    ),
    "serve/app.py::compliance_audit_verify_endpoint::_PydanticValidationError": (
        "what is wrong in the submitted document"
    ),
    "serve/app.py::compliance_export_c2pa_endpoint::CapsuleSealInvalidError": (
        "a reason code of the seal check"
    ),
    "serve/app.py::compliance_export_rocrate_endpoint::CapsuleSealInvalidError": (
        "a reason code of the seal check"
    ),
    "serve/app.py::compliance_pii_erase_endpoint::ValueError": (
        "parse_retention_months' own sentences"
    ),
    "serve/app.py::failed::BaseException": "a background loop's own log",
    "serve/app.py::issue_token_endpoint::ValueError": (
        "token_store.issue's own sentences about label and scope"
    ),
    "serve/app.py::promote_asset_endpoint::PromotionBlockedError": "its public_message is answered",
    "serve/app.py::redact_endpoint::DeleteBlockedError": (
        "a hold or WORM lock; an unreadable WORM database is withheld"
    ),
    "serve/app.py::register_asset_from_yaml_endpoint::VersionReuseError": (
        "the registry's own refusal: the submitted name and version, and a label's name"
    ),
    "serve/app.py::rollback_asset_endpoint::PromotionBlockedError": (
        "its public_message is answered"
    ),
    "serve/app.py::submit_score_endpoint::_PydanticValidationError": (
        "what is wrong in the submitted document"
    ),
    "serve/capsule_loader.py::load_capsule_manifest::CapsuleFileTooLargeError": (
        "internal error; the YAMLError handler answers a fixed text"
    ),
    "serve/capsule_loader.py::load_capsule_manifest::CapsuleEntryError": (
        "internal error; the YAMLError handler answers a fixed text"
    ),
    "serve/capsule_loader.py::load_capsule_manifest::ValueError": (
        "internal error; the YAMLError handler answers a fixed text"
    ),
    "serve/evidence_verify.py::_compute_verdict::_VERDICT_ERRORS": (
        "a verdict's reason; the bundle routes answer a fixed text"
    ),
    "serve/object_store_view.py::read_manifest_chain::BackendNotConfiguredError": (
        "our two sentences: the backend's kind and the names of the settings, no value"
    ),
    "serve/console_read.py::_answerable::TrendUsageError": (
        "what check_trend_request says of the caller's own parameters; it opens no store"
    ),
    "serve/console_read.py::_retention_errors::RetentionReadError": (
        "the fixed sentences of retention/reads.py; they quote nothing stored"
    ),
    "serve/console_read.py::_retention_errors::RetentionTooLargeError": (
        "the fixed sentences of retention/reads.py and one limit of that module"
    ),
    "serve/routers/console_read.py::_answer::ReadTooLargeError": (
        "the operations' own fixed sentences; they quote nothing stored"
    ),
    "serve/routers/console_upload.py::_answer::ReadTooLargeError": (
        "the upload checks' own fixed sentences; they quote nothing of the file"
    ),
    "serve/routers/console_upload.py::_answer::ReadUnusableError": (
        "the upload checks' own fixed sentences; they quote nothing of the file"
    ),
    "serve/routers/console_upload.py::_request_parameters::ReadTooLargeError": (
        "one fixed sentence about the item count; it quotes nothing of the request"
    ),
    "serve/routers/console_upload.py::_request_parameters::ReadUnusableError": (
        "one fixed sentence about a private key; it quotes nothing of the request"
    ),
    "serve/routers/console_upload.py::_request_parameters::ValidationError": (
        "only the names of declared parameters; no input, message or unknown key"
    ),
    "serve/paths.py::confine::OSError": "replaced by the caller (_path_refusal_text)",
    "serve/paths.py::confine::RuntimeError": "replaced by the caller (_path_refusal_text)",
    "serve/paths.py::confine::ValueError": "replaced by the caller (_path_refusal_text)",
    "serve/refusal_text.py::change_refusal::Any": (
        "DeleteBlockedError: the two codes that name a server file are withheld; the other "
        "sentences name a run, a registry or a hold"
    ),
    "serve/refusal_text.py::delete_refusal::Any": (
        "DeleteBlockedError: the two codes that name a server file are withheld; the other "
        "sentences name a run, a registry or a hold"
    ),
    "serve/refusal_text.py::hold_lock_refusal::HoldLockError": (
        "raised by retention/holds.py alone: its own sentence and the operating system's "
        "strerror; the file name is written relative to the data folder or alone"
    ),
    "serve/refusal_text.py::score_refusal::Exception": (
        "an error without a public_message carries a sentence for the caller"
    ),
    "serve/reports.py::_nothing_recorded::Exception": "compared with a text; not answered",
    "serve/routers/compliance_exports.py::run_export::KeyError": (
        "a plain ValueError of a builder, bounded; any other is withheld"
    ),
    "serve/routers/compliance_exports.py::run_export::TypeError": (
        "a plain ValueError of a builder, bounded; any other is withheld"
    ),
    "serve/routers/compliance_exports.py::run_export::ValueError": (
        "a plain ValueError of a builder, bounded; any other is withheld"
    ),
    "serve/routers/cost_trio.py::attribute_endpoint::TypeError": (
        "the cost functions' own sentences about the submitted numbers"
    ),
    "serve/routers/cost_trio.py::attribute_endpoint::ValueError": (
        "the cost functions' own sentences about the submitted numbers"
    ),
    "serve/routers/cost_trio.py::fairness_endpoint::TypeError": (
        "the cost functions' own sentences about the submitted numbers"
    ),
    "serve/routers/cost_trio.py::fairness_endpoint::ValueError": (
        "the cost functions' own sentences about the submitted numbers"
    ),
    "serve/routers/cost_trio.py::usage_breakdown_endpoint::TypeError": (
        "the cost functions' own sentences about the submitted numbers"
    ),
    "serve/routers/cost_trio.py::usage_breakdown_endpoint::ValueError": (
        "the cost functions' own sentences about the submitted numbers"
    ),
    "serve/routers/dashboards.py::_decode_error::BaseException": (
        "the JSON parser's sentence about the request body"
    ),
    "serve/routers/dashboards.py::_file_error::DashboardError": (
        "the file's directory is taken out; an OS error is withheld"
    ),
    "serve/routers/dashboards.py::_validator_text::DashboardError": (
        "the validator's sentence about the document; a broken installation is withheld"
    ),
    "serve/routers/evidence_cart.py::_capsule_refusal::Exception": (
        "a reason code of the seal check"
    ),
    "serve/routers/evidence_cart.py::_export::CapsuleSealInvalidError": (
        "a reason code of the seal check"
    ),
    "serve/routers/evidence_cart.py::_export::CapsuleValidationError": (
        "for the audit entry; the answer is client_error_text"
    ),
    "serve/routers/evidence_cart.py::_export::PolicyDeniedError": (
        "for the audit entry; the answer is client_error_text"
    ),
    "serve/routers/evidence_cart.py::_export::UnsafeSkipsError": (
        "for the audit entry; the answer is client_error_text"
    ),
    "serve/routers/holds.py::create_hold::ValueError": (
        "the hold store's own sentences about the submitted hold"
    ),
    "serve/routers/saved_views.py::delete_saved_view::ViewError": (
        "shown_text takes the server directory out"
    ),
    "serve/routers/saved_views.py::delete_saved_view::ViewNotFoundError": (
        "admin only, without the views directory; any other role gets a fixed sentence"
    ),
    "serve/routers/saved_views.py::save_saved_view::HeldOutputError": (
        "shown_record takes the server directory out"
    ),
    "serve/routers/saved_views.py::save_saved_view::ViewError": (
        "shown_text takes the server directory out"
    ),
    "serve/routers/saved_views.py::save_saved_view::ViewExistsError": (
        "shown_text takes the server directory out"
    ),
    "serve/safe_errors.py::_refuse_broken_seal::BaseException": (
        "compared with the known seal reasons"
    ),
    "serve/safe_errors.py::redacted_exception_text::BaseException": (
        "makes the redacted text for the server log"
    ),
    "serve/validation_errors.py::_handler::RequestValidationError": (
        "what is wrong in the submitted request, bounded"
    ),
    "serve/topology/ads_encoder.py::validate::Exception": (
        "checks a batch this server made; no route calls it"
    ),
    "server/auth.py::_try_offline_token::Exception": (
        "the revoked-token sentence; every other text is withheld"
    ),
    "server/auth.py::_try_offline_token::PyJWTError": (
        "PyJWT's sentence about the caller's own token"
    ),
    "server/auth.py::verify_token::DecodeError": "PyJWT's sentence about the caller's own token",
    "server/auth.py::verify_token::PyJWTError": "PyJWT's sentence about the caller's own token",
    "server/capsule_delete.py::_move_to_tombstone::OSError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::_remove_index_and_capsule::BaseException": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::_remove_index_and_capsule::OSError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::_require_moved::OSError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::_room_for_entry::OSError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::_unheld::ManifestWriteError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::_unheld::OSError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::rewrite_guard::ManifestWriteError": (
        "the redact route answers a fixed sentence for hold_lock_unavailable (change_refusal)"
    ),
    "server/capsule_delete.py::rewrite_guard::OSError": (
        "the redact route answers a fixed sentence for hold_lock_unavailable (change_refusal)"
    ),
    "server/capsule_delete.py::check_deletable::OSError": (
        "only the operating system's sentence for a folder it cannot look into (strerror), "
        "which names no file"
    ),
    "server/capsule_delete.py::active_worm_hold::WormStateUnavailableError": (
        "replaced by the delete routes (delete_refusal, withheld_text)"
    ),
    "server/capsule_delete.py::policy_entries::OSError": (
        "replaced by the delete routes (delete_refusal, withheld_text); GET /api/holds answers "
        "a fixed reason"
    ),
    "server/capsule_delete.py::policy_entries::RegistryStateUnreadableError": (
        "replaced by the delete routes (delete_refusal, withheld_text); GET /api/holds answers "
        "a fixed reason"
    ),
    "server/config.py::_load_explicit_file::OSError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::load_config::FileTooLargeError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::load_config::IsADirectoryError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::load_config::NotRegularFileError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::_require_loadable_pair::OSError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::_require_loadable_pair::SSLError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::_require_readable_file::OSError": (
        "read at start-up, before anything is answered"
    ),
    "server/config.py::_revalidate_after_overrides::PydanticValidationError": (
        "read at start-up, before anything is answered"
    ),
    "server/deprecation.py::deprecated::DeprecationWindowError": (
        "raised while the routes are built; not answered"
    ),
    "server/deprecation_gate.py::check_register_rows::DeprecationWindowError": (
        "raised while the routes are built; not answered"
    ),
    "server/errors.py::validation_error_handler::ValidationError": "the route's own sentence",
    "server/ingest.py::_open_member::_CORRUPT_MEMBER_ERRORS": (
        "the text of zipfile, zlib or lzma about the caller's own archive"
    ),
    "server/ingest.py::_read_member_chunk::_CORRUPT_MEMBER_ERRORS": (
        "the text of zipfile, zlib or lzma about the caller's own archive"
    ),
    "server/observability.py::check::OSError": "kept to log a change of state; not answered",
    "serve/refusal_text.py::spec_refusal::Exception": (
        "the validator's sentence about the submitted spec; its temporary file is taken out"
    ),
    "server/routes/capsules.py::_load_manifest::CapsuleRequiredFileError": (
        "a link or special file, named relative to the capsule"
    ),
    "server/routes/capsules.py::submit_score::_PydanticValidationError": (
        "what is wrong in the submitted document"
    ),
    "server/routes/evidence.py::_export_bundle::CapsuleSealInvalidError": (
        "a reason code of the seal check"
    ),
    "server/routes/usage.py::_membership_rows_read_only::Error": (
        "compared with a text; not answered"
    ),
    "server/s3_capsule_store.py::_manifest_of::ValueError": (
        "_read_manifest and _require_relative name the upload's own entry"
    ),
    "server/s3_capsule_store.py::publish::ValueError": (
        "_read_manifest and _require_relative name the upload's own entry"
    ),
    "server/saml.py::_mapping_roles_allowed::ValueError": (
        "a check of the configuration at start-up; not answered"
    ),
    "server/schema_skew.py::_read_stamp_sqlite::OperationalError": (
        "compared with a text; not answered"
    ),
    "server/scim_store.py::_add_tombstone_external_id::OperationalError": (
        "compared with a text; not answered"
    ),
    "server/usage_export.py::_is_missing_table::Error": (
        "replaced by the usage route with a fixed text"
    ),
    "server/usage_export.py::chargeback_rows::Error": (
        "replaced by the usage route with a fixed text"
    ),
    "server/usage_export.py::open_usage_db_read_only::Error": (
        "replaced by the usage route with a fixed text"
    ),
}

SAFE_CALLS = frozenset({"client_error_text", "withheld_text", "redacted_exception_text"})
LOGGERS = frozenset({"logger", "_logger", "log", "_log", "logging"})
#: Attributes that hold an error's text or a part of it.
TEXT_ATTRIBUTES = frozenset(
    {"args", "message", "msg", "strerror", "filename", "filename2", "reason"}
    | {"errors", "json", "doc", "object", "stderr", "output", "problem"}
)
#: Functions, by their last name, that make a text of the error given to them.
TEXT_CALLS = frozenset(
    {"str", "repr", "ascii", "format", "format_map"}
    | {"format_exception", "format_exception_only", "print_exception"}
)
#: Functions with ``audit`` in the name that hand back what they are given.
ANSWERING_AUDITS = frozenset({"_audited"})


def _not_an_answer(call: ast.Call) -> bool:
    """True for a call that logs, audits or withholds what it is given."""
    name = ast.unparse(call.func)
    last = name.rpartition(".")[2]
    if last in ANSWERING_AUDITS:
        return False
    return last in SAFE_CALLS or name.partition(".")[0] in LOGGERS or "audit" in name.lower()


def _aliases(body: list[ast.stmt], var: str) -> set[str]:
    """*var* and every name that *body* gives to the same error (``problem = exc``)."""
    names = {var}
    nodes = [node for statement in body for node in ast.walk(statement)]
    while True:
        found = set(names)
        for node in nodes:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign | ast.NamedExpr):
                targets, value = [node.target], node.value
            else:
                continue
            if value is not None and _is_one_of(value, names):
                found |= {t.id for t in targets if isinstance(t, ast.Name)}
        if found == names:
            return names
        names = found


def _is_one_of(node: ast.AST, names: set[str]) -> bool:
    """True when *node* is the error itself, also as ``exc.__cause__`` or ``x or exc``."""
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Attribute):
        return node.attr in {"__cause__", "__context__"} and _is_one_of(node.value, names)
    if isinstance(node, ast.BoolOp):
        return any(_is_one_of(value, names) for value in node.values)
    if isinstance(node, ast.IfExp):
        return _is_one_of(node.body, names) or _is_one_of(node.orelse, names)
    if isinstance(node, ast.NamedExpr):
        return _is_one_of(node.value, names)
    return False


def _formatted(node: ast.expr) -> list[ast.expr]:
    """The values on the right of ``"..." % values``."""
    if isinstance(node, ast.Tuple):
        return node.elts
    return list(node.values) if isinstance(node, ast.Dict) else [node]


def _raw_uses(node: ast.AST, names: set[str]) -> Iterator[ast.AST]:
    """Each place under *node* that takes the text of the error called one of *names*."""
    if isinstance(node, ast.Call):
        if _not_an_answer(node):
            return
        called = ast.unparse(node.func).rpartition(".")[2]
        given = [*node.args, *(keyword.value for keyword in node.keywords)]
        if called in TEXT_CALLS and any(_is_one_of(value, names) for value in given):
            yield node
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
        if any(_is_one_of(value, names) for value in _formatted(node.right)):
            yield node
    if isinstance(node, ast.FormattedValue) and _is_one_of(node.value, names):
        yield node
    if isinstance(node, ast.Attribute) and node.attr in TEXT_ATTRIBUTES:
        if _is_one_of(node.value, names):
            yield node
    if isinstance(node, ast.ExceptHandler) and node.name in names:
        return  # another error of the same name; it has its own turn
    for child in ast.iter_child_nodes(node):
        yield from _raw_uses(child, names)


def _error_classes(annotation: ast.expr | None) -> list[str]:
    """The classes *annotation* or an ``except`` clause names, one by one."""
    if annotation is None:
        return []
    if isinstance(annotation, ast.Tuple):
        return [name for item in annotation.elts for name in _error_classes(item)]
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        return _error_classes(annotation.left) + _error_classes(annotation.right)
    if isinstance(annotation, ast.Subscript):
        if ast.unparse(annotation.value).rpartition(".")[2] in ("Optional", "Union"):
            return _error_classes(annotation.slice)
    return [ast.unparse(annotation)]


def _is_error_name(name: str) -> bool:
    last = name.rpartition(".")[2]
    return last.endswith(("Error", "Exception", "_Unauthenticated", "_Forbidden"))


#: Annotations that do not say what a parameter holds.
UNTELLING = frozenset({"object", "Any", "typing.Any"})
_ERROR_PARAMETER = re.compile(r"(^|_)(e|ex|exc|err|error|exception)$")

Function = ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda


def _parameter_classes(parameter: ast.arg, handed: bool) -> list[str]:
    """The classes under which *parameter* is followed; empty when it holds no error."""
    kinds = [c for c in _error_classes(parameter.annotation) if c != "None"]
    errors = [c for c in kinds if _is_error_name(c)]
    if errors:
        return errors
    if set(kinds) - UNTELLING:
        return []
    if handed or _ERROR_PARAMETER.search(parameter.arg):
        return kinds[:1] or ["untyped"]
    return []


def _sources(
    node: ast.AST, handed: set[tuple[ast.AST, str]]
) -> Iterator[tuple[str, list[str], list[ast.stmt]]]:
    """``(variable, classes, body)`` of each error *node* itself binds."""
    if isinstance(node, ast.ExceptHandler) and node.name:
        yield node.name, _error_classes(node.type), node.body
    elif isinstance(node, Function):
        body: list[ast.stmt] = [ast.Expr(node.body)] if isinstance(node, ast.Lambda) else node.body
        for arg in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
            classes = _parameter_classes(arg, (node, arg.arg) in handed)
            if classes:
                yield arg.arg, classes, body


def _bound_errors(
    node: ast.AST, function: str, handed: set[tuple[ast.AST, str]]
) -> Iterator[tuple[str, str, list[str], list[ast.stmt]]]:
    """``(function, variable, classes, body)`` of each error bound under *node*."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        function = node.name
    for var, classes, body in _sources(node, handed):
        yield function, var, classes, body
    for child in ast.iter_child_nodes(node):
        yield from _bound_errors(child, function, handed)


def _handed_parameters(call: ast.Call, function: Function, names: set[str]) -> list[str]:
    """The parameters of *function* that *call* gives the error to."""
    parameters = [arg.arg for arg in [*function.args.posonlyargs, *function.args.args]]
    if isinstance(call.func, ast.Attribute) and parameters[:1] in (["self"], ["cls"]):
        parameters = parameters[1:]
    given = [p for p, value in zip(parameters, call.args, strict=False) if _is_one_of(value, names)]
    return given + [k.arg for k in call.keywords if k.arg and _is_one_of(k.value, names)]


def uses_in(sources: Mapping[str, str]) -> list[tuple[str, str, int]]:
    """``(place, class, line)`` of each raw use; the place is ``file::function::class``.

    A call is matched to every function of that name in *sources*, and followed until no
    further parameter is handed an error.
    """
    trees = {filename: ast.parse(source) for filename, source in sources.items()}
    functions: dict[str, list[Function]] = {}
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                functions.setdefault(node.name, []).append(node)
    handed: set[tuple[ast.AST, str]] = set()
    while True:
        bound = [
            (filename, function, classes, body, _aliases(body, var))
            for filename, tree in trees.items()
            for function, var, classes, body in _bound_errors(tree, "<module>", handed)
        ]
        calls = (
            (node, names)
            for *_, body, names in bound
            for statement in body
            for node in ast.walk(statement)
            if isinstance(node, ast.Call) and not _not_an_answer(node)
        )
        found = handed | {
            (function, parameter)
            for call, names in calls
            for function in functions.get(ast.unparse(call.func).rpartition(".")[2], [])
            for parameter in _handed_parameters(call, function, names)
        }
        if found == handed:
            break
        handed = found
    uses: list[tuple[str, str, int]] = []
    for filename, function, classes, body, names in bound:
        lines = [use.lineno for s in body for use in _raw_uses(s, names)]  # type: ignore[attr-defined]
        for name in classes:
            last = name.rpartition(".")[2]
            uses.extend((f"{filename}::{function}::{last}", last, line) for line in lines)
    return uses


def exception_text_uses(source: str, filename: str) -> list[tuple[str, str, int]]:
    """:func:`uses_in` of one file."""
    return uses_in({filename: source})


def _all_uses() -> list[tuple[str, str, int]]:
    return uses_in(
        {
            path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8")
            for package in ("serve", "server")
            for path in sorted((SRC / package).rglob("*.py"))
        }
    )


def _unlisted(uses: list[tuple[str, str, int]]) -> list[str]:
    return sorted(
        {
            f"{place} (line {line})"
            for place, name, line in uses
            if name not in OWN_SENTENCES and place not in REVIEWED
        }
    )


def test_every_use_of_exception_text_is_listed() -> None:
    unlisted = _unlisted(_all_uses())
    assert not unlisted, "answer with client_error_text / withheld_text:\n" + "\n".join(unlisted)


def test_a_new_raw_answer_is_found() -> None:
    for answer in (
        "raise HTTPException(status_code=422, detail=str(exc))",
        "return {'ok': False, 'error': f'failed: {exc!r}'}",
        "problem = exc.args[0]",
        "raise BadRequestError(repr(exc)) from exc",
        "return {'error': 'failed: %s' % exc}",
        "return {'error': '%s failed: %s' % (name, exc)}",
        "return {'error': '%(why)s' % {'why': exc}}",
        "return {'error': 'failed: {}'.format(exc)}",
        "return {'error': 'failed: {why}'.format(why=exc)}",
        "problem = exc\n        return {'error': f'failed: {problem}'}",
        "first = exc\n        second = first\n        return {'error': str(second)}",
        "cause = exc.__cause__ or exc\n        return {'error': str(cause)}",
        "return {'error': exc.errors()}",
        "return {'error': traceback.format_exception(exc)}",
        "return _audited({'ok': False, 'error': str(exc)}, args)",
    ):
        for caught in ("ValueError", "(LookupError, zipfile.BadZipFile)", "SomeNewError"):
            source = f"def route():\n    try:\n        f()\n    except {caught} as exc:\n"
            assert _unlisted(exception_text_uses(f"{source}        {answer}\n", "x.py")), answer


def test_a_new_handler_function_is_found() -> None:
    source = "async def h(request, exc: OSError):\n    return JSONResponse({'detail': str(exc)})\n"
    assert _unlisted(exception_text_uses(source, "x.py")) == ["x.py::h::OSError (line 2)"]


def test_a_parameter_that_may_hold_an_error_is_followed() -> None:
    for parameter, name, found in (
        ("e", "e", "untyped"),
        ("exc: object", "exc", "object"),
        ("write_error: Any", "write_error", "Any"),
        ("problem: OSError | None", "problem", "OSError"),
        ("problem: Optional[ValueError]", "problem", "ValueError"),
    ):
        source = f"def helper({parameter}):\n    return str({name})\n"
        assert _unlisted(exception_text_uses(source, "x.py")) == [f"x.py::helper::{found} (line 2)"]
    inline = "def route():\n    return sorted(found, key=lambda exc: str(exc))\n"
    assert _unlisted(exception_text_uses(inline, "x.py")) == ["x.py::route::untyped (line 2)"]


def test_a_helper_that_is_handed_an_error_is_followed() -> None:
    caught = "def route():\n    try:\n        f()\n    except ValueError as exc:\n        "
    for helper, call in (
        ("def helper(value):\n    return str(value)\n", "return helper(exc)"),
        ("def helper(where, value):\n    return str(value)\n", "return helper('a', value=exc)"),
        (
            "def helper(value: object):\n    return f'{value}'\n",
            "first = exc\n        helper(first)",
        ),
        (
            "class A:\n    def helper(self, value):\n        return repr(value)\n",
            "return self.helper(exc)",
        ),
        (
            "def helper(value):\n    return inner(value)\ndef inner(item):\n    return str(item)\n",
            "return helper(exc)",
        ),
    ):
        sources = {"helpers.py": helper, "x.py": f"{caught}{call}\n"}
        assert _unlisted(uses_in(sources)), helper


def test_a_parameter_that_holds_no_error_is_not_followed() -> None:
    source = (
        "def helper(value):\n    return str(value)\n"
        "def named(error: str):\n    return f'{error}'\n"
        "def route():\n    try:\n        f()\n    except ValueError as exc:\n"
        "        logger.warning('failed: %s', helper)\n"
        "        audit.append(exc)\n"
        "    return helper(1), named('a')\n"
    )
    assert exception_text_uses(source, "x.py") == []


def test_logged_audited_and_withheld_text_passes() -> None:
    source = (
        "def route():\n    try:\n        f()\n    except ValueError as exc:\n"
        "        logger.warning('failed: %s', exc.args)\n"
        "        audit.append(action='a', error=str(exc))\n"
        "        raise HTTPException(422, client_error_text(exc, where=str(exc))) from exc\n"
    )
    assert exception_text_uses(source, "x.py") == []


#: ``file::class::expression`` -> why a path-like value may stand in a trusted sentence.
PATHS_IN_SENTENCES: dict[str, str] = {
    "evidence/bundle_verify.py::BundleTooLargeError::info.file_size": "a number of bytes",
    "query/parser.py::QueryParseError::file_path": (
        "the file given to `nova query --query-file`; no route reads a query from a file"
    ),
    "server/read_limits.py::PayloadTooLargeError::exc.file or what": (
        "a file named relative to the capsule"
    ),
    "server/webhooks.py::SecretUnavailableError::KEK_PATH_ENV": "the name of a setting",
}

_PATH_NAME = re.compile(r"(^|_)(path|dir|root|base|folder|file)s?($|_)|(path|dir)$")


def paths_in_sentences(source: str, filename: str) -> list[str]:
    """Each path-like value put into the message of an :data:`OWN_SENTENCES` class.

    Read from the names in the f-string, so it catches the usual spelling and no other.
    ``.name`` and ``.stem`` pass: they hold no directory.
    """
    found = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        raised = ast.unparse(call.func).rpartition(".")[2]
        if raised not in OWN_SENTENCES:
            continue
        given = [*call.args, *(keyword.value for keyword in call.keywords)]
        for value in (node for argument in given for node in ast.walk(argument)):
            if not isinstance(value, ast.FormattedValue):
                continue
            text = ast.unparse(value.value)
            if text.rpartition(".")[2] in ("name", "stem"):
                continue
            names = (getattr(n, "id", getattr(n, "attr", "")) for n in ast.walk(value.value))
            if any(_PATH_NAME.search(name.lower()) for name in names):
                found.append(f"{filename}::{raised}::{text}")
    return found


def test_a_trusted_sentence_holds_no_path() -> None:
    found = {
        place
        for path in SRC.rglob("*.py")
        for place in paths_in_sentences(
            path.read_text(encoding="utf-8"), path.relative_to(SRC).as_posix()
        )
    }
    assert found == set(PATHS_IN_SENTENCES)


def test_a_path_in_a_trusted_sentence_is_found() -> None:
    for value in ("path", "capsule_dir", "self.root", "tmp_path", "exc.file_path"):
        source = f"raise NotFoundError(f'no capsule at {{{value}}}')\n"
        assert paths_in_sentences(source, "x.py") == [f"x.py::NotFoundError::{value}"], value
    assert paths_in_sentences("raise NotFoundError(f'no {path.name}')\n", "x.py") == []


#: Calls, by their last name, that read the error being handled or the stack, or make a
#: text of a traceback.
TRACEBACK_CALLS = frozenset(
    {"format_exc", "print_exc", "format_exception", "format_exception_only"}
    | {"print_exception", "format_tb", "print_tb", "extract_tb", "walk_tb", "exc_info"}
    | {"format_stack", "print_stack", "extract_stack", "walk_stack"}
    | {"from_exception", "formatException", "formatStack"}
)

#: ``file::function::call`` -> why a traceback may be made there.
REVIEWED_TRACEBACKS: dict[str, str] = {
    "serve/safe_errors.py::redacted_exception_text::traceback.format_exception": (
        "the redacted text of the server log"
    ),
    "server/request_id.py::format::self.formatException": "the formatter of the server log",
}


def traceback_uses(source: str, filename: str) -> list[str]:
    """Each place that makes a traceback outside a log call, as ``file::function::call``.

    A function of :mod:`traceback` imported under another name is listed at its import.
    """
    found = []

    def visit(node: ast.AST, function: str) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if isinstance(node, ast.Call):
            if _not_an_answer(node):
                return
            called = ast.unparse(node.func)
            if called == "sys.exception" or called.rpartition(".")[2] in TRACEBACK_CALLS:
                found.append(f"{filename}::{function}::{called}")
        if isinstance(node, ast.ImportFrom) and node.module == "traceback":
            renamed = [alias.name for alias in node.names if alias.asname]
            found.extend(f"{filename}::{function}::{name}" for name in renamed)
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(ast.parse(source), "<module>")
    return found


def test_no_answer_holds_a_traceback() -> None:
    found = {
        use
        for package in ("serve", "server")
        for path in (SRC / package).rglob("*.py")
        for use in traceback_uses(
            path.read_text(encoding="utf-8"), path.relative_to(SRC).as_posix()
        )
    }
    assert found == set(REVIEWED_TRACEBACKS)


def test_a_traceback_in_an_answer_is_found() -> None:
    for answer, called in (
        ("{'error': traceback.format_exc()}", "traceback.format_exc"),
        ("{'error': format_exc(limit=1)}", "format_exc"),
        ("{'error': tb.format_exc().splitlines()[-1]}", "tb.format_exc"),
        ("{'error': traceback.format_tb(problem.__traceback__)}", "traceback.format_tb"),
        ("{'error': traceback.format_stack()}", "traceback.format_stack"),
        ("{'error': repr(sys.exc_info()[1])}", "sys.exc_info"),
        ("{'error': str(sys.exception())}", "sys.exception"),
        (
            "{'error': traceback.TracebackException.from_exception(problem)}",
            "traceback.TracebackException.from_exception",
        ),
    ):
        source = f"def route():\n    return {answer}\n"
        assert traceback_uses(source, "x.py") == [f"x.py::route::{called}"], answer
    assert traceback_uses("from traceback import format_exc as why\n", "x.py")
    logged = "def route():\n    logger.error('failed: %s', traceback.format_exc())\n"
    assert traceback_uses(logged, "x.py") == []
