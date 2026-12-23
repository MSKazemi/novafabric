"""Post-seal derived files can be carried in an Evidence Bundle, opt-in.

``nova export-evidence --include-derived`` carries three allowlisted files added after
sealing, under ``derived/``. They stay listed as not covered by the seal, are named by
``bundle_path`` in the signed run statement, and are refused when a secret scan finds
anything. The default export is unchanged: the file is listed and left out.
"""

from __future__ import annotations

import base64
import json
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule
from assurance_challenge import corpus
from typer.testing import CliRunner

from novafabric.capture.secrets import scan_text_rule_ids
from novafabric.cli.main import app
from novafabric.evidence.bundle_verify import verify_bundle_archive
from novafabric.evidence.signing import generate_keypair

runner = CliRunner()
CARRIED = "c2pa-manifest.json"
NOT_CARRIED = "notes.txt"
SECRET = "AKIA" + "IOSFODNN7EXAMPLE"  # the AWS documentation example key id
REASON = "added after sealing; carried, not covered by the seal"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)
    seal_home(tmp_path / "home", monkeypatch)


def _capsule(tmp_path: Path, added: dict[str, str]) -> tuple[Path, Path]:
    capsule = sealed_capsule(tmp_path / "run")
    for name, text in added.items():
        (capsule / name).write_text(text, encoding="utf-8")
    priv, _pub = generate_keypair(tmp_path / "keys")
    return capsule, priv


def _export(capsule: Path, key: Path, out: Path, *extra: str) -> int:
    done = runner.invoke(
        app, ["export-evidence", str(capsule), "--key", str(key), "--output", str(out), *extra]
    )
    return done.exit_code


def _run_statement(zf: zipfile.ZipFile) -> dict:
    for name in zf.namelist():
        if name.startswith("attestations/") and name.endswith("run.intoto.json"):
            envelope = json.loads(zf.read(name))
            return json.loads(base64.b64decode(envelope["payload"]))["predicate"]
    raise AssertionError("no run statement in the bundle")


def _excluded(zf: zipfile.ZipFile) -> list[dict]:
    return _run_statement(zf).get("not_covered_by_seal", [])


