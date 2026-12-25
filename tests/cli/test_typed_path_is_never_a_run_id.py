"""``./<id>`` and ``<id>/`` are paths, in every command that also takes a run id.

When the named directory does not exist, a command that joins what was typed to the capsule
store reads, signs or exports the store's copy instead: ``store / "./<id>"`` is the store's
``<id>``. An archive that failed to unpack then passes a check, or a signed export holds
another capsule than the one named, both with exit 0.

The commands are found by walking the CLI's own tree, so a new one fails
``test_every_capsule_parameter_is_listed`` until it is added here.
"""

from __future__ import annotations

import builtins
import gc
import inspect
import io
import json
import os
import re
import shlex
import shutil
import sys
import typing
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from typer.main import get_command
from typer.testing import CliRunner

from novafabric._safe_path import capsule_ref_path
from novafabric.cli.main import app

runner = CliRunner()

_KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"

_NAME = re.compile(r"^(capsule|run)(_?(ref|id|dir|path))?s?$|^ref_[ab]$")
_HELP = re.compile(r"capsule[- ](dir|path|id)|run[-_ ]?id|capsule, or|capsule director", re.I)

#: "command: parameter" -> the arguments that make the command open the capsule. ``{}`` is the
#: reference; an upper-case word is a file or directory of the ``place`` fixture.
LOOKUPS = {
    # Commands that write, sign, export or delete come first.
    "capsule delete: capsule_id": "{} --registry default --force",
    "export-blob: capsule": "--capsule {} --dest OUT",
    "evidence attest-replay: capsule": "{} --key KEY",
    "evidence bind-custody: capsule": "{}",
    "evidence bind: capsule": "{} --profile soc2-type2",
    "ingest-capsule: run_id": "{}",
    "session add: capsule": "SESSION {}",
    "suggest-register: capsule_ref": "{} --draft-only",
    "export-examiner pccp: baseline": (
        "--baseline {} --proposed OTHER_ID --output OUT --data-dir STORE"
    ),
    "export-examiner pccp: proposed": (
        "--baseline OTHER_ID --proposed {} --output OUT --data-dir STORE"
    ),
    "seal propose: capsule_id": (
        "{} --justification 'reviewed for the test suite' --key SIGNER --cert CERT"
    ),
    "seal bypass: capsule_id": f"{{}} --reason {'x' * 60} --key SIGNER --cert CERT",
    "consent record: capsule": "--capsule {} --subject alice --purpose care --scope notes",
    "consent withdraw: capsule": "--capsule {} --consent-id c1",
    "consent attest: capsule": "--capsule {} --key KEY",
    "export-rocrate-science: capsule": "--capsule {} --out OUT",
    "export-adverse-action: run_id": "--run-id {}",
    "export-cat: run_id": "--run-id {}",
    "migrate-format: capsule": (
        "--capsule {} --to run-capsule@0.3.0 --tool SHA --migrated-artifact JSON"
    ),
    "preservation reseal record: capsule": (
        "--capsule {} --to-alg ML-DSA-65 --upgrade-ref SHA --renewal-timestamp-ref SHA"
        " --original-sig-preserved"
    ),
    "preservation ltv append: capsule": (
        "--capsule {} --type timestamp_renewal --new-timestamp-ref SHA --new-hash-alg sha384"
        " --renewed-before 2030-01-01T00:00:00Z"
    ),
    "science receipt build: capsule": "--capsule {}",
    "insurance liability show: capsule": "--capsule {}",
    "insurance sla verify: capsule": "--capsule {} --sla JSON --observed 1",
    "insurance coverage check: capsule": (
        "--capsule {} --exclusions JSON --facts JSON --event-kind x"
    ),
    # Commands that only read.
    "audit map: capsule_id": "--capsule {}",
    "classify from-capsule: capsule_id": "{}",
    "consent show: capsule": "--capsule {}",
    "consent verify: capsule": "--capsule {}",
    "consent verify-attestation: capsule": "--capsule {} --attestation JSON --public-key PUB",
    "cost rollup: attribution": "JSON {}",
    "diagnose: run_id": "{}",
    "diff: ref_a": "{} OTHER",
    "diff: ref_b": "OTHER {}",
    "embodied odd show: capsule": "--capsule {}",
    "embodied sim2real show: capsule": "--capsule {}",
    "embodied sim2real verify: capsule": "--capsule {}",
    "embodied teleop list: capsule": "--capsule {}",
    "embodied timing show: capsule": "--capsule {}",
    "embodied trajectory verify: capsule": "--capsule {}",
    "evidence check-admissibility: capsule": "CUSTODY --capsule {}",
    "evidence completeness: capsule": "{}",
    "hitl acted-as: capsule": "--capsule {} --turn t1",
    "hitl context show: capsule": "--capsule {} --turn t1",
    "hitl context verify: capsule": "--capsule {}",
    "hitl handoff list: capsule": "--capsule {}",
    "hitl override list: capsule": "--capsule {}",
    "hitl rationale show: capsule": "--capsule {} --turn t1",
    "hitl thread show: capsule": "--capsule {}",
    "insurance insurability: capsule": "--capsule {} --map JSON",
    "kg attack-path: capsule_dir": "{} --from run:a --to dataset:b",
    "kg blast-radius: capsule_dir": "{} --entity run:a",
    "kg detect: baseline": "OTHER --baseline {}",
    "kg detect: capsule_dir": "{}",
    "memstore access ledger: capsule": "--capsule {} --store s",
    "memstore derive: capsule": "--capsule {} --store s --entry e --run r",
    "memstore provenance: capsule": "--capsule {} --store s --entry e",
    "model chain show: capsule": "--capsule {}",
    "model chain verify: capsule": "--capsule {}",
    "pii status: capsule": "{}",
    "preservation ltv verify: capsule": "--capsule {}",
    "preservation reseal verify: capsule": "--capsule {}",
    "replay: capsule": "{} --dry-run",
    "safety control show: capsule": "--capsule {}",
    "safety signal list: capsule": "--capsule {}",
    "safety tripwire list: capsule": "--capsule {}",
    "science instrument show: capsule": "--capsule {}",
    "science lab show: capsule": "--capsule {}",
    "science lab verify: capsule": "--capsule {}",
    "science receipt verify: capsule": "--capsule {}",
    "settlement chain: capsule": "--capsule {}",
    "trust-path show: capsule": "--capsule {}",
    "trust-path verify: capsule": "--capsule {} --anchor org=PUB",
    "validate: spec_file": "{}",
    "verify: capsule_dir": "{}",
}

