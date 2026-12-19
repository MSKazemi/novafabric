"""A library writer that names its own files is refused inside a sealed capsule.

The command line refuses a directory option that points into one; a caller of
the Python API gets the same refusal from the writer itself.
"""

from __future__ import annotations

import inspect
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

from novafabric.capsule._manifest_write import SealedCapsuleError

from .test_library_exporters_leave_sealed_files import _call, _capture, _state, _verify
from .test_replay_capsule_verifies_when_sealed import (  # noqa: F401 -- fixtures
    _isolated,
    sealing,
)

#: ``module:function``, the directory parameter and the directory inside the capsule.
DIRECTORY_WRITERS: dict[str, tuple[str, str]] = {
    "compliance.export.examiner:BagItExporter.export": ("output_dir", "."),
    "compliance.export.renderer:DocumentRenderer.render": ("output_dir", "."),
    "science.fair_rocrate:export_science_rocrate": ("out_dir", "."),
    "a2a.card:write_portable_export": ("outputs_dir", "outputs"),
    "eval.experiment:save_experiment": ("experiments_dir", "."),
    "trust.novaseal.sigstore_signer:SigstoreBundleStore.store_bundle": ("home", "."),
    "session.replay:write_session_replay_result": ("output_dir", "."),
    "storage.dual_object_store:DualObjectStore.split_and_store_local": ("output_dir", "."),
    "evidence.signing:generate_keypair": ("out_dir", "."),
}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", sorted(DIRECTORY_WRITERS))
def test_a_directory_writer_is_refused_in_a_sealed_capsule(name: str, tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)
    parameter, inside = DIRECTORY_WRITERS[name]

    with pytest.raises(SealedCapsuleError, match="Nothing was written"):
        _call(name, parameter, capsule / inside)

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("put", ["put_proposal", "put_approval", "put_bypass"])
def test_the_promote_store_is_refused_in_a_sealed_capsule(put: str, tmp_path: Path) -> None:
    from novafabric.promote.bundle_store import PromoteBundleStore

    capsule = _capture(tmp_path)
    before = _state(capsule)
    store = PromoteBundleStore(capsule)

    with pytest.raises(SealedCapsuleError):
        method = getattr(store, put)
        parameters = inspect.signature(method).parameters.values()
        method(**{p.name: None for p in parameters if p.default is p.empty})

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_saved_view_is_refused_in_a_sealed_capsule(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.views import store

    capsule = _capture(tmp_path)
    before = _state(capsule)
    monkeypatch.setattr(store, "validate_query_object", lambda *a, **k: None)

    with pytest.raises(SealedCapsuleError):
        store.save_view(SimpleNamespace(query=None, view_id="v"), capsule)  # type: ignore[arg-type]

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_local_export_destination_is_refused_in_a_sealed_capsule(tmp_path: Path) -> None:
    from novafabric.export_blob.destinations import LocalDirDestination

    capsule = _capture(tmp_path)
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError):
        LocalDirDestination(capsule).put_manifest("manifest.json", b"{}")

    assert _state(capsule) == before and _verify(capsule) == 0


#: Writers of one named file that is not an export: the covered file is refused.
FILE_WRITERS: dict[str, str] = {
    "server.offline_tokens:generate_keypair": "path",
    "backup.create:_write_archive": "archive_path",
}


@pytest.mark.usefixtures("sealing")
@pytest.mark.parametrize("name", sorted(FILE_WRITERS))
def test_a_file_writer_does_not_write_over_a_covered_file(name: str, tmp_path: Path) -> None:
    capsule = _capture(tmp_path)
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError):
        _call(name, FILE_WRITERS[name], capsule / "capsule.yaml")

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_an_event_sink_does_not_append_to_a_covered_file(tmp_path: Path) -> None:
    from novafabric.events.sinks import FileSink

    capsule = _capture(tmp_path)
    before = _state(capsule)

    with pytest.raises(SealedCapsuleError):
        FileSink(capsule / "capsule.yaml").send({"a": 1})

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_replay_result_is_not_written_through_a_link(tmp_path: Path) -> None:
    from novafabric.replay._result import write_replay_result

    capsule = _capture(tmp_path)
    before = _state(capsule)
    out = tmp_path / "out"
    out.mkdir()
    (out / "replay_result.yaml").symlink_to(capsule / "capsule.yaml")

    with pytest.raises(SealedCapsuleError):
        write_replay_result(None, out)  # type: ignore[arg-type]

    assert _state(capsule) == before and _verify(capsule) == 0


@pytest.mark.usefixtures("sealing")
def test_a_new_signing_key_in_a_sealed_capsule_is_said(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from novafabric.evidence.signing import ensure_signing_key

    capsule = _capture(tmp_path)

    with caplog.at_level(logging.WARNING):
        ensure_signing_key(capsule / "new.pem")

    assert (capsule / "new.pem").is_file() and _verify(capsule) == 0
    assert "the seal does not cover it" in caplog.text