def test_the_default_export_still_leaves_the_added_file_out(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_text("{}", encoding="utf-8")
    out = tmp_path / "default.zip"

    assert _export(capsule, key, out) == 0
    with zipfile.ZipFile(out) as zf:
        assert not [n for n in zf.namelist() if n.startswith("derived/")]
        [item] = _excluded(zf)
        assert item["path"] == CARRIED
        assert "bundle_path" not in item
        assert verify_bundle_archive(zf).ok


def test_the_flag_carries_an_allowlisted_added_file_under_derived(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    payload = '{"claim_generator": "test"}'
    (capsule / CARRIED).write_text(payload, encoding="utf-8")
    out = tmp_path / "carried.zip"

    assert _export(capsule, key, out, "--include-derived") == 0
    with zipfile.ZipFile(out) as zf:
        assert zf.read(f"derived/{CARRIED}") == payload.encode()
        assert not [n for n in zf.namelist() if n.startswith("run-capsule/") and CARRIED in n]
        [item] = _excluded(zf)
        assert item["bundle_path"] == f"derived/{CARRIED}"
        assert item["reason"] == REASON
        result = verify_bundle_archive(zf)
    assert result.ok, result.problems()
    assert any("carried, not covered by the seal" in note for note in result.signatures.seal_notes)


def test_a_file_outside_the_allowlist_stays_out_even_with_the_flag(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / NOT_CARRIED).write_text("a note", encoding="utf-8")
    out = tmp_path / "notes.zip"

    assert _export(capsule, key, out, "--include-derived") == 0
    with zipfile.ZipFile(out) as zf:
        assert not [n for n in zf.namelist() if NOT_CARRIED in n]
        [item] = _excluded(zf)
        assert item["path"] == NOT_CARRIED
        assert "bundle_path" not in item


def test_a_secret_in_a_carried_file_refuses_the_export(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_text(f'{{"key": "{SECRET}"}}', encoding="utf-8")
    out = tmp_path / "secret.zip"

    done = runner.invoke(
        app,
        ["export-evidence", str(capsule), "--key", str(key), "--output", str(out),
         "--include-derived"],
    )
    assert done.exit_code != 0
    assert "secret-scan finding" in done.output
    assert CARRIED in done.output
    assert not out.exists(), "a refused export writes no bundle"


def test_a_changed_carried_member_fails_verification(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_text('{"a": 1}', encoding="utf-8")
    out = tmp_path / "bundle.zip"
    assert _export(capsule, key, out, "--include-derived") == 0

    tampered = tmp_path / "tampered.zip"
    with zipfile.ZipFile(out) as src, zipfile.ZipFile(tampered, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == f"derived/{CARRIED}":
                data = b'{"a": 2}'
            dst.writestr(info.filename, data)
    with zipfile.ZipFile(tampered) as zf:
        assert not verify_bundle_archive(zf).ok


def test_a_derived_member_no_run_statement_names_fails(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_text("{}", encoding="utf-8")
    out = tmp_path / "bundle.zip"
    assert _export(capsule, key, out, "--include-derived") == 0

    extra = tmp_path / "extra.zip"
    with zipfile.ZipFile(out) as src, zipfile.ZipFile(extra, "w") as dst:
        for info in src.infolist():
            dst.writestr(info.filename, src.read(info.filename))
        dst.writestr("derived/unnamed.json", b"{}")
    with zipfile.ZipFile(extra) as zf:
        result = verify_bundle_archive(zf)
    assert not result.ok
    assert any("derived/unnamed.json" in p for p in result.problems())


def test_a_carried_claim_outside_derived_is_refused() -> None:
    from novafabric.evidence.bundle_verify import carried_claim_problems

    problems = carried_claim_problems(
        {"run-capsule/x.json": "sha256:00"}, names={"run-capsule/x.json"}, digest_of=lambda _n: "00"
    )
    assert problems and "derived/" in problems[0]


def _set_export(tmp_path: Path, out: Path) -> list[str]:
    """A two-run set bundle carrying each run's added file; the run ids, in order.

    The CLI carries files for one capsule only, so the builder's flag is set directly.
    """
    from novafabric.evidence.bundle import CapsuleSetBundleBuilder
    from novafabric.evidence.signing import LocalSigner

    run_ids = ["run-a", "run-b"]
    capsules = []
    for run_id in run_ids:
        content, manifest = corpus.files(), corpus.manifest()
        manifest["run_id"] = run_id
        capsule = tmp_path / run_id
        corpus.seal(capsule, corpus.write(capsule, content, manifest))
        (capsule / CARRIED).write_text(f'{{"run": "{run_id}"}}', encoding="utf-8")
        capsules.append(capsule)
    key, _pub = generate_keypair(tmp_path / "keys")
    builder = CapsuleSetBundleBuilder(capsules, LocalSigner(key), out)
    builder._include_derived = True
    builder.build()
    return run_ids


def _claim_under(monkeypatch: pytest.MonkeyPatch, other: Callable[[str], str]) -> None:
    """Make the builder sign and stage each carried file under ``other(prefix)``."""
    from novafabric.evidence.bundle import EvidenceBundleBuilder

    real = EvidenceBundleBuilder._exclude_uncovered

    def misplaced(self, copy, *, run, carry_root=None, bundle_prefix="derived/"):
        moved = other(bundle_prefix)
        # carry_root is <staging>/<bundle_prefix>: climb back to <staging>.
        staging = carry_root.parents[len(Path(bundle_prefix).parts) - 1]
        real(self, copy, run=run, carry_root=staging / moved, bundle_prefix=moved)

    monkeypatch.setattr(EvidenceBundleBuilder, "_exclude_uncovered", misplaced)


def test_a_set_bundle_carries_each_file_under_its_own_run(tmp_path: Path) -> None:
    out = tmp_path / "set.zip"
    run_ids = _set_export(tmp_path, out)

    with zipfile.ZipFile(out) as zf:
        for run_id in run_ids:
            assert f"derived/{run_id}/{CARRIED}" in zf.namelist()
        result = verify_bundle_archive(zf)
    assert result.ok, result.problems()


@pytest.mark.parametrize(
    "other",
    [
        pytest.param(lambda p: {"derived/run-a/": "derived/run-b-x/"}.get(p, p), id="unknown"),
        pytest.param(
            lambda p: {"derived/run-a/": "derived/run-b/", "derived/run-b/": "derived/run-a/"}[p],
            id="swapped",
        ),
        pytest.param(
            lambda p: "derived/" if p == "derived/run-a/" else p, id="no-run"
        ),
    ],
)
def test_a_signed_claim_under_another_runs_prefix_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other: Callable[[str], str]
) -> None:
    _claim_under(monkeypatch, other)
    out = tmp_path / "set.zip"
    _set_export(tmp_path, out)

    with zipfile.ZipFile(out) as zf:
        result = verify_bundle_archive(zf)
    assert not result.ok
    assert any("not under its own run" in p for p in result.problems()), result.problems()


def test_a_single_run_claim_under_a_run_prefix_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_text("{}", encoding="utf-8")
    _claim_under(monkeypatch, lambda p: p + "other-run/")
    out = tmp_path / "bundle.zip"
    assert _export(capsule, key, out, "--include-derived") == 0

    with zipfile.ZipFile(out) as zf:
        result = verify_bundle_archive(zf)
    assert not result.ok
    assert any("not under its own run" in p for p in result.problems()), result.problems()


# A fake token of the GitHub shape, assembled so no scanner reads it in this file.
TOKEN = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
ESCAPED = "\\u0067" + TOKEN[1:]  # the same token with its first letter as a JSON escape


def _invoke_export(capsule: Path, key: Path, out: Path, *extra: str):
    return runner.invoke(
        app, ["export-evidence", str(capsule), "--key", str(key), "--output", str(out), *extra]
    )


@pytest.mark.parametrize("kind", ["unsealed", "pre-digest", "covered-by-seal"])
def test_a_secret_is_refused_wherever_the_file_is_staged(tmp_path: Path, kind: str) -> None:
    content = f'{{"k": "{TOKEN}"}}'
    capsule = tmp_path / "run"
    if kind == "unsealed":
        corpus.write(capsule, corpus.files(), corpus.manifest())
    elif kind == "pre-digest":
        sealed_capsule(capsule, digests=False)
    else:
        sealed_capsule(capsule, {"aibom.json": content})
    (capsule / "aibom.json").write_text(content, encoding="utf-8")
    key, _pub = generate_keypair(tmp_path / "keys")
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code != 0, done.output
    assert "secret-scan finding" in done.output
    assert not out.exists()


def test_a_clean_derived_file_of_an_unsealed_capsule_still_exports(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    corpus.write(capsule, corpus.files(), corpus.manifest())
    (capsule / "aibom.json").write_text('{"a": [1, true, null, "x"]}', encoding="utf-8")
    key, _pub = generate_keypair(tmp_path / "keys")
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 0, done.output
    with zipfile.ZipFile(out) as zf:
        assert "run-capsule/aibom.json" in zf.namelist()


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(f'{{"k": "{TOKEN}"}}'.encode("utf-16"), id="utf-16-bom"),
        pytest.param(f'{{"k": "{TOKEN}"}}'.encode("utf-16-le"), id="utf-16-no-bom"),
        pytest.param(f'{{"k": "{ESCAPED}"}}'.encode(), id="escaped-value"),
        pytest.param(f'{{"{ESCAPED}": 1}}'.encode(), id="escaped-key"),
        pytest.param(f'[[{{"k": ["{ESCAPED}"]}}]]'.encode(), id="escaped-nested"),
        pytest.param(f'{{"k": "{ESCAPED}", "k": "x"}}'.encode(), id="escaped-repeated-key"),
        pytest.param(b"not json", id="not-json"),
        pytest.param(b'{"k": "\xff"}', id="not-utf-8"),
    ],
)
def test_a_carried_file_that_hides_text_from_the_scan_is_refused(
    tmp_path: Path, data: bytes
) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_bytes(data)
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 1, done.output
    assert CARRIED in done.output
    assert not out.exists()


def test_a_carried_file_is_not_also_listed_as_not_exported(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / CARRIED).write_text("{}", encoding="utf-8")
    (capsule / NOT_CARRIED).write_text("a note", encoding="utf-8")

    done = _invoke_export(capsule, key, tmp_path / "bundle.zip", "--include-derived")

    assert done.exit_code == 0, done.output
    left_out = [line for line in done.output.splitlines() if "not exported" in line]
    assert left_out and all(NOT_CARRIED in line for line in left_out), done.output
    assert not [line for line in left_out if CARRIED in line], done.output


def test_verify_json_reports_what_the_seal_does_not_cover(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    (capsule / NOT_CARRIED).write_text("a note", encoding="utf-8")
    out = tmp_path / "bundle.zip"
    assert _export(capsule, key, out) == 0

    done = runner.invoke(app, ["verify", "--json", str(out)])

    assert done.exit_code == 0, done.output
    notes = json.loads(done.stdout)["seal_notes"]
    assert any("not exported" in note and NOT_CARRIED in note for note in notes), notes


CARD = "system-card.intoto.json"


def _envelope(payload: str) -> str:
    return json.dumps(
        {"payloadType": "application/vnd.in-toto+json", "payload": payload, "signatures": []}
    )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _held(text: str) -> str:
    """A carried file holding *text* in one string."""
    return json.dumps({"k": text})


def _token_envelope() -> str:
    return _envelope(_b64(f'{{"k": "{TOKEN}"}}'.encode()))


def _json_in_a_string(value: object, times: int) -> str:
    for _ in range(times):
        value = json.dumps(value)
    return json.dumps({"k": value})


@pytest.mark.parametrize(
    ("name", "content", "said"),
    [
        pytest.param(
            CARD, _envelope(_b64(f'{{"k": "{TOKEN}"}}'.encode())), "secret-scan finding",
            id="token-in-payload",
        ),
        pytest.param(
            CARD, _envelope(_b64(f'{{"k": "{ESCAPED}"}}'.encode())), "secret-scan finding",
            id="escaped-token-in-payload",
        ),
        pytest.param(
            "aibom.json", _envelope(_b64(f'{{"k": "{TOKEN}"}}'.encode())),
            "secret-scan finding", id="envelope-under-another-name",
        ),
        pytest.param(
            CARD, json.dumps({"payload": _b64(TOKEN.encode())}), "secret-scan finding",
            id="no-payload-type",
        ),
        pytest.param(
            CARD, _envelope(_b64(json.dumps({"k": "0f" * 32}).encode())), "secret-scan finding",
            id="bare-hex-that-is-no-digest",
        ),
        pytest.param(CARD, _envelope("%%%not-base64"), "cannot be scanned", id="not-base64"),
        pytest.param(CARD, _envelope(_b64(b"\xff\xfe")), "cannot be scanned", id="not-utf-8"),
        pytest.param(
            CARRIED, json.dumps({"k": f'{{"v": "{ESCAPED}"}}'}), "secret-scan finding",
            id="json-in-a-string",
        ),
        pytest.param(
            CARRIED, _json_in_a_string({"v": "x"}, 12), "cannot be scanned", id="nested-too-deep"
        ),
        # Built when the test runs: TOKEN is defined below.
        pytest.param(
            CARRIED, lambda: _held(_envelope(_b64(b"{}")) + "\n" + _token_envelope()),
            "secret-scan finding", id="two-envelopes-in-a-string",
        ),
        pytest.param(
            CARRIED, lambda: _held("\ufeff" + _token_envelope()), "secret-scan finding",
            id="envelope-after-a-bom",
        ),
        pytest.param(
            CARRIED, lambda: _held("note: " + _token_envelope()), "cannot be scanned",
            id="envelope-after-text",
        ),
        pytest.param(
            CARRIED, lambda: _held(f'{{"v": "{ESCAPED}"'), "cannot be scanned",
            id="escape-in-cut-off-json",
        ),
    ],
)
def test_encoded_content_of_a_carried_file_is_scanned(
    tmp_path: Path, name: str, content: str | Callable[[], str], said: str
) -> None:
    content = content() if callable(content) else content
    capsule, key = _capsule(tmp_path, {})
    (capsule / name).write_text(content, encoding="utf-8")
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 1, done.output
    said_on_one_line = " ".join(done.output.split())  # the refusal wraps at the console width
    assert name in said_on_one_line and said in said_on_one_line, done.output
    assert not out.exists()


def test_a_generated_system_card_is_carried(tmp_path: Path) -> None:
    capsule, key = _capsule(tmp_path, {})
    made = runner.invoke(app, ["export-system-card", str(capsule), "--output", str(capsule / CARD)])
    assert made.exit_code == 0, made.output
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 0, done.output
    with zipfile.ZipFile(out) as zf:
        assert zf.read(f"derived/{CARD}") == (capsule / CARD).read_bytes()


# A signature is random base64, so now and then a stretch of it between ``+`` and ``/`` has
# the length and alphabet of a key that no prefix marks. These are built to hold one.
_KEY_SHAPED = {
    "mistral-api-key": "Ab3dEf" + "5hIj7lMn9pQr2tUv4xYz6BcD8f",
    "cohere-api-key": "Ab3dEf" + "5hIj7lMn9pQr2tUv4xYz6BcD8fGh1jKl0n",
    "together-api-key": "0a1b2c3d4e5f6789" * 4,
}
_RUN = _KEY_SHAPED["mistral-api-key"]


def _signature(holding: str) -> str:
    """64 bytes, the length of an ed25519 signature, as base64 with *holding* between + and /."""
    signature = f"+{holding}/".ljust(85, "x") + "A=="
    assert base64.b64encode(base64.b64decode(signature, validate=True)).decode() == signature
    return signature


def _signed(sig: str, *, statement: object = None, keyid: str = "sha256:k", **more: object) -> str:
    """A DSSE envelope written as ``nova export-system-card`` writes one."""
    payload = _b64(json.dumps(statement or {"_type": "Statement"}).encode())
    envelope = {
        "payloadType": "application/vnd.in-toto+json",
        "payload": payload,
        "signatures": [{"keyid": keyid, "sig": sig}],
        **more,
    }
    return json.dumps(envelope, indent=2, sort_keys=True)


@pytest.mark.parametrize("rule", _KEY_SHAPED)
def test_a_signature_holding_a_key_shaped_run_is_carried(tmp_path: Path, rule: str) -> None:
    signature = _signature(_KEY_SHAPED[rule])
    assert scan_text_rule_ids(signature) == [rule], "the case no longer holds what it is for"
    capsule, key = _capsule(tmp_path, {CARD: _signed(signature)})
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 0, done.output
    with zipfile.ZipFile(out) as zf:
        assert zf.read(f"derived/{CARD}") == (capsule / CARD).read_bytes()


@pytest.mark.parametrize(
    ("content", "rule"),
    [
        pytest.param(
            _signed(_signature(SECRET)), "aws-access-key-id",
            id="prefixed-key-shaped-like-a-signature",
        ),
        pytest.param(
            _signed(_signature(f"{_RUN}/{SECRET}")), "aws-access-key-id",
            id="prefixed-key-beside-a-key-shaped-run",
        ),
        pytest.param(_signed(f"+{_RUN}/"), "mistral-api-key", id="not-a-signature-length"),
        pytest.param(
            _signed(_signature(_RUN), keyid=_RUN), "mistral-api-key", id="another-field"
        ),
        pytest.param(
            _signed(_signature(_RUN), note=_signature(_RUN)), "mistral-api-key",
            id="the-signature-copied-elsewhere",
        ),
        pytest.param(
            _signed(_signature("x"), note=_signature(_RUN)), "mistral-api-key",
            id="signature-shaped-value-in-another-field",
        ),
        pytest.param(
            _signed(_signature(_RUN), statement={"k": _RUN}), "mistral-api-key",
            id="decoded-payload",
        ),
        pytest.param(
            json.dumps({"signatures": [{"sig": _signature(_RUN)}]}), "mistral-api-key",
            id="no-envelope",
        ),
        pytest.param(
            json.dumps({"k": _signed(_signature(_RUN))}), "mistral-api-key",
            id="envelope-inside-a-string",
        ),
    ],
)
def test_the_signature_exemption_reaches_nothing_else(
    tmp_path: Path, content: str, rule: str
) -> None:
    capsule, key = _capsule(tmp_path, {CARD: content})
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 1, done.output
    said_on_one_line = " ".join(done.output.split())  # the refusal wraps at the console width
    assert CARD in said_on_one_line and rule in said_on_one_line, done.output
    assert not out.exists()


# CycloneDX writes a digest as {"alg": "SHA-256", "content": <64 hex>}, and a bare 64-hex
# string is also the whole shape of a Together key.
_DIGEST = _KEY_SHAPED["together-api-key"]


def test_a_generated_aibom_with_recorded_digests_is_carried(tmp_path: Path) -> None:
    capsule = tmp_path / "run"
    dataset = {"name": "corpus", "version": "3", "hash": f"sha256:{_DIGEST[::-1]}"}
    manifest = corpus.manifest(
        model="summarizer", model_digest=f"sha256:{_DIGEST}", lineage_datasets=[dataset]
    )
    corpus.write(capsule, corpus.files(), manifest)
    made = runner.invoke(app, ["aibom", "generate", str(capsule), "--citations"])
    assert made.exit_code == 0, made.output
    written = (capsule / "aibom.json").read_bytes()
    hashes = [h for c in json.loads(written)["components"] for h in c.get("hashes", [])]
    assert {h["content"] for h in hashes} == {_DIGEST, _DIGEST[::-1]}
    key, _pub = generate_keypair(tmp_path / "keys")
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 0, done.output
    with zipfile.ZipFile(out) as zf:
        assert zf.read("run-capsule/aibom.json") == written  # unsealed, so not moved


def _bom(*hashes: object, **more: object) -> str:
    """A CycloneDX document with one component holding *hashes*."""
    component = {"name": "m", "type": "machine-learning-model", "hashes": list(hashes)}
    return json.dumps({"bomFormat": "CycloneDX", "components": [component], **more})


_HASH = {"alg": "SHA-256", "content": _DIGEST}


@pytest.mark.parametrize(
    ("content", "rule"),
    [
        pytest.param(_bom(_HASH, note=_DIGEST), "together-api-key", id="copied-to-another-field"),
        pytest.param(
            _bom(_HASH, note=f"key {_DIGEST}"), "together-api-key", id="copied-into-a-text"
        ),
        pytest.param(_bom({"content": _DIGEST}), "together-api-key", id="no-alg"),
        pytest.param(
            _bom({"alg": "MD5", "content": _DIGEST}), "together-api-key", id="another-alg"
        ),
        pytest.param(_bom({**_HASH, "note": "x"}), "together-api-key", id="another-key"),
        pytest.param(
            _bom({"alg": "SHA-256", "value": _DIGEST}), "together-api-key", id="another-name"
        ),
        pytest.param(
            _bom({"alg": "SHA-256", "content": f"key {_DIGEST}"}), "together-api-key",
            id="more-than-the-digest",
        ),
        pytest.param(
            _bom({"alg": "SHA-256", "content": SECRET}), "aws-access-key-id",
            id="prefixed-key",
        ),
        pytest.param(json.dumps({"hashes": [_HASH]}), "together-api-key", id="not-cyclonedx"),
        pytest.param(
            json.dumps({"bomFormat": "CycloneDX", "properties": [_HASH]}), "together-api-key",
            id="not-a-component-hash",
        ),
        pytest.param(
            json.dumps({"bomFormat": "CycloneDX", "externalReferences": [{"hashes": [_HASH]}]}),
            "together-api-key", id="not-a-component-reference",
        ),
        pytest.param(
            json.dumps({"k": _bom(_HASH)}), "together-api-key", id="document-inside-a-string"
        ),
    ],
)
def test_the_hash_exemption_reaches_nothing_else(tmp_path: Path, content: str, rule: str) -> None:
    capsule, key = _capsule(tmp_path, {"aibom.json": content})
    out = tmp_path / "bundle.zip"

    done = _invoke_export(capsule, key, out, "--include-derived")

    assert done.exit_code == 1, done.output
    said_on_one_line = " ".join(done.output.split())  # the refusal wraps at the console width
    assert "aibom.json" in said_on_one_line and rule in said_on_one_line, done.output
    assert not out.exists()