#: Commands that key the maker-checker bundle store by run id, and say so for a path.
BUNDLE_KEYS = {
    "export-model-independence: capsule_ids": "--model m --capsule-id {}",
    "seal approve: capsule_id": f"{'b' * 32} --capsule-id {{}} --key SIGNER --cert CERT",
    "seal verify: capsule_id": "{}",
}

#: The reason -> the parameters it covers.
NOT_LOOKED_UP = {
    "takes a path only: a plain run id is not looked up either": [
        "comment add: subject",
        "comment list: subject",
        "comment thread: subject",
        "ledger anchor: capsule",
        "ledger status: capsule",
        "ledger verify: capsule",
        "safety-case build: capsule",
        "safety-case verify: capsule",
    ],
    "compared with each id of a store scan, or with the capsule another option names": [
        "assure-baseline pin: run_id",
        "assure-baseline verify: run_id",
        "drift collect: baseline_run",
        "drift collect: run",
        "export-compliance iso42001: capsule_id",
        "export-examiner bagit: capsule_id",
        "retention explain: capsule_id",
        "run show: run_id",
        "run validate-distributed: parent_run_id",
    ],
    "refuses anything but a plain name before the store is read": ["diagnose: reply_from"],
    "a KIND=REF text; a run id in it names a run inside the given bundle": [
        "incident handover: cause_evidence",
    ],
    "names a stored Sigstore bundle": ["seal sign: capsule_id", "verify: capsule_id"],
    "a node name in the lineage database": [
        "lineage blast-radius: ref",
        "lineage provenance: ref",
        "lineage replay-chain: run_id",
        "lineage root-cause: run_id",
        "run lineage: run_id",
    ],
    "text that is recorded or printed": [
        "annotate queue create: select",
        "erasure request: run_id",
        "eval score add: run_id",
        "evidence sample-index: select",
        "incident open: run_ids",
        "memstore derive: run",
        "merkle-tree: capsule_id",
        "provenance bind: producing_run_id",
        "redaction-xray: capsule_id",
        "score submit: run_id",
        "storage inspect: run_id",
        "trust-radar: capsule_id",
    ],
    "names something other than a capsule": [
        "asset diff: ref_a",
        "asset diff: ref_b",
        "diff: environment",
        "diff: group_by",
        "drift collect: window",
        "export: output",
        "prompt diff: ref_a",
        "prompt diff: ref_b",
    ],
}


