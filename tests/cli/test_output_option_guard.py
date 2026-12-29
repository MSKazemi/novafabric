"""The sealed-output guard changes nothing else, and no command slips past it.

Three properties of :mod:`novafabric.cli._sealed_output`:

* help text, signatures and exit behaviour are the same with and without it;
* it looks only at an existing file, never at ``-``, and writes nothing;
* every parameter that looks like an output, a database file or a directory is
  either guarded or listed here with the reason it is not, so a new one has to be
  decided;
* every library function that writes a file into a capsule directory is listed
  with the reason it cannot replace a sealed one.
"""

from __future__ import annotations

import ast
import inspect
import re
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer
import typer.testing
from typer.testing import CliRunner

from novafabric.cli import _sealed_output
from novafabric.cli import main as cli_main
from novafabric.cli._sealed_output import (
    DIRECTORY_FLAGS,
    GUARDED,
    OUTPUT_FLAGS,
    STORE_FLAGS,
    refuse_sealed_output,
)

GUARDED_FLAGS = OUTPUT_FLAGS | STORE_FLAGS | DIRECTORY_FLAGS

runner = CliRunner()


def _walk(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Every command in the tree, groups included."""
    yield path, command
    for name, child in getattr(command, "commands", {}).items():
        yield from _walk(child, (*path, name))


def _tree() -> dict[tuple[str, ...], Any]:
    return dict(_walk(typer.main.get_command(cli_main.app)))


def _flag(param: Any) -> str:
    return max(param.opts, key=len) if param.param_type_name == "option" else str(param.name)


def _unguarded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_main, "guard_output_options", lambda command: None)


# ── 1. nothing else changes ──────────────────────────────────────────────────


def test_help_is_the_same_with_and_without_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    def _helps() -> dict[tuple[str, ...], tuple[int, bytes]]:
        # The runner builds the whole command tree again for every call. Building it once
        # per side keeps every command in the comparison and most of the time out of it.
        root = typer.main.get_command(cli_main.app)
        monkeypatch.setattr(typer.testing, "_get_command", lambda app: root)
        out = {}
        for path, _ in _walk(root):
            result = runner.invoke(cli_main.app, [*path, "--help"], terminal_width=100)
            out[path] = (result.exit_code, result.stdout_bytes)
        return out

    guarded = _helps()
    _unguarded(monkeypatch)
    plain = _helps()

    assert len(guarded) > 400
    assert guarded.keys() == plain.keys()
    assert [path for path in guarded if guarded[path] != plain[path]] == []
    assert {code for code, _ in guarded.values()} == {0}


def test_signatures_are_the_same_with_and_without_the_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    guarded = _tree()
    _unguarded(monkeypatch)
    plain = _tree()

    changed = [
        path
        for path, command in guarded.items()
        if command.callback is not None
        and inspect.signature(command.callback) != inspect.signature(plain[path].callback)
    ]
    assert changed == []
    assert sum(getattr(c.callback, GUARDED, False) for c in guarded.values()) > 50
    assert not any(getattr(c.callback, GUARDED, False) for c in plain.values())


@pytest.mark.parametrize(
    "args",
    [
        ["export-aibom", "no-such-capsule"],
        ["export-rocrate", "no-such-capsule", "--output", "out.zip"],
        ["lineage", "export-prov", "no-such-capsule", "-o", "-"],
        ["pricing", "add", "m", "--input", "1", "--output", "2", "--unit", "per_bad"],
        ["export-aibom"],
    ],
    ids=" ".join,
)
def test_exit_code_and_output_are_the_same_with_and_without_the_guard(
    args: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    guarded = runner.invoke(cli_main.app, args, terminal_width=200)
    _unguarded(monkeypatch)
    plain = runner.invoke(cli_main.app, args, terminal_width=200)

    assert (guarded.exit_code, guarded.output) == (plain.exit_code, plain.output)


# ── 2. it acts only on an existing covered file ──────────────────────────────


def _sealed_capsule(tmp_path: Path) -> Path:
    """A capsule whose seal cannot be read: every file in it counts as covered."""
    capsule = tmp_path / "capsule"
    (capsule / ".seal").mkdir(parents=True)
    (capsule / ".seal" / "manifest.dsse").write_text("not an envelope")
    (capsule / "capsule.yaml").write_text("run_id: x\n")
    (capsule / "-").write_text("a file named like stdout")
    return capsule


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
        for p in sorted(root.rglob("*"))
    }


def test_it_looks_only_at_an_existing_file_and_writes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _sealed_capsule(tmp_path)
    monkeypatch.chdir(capsule)

    def _no_network(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the guard opened a socket")

    monkeypatch.setattr(socket, "socket", _no_network)
    before = _snapshot(tmp_path)

    for value in (
        None, "", "-", 1.5, True, "new.json", capsule / "new.json", capsule,
        tmp_path / "gone" / "x", "x" * 5000, ["new.json", "-"],
    ):
        refuse_sealed_output(value)
    with pytest.raises(typer.BadParameter, match="Nothing was written"):
        refuse_sealed_output("capsule.yaml")
    with pytest.raises(typer.BadParameter):
        refuse_sealed_output(["new.json", capsule / "capsule.yaml"])

    assert _snapshot(tmp_path) == before


def test_a_link_to_a_covered_file_is_refused(tmp_path: Path) -> None:
    """A plain write follows the link, so the guard does too."""
    capsule = _sealed_capsule(tmp_path)
    (tmp_path / "out.json").symlink_to(capsule / "capsule.yaml")

    with pytest.raises(typer.BadParameter):
        refuse_sealed_output(tmp_path / "out.json")


@pytest.mark.parametrize(
    ("args", "checks"),
    [
        (["export-aibom", "{capsule}", "--output", "{outside}"], 1),
        (["export-aibom", "{capsule}", "--output", "{missing}"], 0),
        (["export-aibom", "{capsule}", "--output", "-"], 0),
        (["export-aibom", "{capsule}"], 0),  # the default file does not exist yet
    ],
    ids=["existing", "missing", "stdout-name", "default"],
)
def test_one_check_per_call(
    args: list[str], checks: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: x\n")
    (tmp_path / "outside.json").write_text("{}")
    values = {
        "capsule": capsule,
        "outside": tmp_path / "outside.json",
        "missing": tmp_path / "missing.json",
    }
    seen: list[Path] = []
    real = _sealed_output.sealed_capsule_protecting

    def _count(path: Path) -> Path | None:
        seen.append(path)
        return real(path)

    monkeypatch.setattr(_sealed_output, "sealed_capsule_protecting", _count)

    runner.invoke(cli_main.app, [a.format(**values) for a in args])

    assert len(seen) == checks, seen


def test_the_default_output_is_checked_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: x\n")
    (capsule / "aibom.json").write_text("{}")
    seen: list[Path] = []
    monkeypatch.setattr(_sealed_output, "is_sealed", lambda p: bool(seen.append(p)))

    runner.invoke(cli_main.app, ["export-aibom", str(capsule)])

    assert seen == [capsule]


# ── 3. every output-like parameter is decided ────────────────────────────────

_OUTPUT_NAME = re.compile(
    r"(^|[-_])(out|output|outputs|dest|destination|save|export|emit|write|report|html|"
    r"sarif|junit|badge|snapshot|to|catalog)($|[-_])"
)
_OUTPUT_HELP = re.compile(
    r"\b(write|writes|written|writing|output(?! format)|destination|save|saved|append(?:s|ed)? to)\b",
    re.IGNORECASE,
)

#: Output-like by name or help text, not guarded by option name, and why.
_EXCLUDED: dict[str, tuple[str, ...]] = {
    "names something the command reads": (
        "export-evidence --pq-key",
        "restore --signer-key",
        "export-model-independence --policy-db",
        "replay capsule",
        "doctor --advisory-snapshot",
        "toolschema track --to-schema",
        "export-compliance iso42001 --catalog",
        "view save --query-file",
        "consent verify-attestation --attestation",
        "retention plan --capsule-dir",
        "retention status --capsule-dir",
        "retention explain --capsule-dir",
        "audit map --data-dir",
        "audit report --data-dir",
        "audit verify report_path",
        "audit bundle --data-dir",
        "audit coverage --data-dir",
        "classify from-capsule --data-dir",
        "cost estimate --pricing-catalog",
        "pricing list --pricing-catalog",
        "pricing show --pricing-catalog",
        "pii status --capsule-dir",
        "drift detect document",
        "evidence completeness --key",
        "evidence bind --key",
        "evidence bind-custody --key",
    ),
    "a value, not a path (a name, version, date, id, format or hash)": (
        "rollback --to",
        "diff --output-format",
        "trend --view",
        "migrate-format --to",
        "drift collect --emit",
        "provenance bind --output-hash",
        "promote direct --to",
        "promote propose --to",
        "prompt diff --output-format",
        "prompt promote --to",
        "label propose-move --to",
        "session add session_id",
        "session replay --to",
        "export-examiner bagit --contact-email",
        "euaiact export --to",
        "comment add --reply-to",
        "asset diff --output-format",
        "server usage export --to",
        "preservation reseal record --to-alg",
        "kg attack-path --to",
        "diff --group-by",
        "assure-baseline pin --criterion",
        "prompt diff --unified",
        "asset diff --unified",
    ),
    "a directory: the command names the files it creates there": (
        "serve --capsule-dir",
    ),
    "works on capsules in place under its own seal rule, not an output": (
        "migrate-schema --capsule-dir",
        "retention apply --capsule-dir",
        "pii erase --capsule-dir",
    ),
    "the command itself refuses a covered file": (
        "pricing add --catalog",
    ),
}

#: Other path parameters: what the command reads, or a store or directory it
#: manages. A new name here has to be decided: an output file the user names
#: belongs in ``OUTPUT_FLAGS`` instead.
_OTHER_PATHS = frozenset(
    """
    --also-capsule --approval --attestation --audit-log --baseline --bundle --bundle-dir --bundle-key --ca-bundle --candidate
    --capsule --capsule-dir --capsule-root --capsules --capsules-dir --card --cert --chain
    --current-bundles --previous-bundles
    --check-redaction --root-pubkey --config --corpus --cost-db --crl-dir --data-dir --dataset --db
    --db-path --delegation --env --exclusions --experiments-dir --facet --facts --fields
    --file --findings --from-capsule --from-db --from-schema --home --input --intervention-file --key
    --otlp
    --key-path --ledger-pubkey --lineage-db --log --manifest --map --masking-config --migrated-artifact
    --pq-public-key
    --new-schema --objects --ocs-data-dir --path --pin --policy --policy-ref --population --pubkey
    --public-key --query-file --randomization --registry --replay --replay-dir
    --replay-pubkey --root --rotate-from --run --runs-dir --schema --scores-file --seal-config
    --server-config --session-dir --signals --sla --source --spec --spool-dir --target
    --tls-cert --tls-key --trusted-key --tsa-ca-bundle --views-dir --wal-db --window
    --worm-db --worm-receipts --workloads --audit
    baseline_path block_file bom_file bundle candidate_path capsule capsule_dir capsule_path
    card_file case_file chain delegation document envelope evidence log manifest parquet
    index path set_path source spec_file statement target totals vectors_dir verification
    """.split()
)


def _params() -> Iterator[tuple[str, Any, str, str]]:
    """``(command, param, annotation, help)`` for every value-taking parameter."""
    for path, command in _tree().items():
        if command.callback is None:
            continue
        signature = inspect.signature(command.callback).parameters
        for param in command.params:
            if getattr(param, "is_flag", False):
                continue
            annotation = signature.get(param.name)
            yield (
                " ".join(path),
                param,
                str(annotation.annotation) if annotation else "",
                " ".join((getattr(param, "help", "") or "").split()),
            )


def _output_like(param: Any, help_text: str) -> bool:
    return bool(_OUTPUT_NAME.search(_flag(param).lstrip("-")) or _OUTPUT_HELP.search(help_text))


def _covered(command: str, param: Any) -> bool:
    by_command = _sealed_output.COMMAND_FILES | _sealed_output.COMMAND_DIRECTORIES
    return param.param_type_name == "option" and (
        bool(GUARDED_FLAGS.intersection(param.opts))
        or any((command, o) in by_command for o in param.opts)
    )


def test_every_output_like_parameter_is_guarded_or_excluded_with_a_reason() -> None:
    excluded = {entry for entries in _EXCLUDED.values() for entry in entries}
    found = {
        f"{command} {_flag(param)}"
        for command, param, _, help_text in _params()
        if not _covered(command, param) and _output_like(param, help_text)
    }

    assert sorted(found - excluded) == [], "guard it, or list it in _EXCLUDED with a reason"
    assert sorted(excluded - found) == [], "no longer exists: remove it from _EXCLUDED"


def test_every_other_path_parameter_has_a_known_name() -> None:
    unknown = sorted(
        f"{command} {_flag(param)}"
        for command, param, annotation, help_text in _params()
        if "Path" in annotation
        and not _covered(command, param)
        and not _output_like(param, help_text)
        and _flag(param) not in _OTHER_PATHS
    )
    assert unknown == [], "guard it (OUTPUT_FLAGS), or add the name to _OTHER_PATHS"


def test_every_guarded_parameter_is_on_a_guarded_command() -> None:
    tree = _tree()
    covered = {command for command, param, _, _ in _params() if _covered(command, param)}
    assert len(covered) > 50
    missing = [c for c in sorted(covered) if not getattr(tree[tuple(c.split())].callback,
                                                       GUARDED, False)]
    assert missing == []


# ── 4. database and directory parameters are decided ─────────────────────────

_STORE_OR_DIRECTORY_NAME = re.compile(r"(^|[-_])(db|database|dir|dirs|home|root|path|folder)$")

#: Named like a database or directory, not guarded by option name, and why.
_UNGUARDED_STORES: dict[str, tuple[str, ...]] = {
    "capsules, or a store of capsules, that the command reads or adds new ones to; "
    "a command that changes one has its own seal rule": (
        "--capsule-dir", "--capsules-dir", "--capsule-root", "--root", "capsule_dir",
        "capsule_path",
    ),
    "a hash, not a path": ("--old-root",),
    "only read": (
        "--bundle-dir", "--data-dir", "--policy-db", "--crl-dir", "--ocs-data-dir", "--spool-dir",
        "--from-db",
        "path", "set_path", "baseline_path", "candidate_path", "report_path", "vectors_dir",
    ),
}


def test_every_database_and_directory_parameter_is_guarded_or_excluded() -> None:
    listed = {name for names in _UNGUARDED_STORES.values() for name in names}
    found = {
        _flag(param)
        for command, param, annotation, _ in _params()
        if not _covered(command, param)
        and ("Path" in annotation or "str" in annotation)
        and _STORE_OR_DIRECTORY_NAME.search(_flag(param).lstrip("-"))
    }

    assert sorted(found - listed) == [], "guard it, or list it in _UNGUARDED_STORES"
    assert sorted(listed - found) == [], "no longer exists: remove it"


# ── 5. library functions that write into a capsule are decided ───────────────

_WRITERS = frozenset(
    {"replace_capsule_file", "open_capsule_file_for_write", "open_capsule_member_for_write"}
)

#: Every function that writes through the capsule write helpers, and why it
#: cannot replace a file a seal covers.
_CAPSULE_WRITERS: dict[str, tuple[str, ...]] = {
    "checks the seal before it writes": (
        "capsule/comments.py:append_comment",
        "capture/schema_validation.py:write_back_verdicts",
        "compliance/export/aibom.py:export_json",
        "cli/eval_interop.py:import_inspect_cmd",
        "energy/_attribution.py:write_receipts",
        "eval/dataset_provenance.py:write_facet",
        "eval/scores.py:append_score",
        "eval/scores.py:write_scores",
        "evidence/c2pa_exporter.py:export",
        "lineage/_writer.py:write",
        "registry/service.py:record_asset_consumption",
        "replay/_result.py:write_replay_result",
    ),
    "part of recording a run, before the capsule is sealed": (
        # finalize_capsule runs it after the residual scan and before the seal.
        "capture/_output_tail.py:_remove_tail",
        "capture/capsule.py:_write_line",
        "capture/capsule.py:write_bytes",
        "capture/event_recorder.py:_append",
        "capture/event_recorder.py:finalize_health",
        "capture/file_effects.py:_write_handoff",
        "capture/media.py:_store_blob",
        # settle_masked_media runs it for finalize_capsule before the seal, and for
        # the recovery of a killed run, which is never sealed.
        "capture/media.py:reconcile_masked_media",
        "capture/orchestrator.py:_emit_otel_genai_spans",
        "capture/orchestrator.py:_mark_content_provenance",
        # The scanner's direct write; a redaction holds its writes instead (below).
        "capture/secrets.py:_replace",
        "capture/workload_health.py:_write_handoff",
        "capture/workload_hooks.py:report_active_hooks",
        "energy/_sampler.py:_flush_locked",
        "masking/_pipeline.py:_mask_large_text",
        "masking/_pipeline.py:_rewrite",
        "pii/capture_stage.py:_large_text",
        "pii/capture_stage.py:_write_manifest",
        "pii/capture_stage.py:_run_held",
        "pii/capture_stage.py:_rewrite",
        "runners/_slurm_energy.py:_append_receipt",
    ),
    "writes the seal, or follows the seal's own rules (unseal, redact, anchor)": (
        "capsule/_unseal.py:_move_digests",
        "capsule/_unseal.py:_write_record",
        "capture/finalize.py:_write_seal_files",
        "cli/redact.py:_write_proof",
        # The held writes of a redaction: its caller refuses a sealed capsule first.
        "capture/_redaction_limit.py:commit",
        # only inside recorded_rewrite, at the .v0.bak names no seal lists
        "cli/migrate_schema.py:_back_up",
        "trust/ledger/_anchor.py:append_attestation_line",
        # anchor_capsule refuses a sealed file before it calls these two.
        "trust/ledger/_chain.py:write_chain",
        "trust/ledger/_checkpoint.py:write_checkpoint",
    ),
    "writes into the new capsule it has just created": (
        "capsule_migration/_converter.py:_write_migration_edge",
        "eval/inspect_eval_log.py:_import_archive",
    ),
    "appends to the score store under the data directory, at names no seal lists": (
        "eval/score_store.py:append",
    ),
    "the helper itself": ("_capsule_fs.py:open_capsule_member_for_write",),
}


def _capsule_writer_functions() -> set[str]:
    source = Path(_sealed_output.__file__).parents[1]
    found: set[str] = set()

    def _visit(node: ast.AST, module: str, name: str) -> None:
        for child in ast.iter_child_nodes(node):
            inner = name
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                inner = child.name
            if isinstance(child, ast.Call):
                called = getattr(child.func, "attr", getattr(child.func, "id", ""))
                if called in _WRITERS:
                    found.add(f"{module}:{name}")
            _visit(child, module, inner)

    for file in source.rglob("*.py"):
        _visit(ast.parse(file.read_text()), file.relative_to(source).as_posix(), "<module>")
    return found


def test_every_function_that_writes_into_a_capsule_is_decided() -> None:
    listed = {entry for entries in _CAPSULE_WRITERS.values() for entry in entries}
    found = _capsule_writer_functions()

    assert sorted(found - listed) == [], "check the seal, or list it with a reason"
    assert sorted(listed - found) == [], "no longer writes: remove it"