def _commands(command: Any, path: tuple[str, ...] = ()) -> Iterator[tuple[str, Any]]:
    subcommands = getattr(command, "commands", None)
    if subcommands is None:
        yield " ".join(path), command
    for name, child in (subcommands or {}).items():
        yield from _commands(child, (*path, name))


def _capsule_parameters() -> set[str]:
    """Each parameter whose name or help speaks of a capsule or run id and that is text.

    One declared as a ``Path`` is left out: it is opened as given, and the resolver never
    takes a ``Path`` for a run id.
    """
    found = set()
    for name, command in _commands(get_command(app)):
        types = typing.get_type_hints(inspect.unwrap(command.callback))
        for param in command.params:
            declared = str(types.get(param.name))
            text = "str" in declared and "Path" not in declared
            described = _HELP.search(getattr(param, "help", None) or "")
            if text and (_NAME.match(param.name) or described):
                found.add(f"{name}: {param.name}")
    return found


def test_every_capsule_parameter_is_listed() -> None:
    listed = [*LOOKUPS, *BUNDLE_KEYS, *(name for names in NOT_LOOKED_UP.values() for name in names)]
    assert len(listed) == len(set(listed))
    found = _capsule_parameters()
    assert found - set(listed) == set(), "add each to LOOKUPS, or to NOT_LOOKED_UP with the reason"
    assert set(listed) - found == set(), "gone from the CLI, or no longer described as a capsule"


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A home with two unsealed capsules, a session and a promotion policy."""
    home = tmp_path_factory.mktemp("typed-path") / "home"
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("NOVAFABRIC_HOME", str(home))
        patch.chdir(home.parent)
        for text in ("one", "two"):
            result = runner.invoke(app, ["capture", sys.executable, "-c", f"print({text!r})"])
            assert result.exit_code == 0, result.output
        result = runner.invoke(app, ["session", "new"])
        assert result.exit_code == 0, result.output
        (home / "session-id").write_text(result.stdout.split()[0])
        policy = "--proposer-subjects proposer --approver-subjects approver".split()
        signer = ["--key", str(_KEYS / "admin.pem"), "--cert", str(_KEYS / "admin_cert.pem")]
        result = runner.invoke(app, ["policy", "sign", *signer, *policy])
        assert result.exit_code == 0, result.output
    # A connection still waiting for the collector would delete its -wal file while a test copies.
    gc.collect()
    return home


@pytest.fixture
def place(template: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """What the upper-case words of the tables stand for, seen from an empty directory."""
    home, here = tmp_path / "home", tmp_path / "here"
    shutil.copytree(template, home)
    here.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(here)
    store = home / "capsules"
    run_id, other_id = sorted(p.parent.name for p in store.glob("*/capsule.yaml"))
    other = tmp_path / "other"
    shutil.copytree(store / other_id, other)
    key = ed25519.Ed25519PrivateKey.generate()
    private, public = tmp_path / "key.pem", tmp_path / "pub.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    private.chmod(0o600)
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    (tmp_path / "empty.json").write_text("{}")
    return {
        "ID": run_id,
        "STORE": str(store),
        "OTHER_ID": other_id,
        "OTHER": str(other),
        "OUT": str(tmp_path / "out"),
        "KEY": str(private),
        "PUB": str(public),
        "SIGNER": str(_KEYS / "proposer.pem"),
        "CERT": str(_KEYS / "proposer_cert.pem"),
        "JSON": str(tmp_path / "empty.json"),
        "CUSTODY": str(tmp_path / "custody.json"),
        "SHA": "sha256:" + "a" * 64,
        "SESSION": (home / "session-id").read_text(),
    }


def _argv(row: str, arguments: str, typed: str, place: dict[str, str]) -> list[str]:
    words = shlex.split(arguments)
    if "CUSTODY" in words:
        result = runner.invoke(app, ["evidence", "bind-custody", place["OTHER"]])
        assert result.exit_code == 0, result.output
        Path(place["CUSTODY"]).write_text(result.stdout)
    filled = [typed if word == "{}" else place.get(word, word) for word in words]
    return [
        *row.split(":")[0].split(),
        *(word.replace("org=PUB", f"org={place['PUB']}") for word in filled),
    ]


def _opened(monkeypatch: pytest.MonkeyPatch, capsule: Path) -> list[str]:
    """Collects every path of *capsule* that is opened or listed from now on."""
    seen: list[str] = []
    root = os.path.realpath(capsule)

    def recording(function: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, os.PathLike)):
                real = os.path.realpath(path)
                if real == root or str(real).startswith(root + os.sep):
                    seen.append(str(real))
            return function(path, *args, **kwargs)

        return call

    opener = recording(io.open)
    monkeypatch.setattr(io, "open", opener)
    monkeypatch.setattr(builtins, "open", opener)
    for name in ("open", "scandir", "listdir"):
        monkeypatch.setattr(os, name, recording(getattr(os, name)))
    return seen


@pytest.mark.parametrize("typed", ["./{}", "{}/", "{}"])
@pytest.mark.parametrize("row", LOOKUPS)
def test_only_a_plain_run_id_reaches_the_store(
    place: dict[str, str], monkeypatch: pytest.MonkeyPatch, row: str, typed: str
) -> None:
    capsule = Path(place["STORE"]) / place["ID"]
    argv = _argv(row, LOOKUPS[row], typed.format(place["ID"]), place)
    seen = _opened(monkeypatch, capsule)

    result = runner.invoke(app, argv)

    if typed == "{}":  # the row does reach the capsule, so the two others prove something
        assert seen or not capsule.exists(), result.output
        return
    assert seen == []
    assert capsule.is_dir()
    assert result.exit_code != 0, result.output
    assert isinstance(result.exception, SystemExit), result.exception


@pytest.mark.parametrize("typed", ["./{}", "{}/"])
@pytest.mark.parametrize("row", BUNDLE_KEYS)
def test_a_bundle_key_is_never_a_path(place: dict[str, str], row: str, typed: str) -> None:
    refused = runner.invoke(
        app, _argv(row, BUNDLE_KEYS[row], typed.format(place["ID"]), place)
    )
    assert refused.exit_code != 0
    assert "must be a run id, not a path" in " ".join(refused.output.split())
    plain = runner.invoke(app, _argv(row, BUNDLE_KEYS[row], place["ID"], place))
    assert "not a path" not in plain.output


def test_a_directory_that_is_here_is_the_one_that_is_used(place: dict[str, str]) -> None:
    """The index used to read the store's copy even when ``./<id>`` existed."""
    shutil.copytree(place["OTHER"], place["ID"])

    result = runner.invoke(app, ["ingest-capsule", f"./{place['ID']}"])

    assert result.exit_code == 0, result.output
    assert str(Path.cwd() / place["ID"]) in "".join(result.output.split("\n"))
    assert place["STORE"] not in "".join(result.output.split("\n"))


def test_a_path_object_is_never_a_run_id(place: dict[str, str]) -> None:
    from novafabric.cli._capsule_ref import CapsuleRefError, resolve_capsule_ref

    assert resolve_capsule_ref(place["ID"]) == Path(place["STORE"]) / place["ID"]
    with pytest.raises(CapsuleRefError):
        resolve_capsule_ref(Path(place["ID"]))  # type: ignore[arg-type]


def test_capsule_ref_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    store = tmp_path / "store"
    assert capsule_ref_path("run", store) == store / "run"
    for typed in ("./run", "run/", "a/run", ".", "..", "", str(tmp_path / "run")):
        assert store not in [capsule_ref_path(typed, store), *capsule_ref_path(typed, store).parents]
    (tmp_path / "run").mkdir()
    assert capsule_ref_path("run", store) == Path("run")


@pytest.mark.parametrize(
    "argv",
    [
        ("diagnose", "{}", "--output", "json"),
        ("consent", "show", "--capsule", "{}", "--json"),
        ("consent", "verify", "--capsule", "{}", "--json"),
        ("insurance", "liability", "show", "--capsule", "{}", "--json"),
    ],
    ids=lambda argv: " ".join(argv[:2]),
)
def test_the_json_report_names_the_copy_that_was_read(
    place: dict[str, str], argv: tuple[str, ...]
) -> None:
    result = runner.invoke(app, [a.format(place["ID"]) for a in argv])
    capsule = Path(place["STORE"]) / place["ID"]
    assert json.loads(result.stdout)["capsule_path"] == os.path.realpath(capsule)
