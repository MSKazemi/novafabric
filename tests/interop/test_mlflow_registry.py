"""Registered model references: read, record in a capsule, check again. No MLflow needed."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema  # type: ignore[import-untyped]
import pytest
import yaml

from novafabric.interop.mlflow_link import MlflowLinkError
from novafabric.interop.mlflow_registry import (
    check_registered_model,
    grade_registered_model,
    read_registered_model,
    record_registered_model,
)
from novafabric.provenance import build_facet, facet_from_capsule, pin_fingerprint

SCHEMA = Path(__file__).parents[2] / "schemas" / "run-capsule.schema.json"
TRAINING_RUN, OTHER_RUN = "a" * 32, "b" * 32
SECRET = "pass" + "word-in-uri"
REGISTRY = f"https://user:{SECRET}@mlflow.example:5000/team"


class NotThere(Exception):
    error_code = "RESOURCE_DOES_NOT_EXIST"


class Registry:
    def __init__(self, uri: str | None = REGISTRY) -> None:
        self._registry_uri = uri
        self.made = {"1": 1_700_000_000_123, "2": 1_700_000_001_000}
        self.runs = {"1": TRAINING_RUN, "2": OTHER_RUN}
        self.aliases = {"champion": "1"}
        self.down = False
        self.answer: dict[str, Any] = {}

    def get_model_version(self, name: str, version: str) -> Any:
        if self.down:
            raise ConnectionError(f"no route to {REGISTRY}")
        if version not in self.runs:
            raise NotThere(version)
        fields = {
            "name": name, "version": version, "run_id": self.runs[version],
            "model_id": f"m-{version}", "status": "READY",
            "creation_timestamp": self.made[version],
            "source": f"s3://bucket/{SECRET}", "description": SECRET, "tags": {"k": SECRET},
        }
        return SimpleNamespace(**{**fields, **self.answer})

    def get_model_version_by_alias(self, name: str, alias: str) -> Any:
        return self.get_model_version(name, self.aliases[alias])


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    _write(directory, finished_at="2999-01-01T00:00:00+00:00")
    return directory


def _write(capsule: Path, **changes: Any) -> None:
    manifest = {"run_id": "01HZY0000000000000000000AA", "status": "success", **changes}
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")


def _manifest(capsule: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text(encoding="utf-8"))
    return loaded


def test_a_version_is_read_and_recorded_without_credentials(capsule: Path) -> None:
    before = _manifest(capsule)
    ref = read_registered_model("credit", version=1, registry_uri=REGISTRY, client=Registry())
    assert record_registered_model(capsule, ref) is True

    after = _manifest(capsule)
    facets = after.pop("facets")
    assert after == before
    (stored,) = facets["model_provenance"]["registered_models"]
    assert stored.pop("resolved_at")
    assert stored == {
        "registry": "mlflow", "name": "credit", "version": "1",
        "registry_source": "https://mlflow.example:5000/team",
        "version_created_at": "2023-11-14T22:13:20.123+00:00",
        "source_run_id": TRAINING_RUN, "logged_model_id": "m-1",
        "registry_status": "READY", "basis": "declared_by_caller",
    }
    assert facets["model_provenance"]["model_id"] == "models:/credit/1"
    assert SECRET not in (capsule / "capsule.yaml").read_text(encoding="utf-8")
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    jsonschema.validate(facets, {**schema["properties"]["facets"], "$defs": schema["$defs"]})


def test_an_alias_is_kept_with_the_version_it_named(capsule: Path) -> None:
    registry = Registry()
    ref = read_registered_model("credit", alias="champion", client=registry)
    registry.aliases["champion"] = "2"
    record_registered_model(capsule, ref)
    facet = facet_from_capsule(_manifest(capsule))
    assert facet is not None and facet.registered_models == [ref]
    assert (ref.alias, ref.version, ref.source_run_id) == ("champion", "1", TRAINING_RUN)


@pytest.mark.parametrize("finished_at", ["2020-01-01T00:00:00+00:00", "2999-01-01", None, 5])
def test_an_alias_resolved_after_the_run_is_refused(capsule: Path, finished_at: Any) -> None:
    _write(capsule, finished_at=finished_at)
    before = (capsule / "capsule.yaml").read_bytes()
    with pytest.raises(MlflowLinkError, match="before the run finished"):
        record_registered_model(
            capsule, read_registered_model("credit", alias="champion", client=Registry())
        )
    assert (capsule / "capsule.yaml").read_bytes() == before
    by_version = read_registered_model("credit", version="1", client=Registry())
    assert record_registered_model(capsule, by_version) is True


@pytest.mark.parametrize(
    "arguments",
    [
        {}, {"version": 1, "alias": "champion"}, {"version": "latest"}, {"version": "0"},
        {"version": "Production"}, {"version": True}, {"alias": ""}, {"alias": "a:b"},
        {"alias": "ghp_" + "a1B2" * 9}, {"version": "3"}, {"alias": "nobody"},
    ],
)
def test_nothing_is_guessed(arguments: dict[str, Any]) -> None:
    with pytest.raises(MlflowLinkError):
        read_registered_model("credit", client=Registry(), **arguments)


@pytest.mark.parametrize(
    "answer", [{"name": "other"}, {"version": "2"}, {"version": None}, {"version": "x"}]
)
def test_another_model_in_the_answer_is_refused(answer: dict[str, Any]) -> None:
    registry = Registry()
    registry.answer = answer
    with pytest.raises(MlflowLinkError, match="another model version"):
        read_registered_model("credit", version="1", client=registry)


def test_an_error_names_no_credential(caplog: pytest.LogCaptureFixture) -> None:
    registry = Registry()
    registry.down = True
    with pytest.raises(MlflowLinkError, match="unreachable") as raised:
        read_registered_model("credit", version="1", registry_uri=REGISTRY, client=registry)
    assert SECRET not in str(raised.value) + caplog.text


def test_the_named_registry_is_used_and_not_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    made: list[dict[str, str]] = []

    def client(**kwargs: str) -> Registry:
        made.append(kwargs)
        return Registry()

    monkeypatch.setenv("MLFLOW_REGISTRY_URI", "http://127.0.0.1:9")
    monkeypatch.setenv("MLFLOW_TRACKING_URI", "http://127.0.0.1:9")
    with pytest.raises(MlflowLinkError, match="name the registry"):
        read_registered_model("credit", version="1")
    monkeypatch.setitem(sys.modules, "mlflow", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mlflow.tracking", SimpleNamespace(MlflowClient=client))
    read_registered_model("credit", version="1", registry_uri="http://127.0.0.1:5000")
    assert made == [
        {"tracking_uri": "http://127.0.0.1:5000", "registry_uri": "http://127.0.0.1:5000"}
    ]


def test_several_models_are_kept_and_a_repeat_changes_nothing(capsule: Path) -> None:
    registry = Registry()
    for version in ("1", "2"):
        ref = read_registered_model("credit", version=version, client=registry)
        assert record_registered_model(capsule, ref) is True
    before = (capsule / "capsule.yaml").read_bytes()
    again = read_registered_model("credit", version="2", client=registry)
    assert record_registered_model(capsule, again) is False
    assert (capsule / "capsule.yaml").read_bytes() == before
    facet = facet_from_capsule(_manifest(capsule))
    assert facet is not None and facet.registered_models is not None
    assert [item.version for item in facet.registered_models] == ["1", "2"]


def test_an_existing_facet_is_kept(capsule: Path) -> None:
    fingerprint = pin_fingerprint("sha256:" + "c" * 64)
    block = build_facet("my-model", weight_fingerprint=fingerprint).model_dump(exclude_none=True)
    _write(capsule, facets={"model_provenance": block, "safety": {"x": 1}})
    record_registered_model(capsule, read_registered_model("credit", version=1, client=Registry()))
    facets = _manifest(capsule)["facets"]
    assert facets["safety"] == {"x": 1}
    assert facets["model_provenance"].pop("registered_models")
    assert facets["model_provenance"] == block


@pytest.mark.parametrize(
    "changes",
    [{"status": "RUNNING"}, {"facets": []}, {"facets": {"model_provenance": "text"}},
     {"facets": {"model_provenance": {}, "x": 1}, "status": None},
     {"facets": {"model_provenance": {"model_id": "m", "registered_models": [{"name": "x"}]}}}],
)
def test_an_unusable_capsule_is_left_alone(capsule: Path, changes: dict[str, Any]) -> None:
    _write(capsule, **changes)
    before = (capsule / "capsule.yaml").read_bytes()
    ref = read_registered_model("credit", version="1", client=Registry())
    with pytest.raises(MlflowLinkError):
        record_registered_model(capsule, ref)
    assert (capsule / "capsule.yaml").read_bytes() == before


def test_a_sealed_capsule_is_left_alone(capsule: Path) -> None:
    (capsule / ".seal").mkdir()
    before = (capsule / "capsule.yaml").read_bytes()
    ref = read_registered_model("credit", version="1", client=Registry())
    with pytest.raises(MlflowLinkError, match="seal"):
        record_registered_model(capsule, ref)
    assert (capsule / "capsule.yaml").read_bytes() == before


def test_a_later_check_tells_a_moved_alias_from_a_changed_version() -> None:
    registry = Registry()
    ref = read_registered_model("credit", alias="champion", client=registry)

    def states() -> tuple[str, str, str | None]:
        now = check_registered_model(ref, client=registry)
        return now.version_state, now.alias_state, now.alias_version

    assert states() == ("same", "same", "1")
    registry.aliases["champion"] = "2"
    assert states() == ("same", "moved", "2")
    registry.runs["1"] = OTHER_RUN  # the model was deleted and made again
    assert states() == ("changed", "moved", "2")
    del registry.runs["1"], registry.aliases["champion"]
    assert states() == ("not_found", "unreadable", None)
    registry.down = True
    assert states() == ("unreadable", "unreadable", None)

    plain = read_registered_model("credit", version="2", client=Registry())
    assert check_registered_model(plain, client=Registry()).alias_state == "not_used"


def test_the_client_must_read_the_registry_that_is_named() -> None:
    for own in (None, "https://other.example"):
        with pytest.raises(MlflowLinkError, match="does not say"):
            read_registered_model(
                "credit", version="1", registry_uri=REGISTRY, client=Registry(own)
            )
    ref = read_registered_model("credit", version="1", client=Registry("https://other.example"))
    assert ref.registry_source == "https://other.example"


@pytest.mark.parametrize(
    "uri",
    [
        f"https://mlflow.example/team?token={SECRET}", f"https://mlflow.example/#{SECRET}",
        "https://mlflow.example/" + "ghp_" + "a1B2" * 9, f"{SECRET}:x@mlflow.example",
        f"{SECRET}://mlflow.example", "http://[broken",
    ],
)
def test_a_registry_address_that_cannot_be_recorded_is_refused(uri: str) -> None:
    with pytest.raises(MlflowLinkError) as caught:
        read_registered_model("credit", version="1", registry_uri=uri, client=Registry(uri))
    assert SECRET not in str(caught.value) and "a1B2" not in str(caught.value)


def test_redirects_are_off_while_the_registry_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MLFLOW_ALLOW_HTTP_REDIRECTS", raising=False)
    held: list[str | None] = []

    class Redirecting(Registry):
        def get_model_version(self, name: str, version: str) -> Any:
            held.append(os.environ.get("MLFLOW_ALLOW_HTTP_REDIRECTS"))
            raise RuntimeError(f"API request to {REGISTRY} failed with error code 302 != 200")

    with pytest.raises(MlflowLinkError, match="redirected"):
        read_registered_model("credit", alias="champion", client=Redirecting())
    ref = read_registered_model("credit", version="1", client=Registry())
    assert check_registered_model(ref, client=Redirecting()).version_state == "unreadable"
    assert held == ["false", "false"]
    assert "MLFLOW_ALLOW_HTTP_REDIRECTS" not in os.environ


def test_the_workspace_that_was_read_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    registry = Registry()
    monkeypatch.setenv("MLFLOW_WORKSPACE", "team-a")
    with pytest.raises(MlflowLinkError, match="MLFLOW_WORKSPACE"):  # an MLflow without them
        read_registered_model("credit", version="1", client=registry)
    registry.answer = {"workspace": "team-a"}
    ref = read_registered_model("credit", version="1", client=registry)
    assert ref.registry_workspace == "team-a"
    assert check_registered_model(ref, client=registry).version_state == "same"
    registry.answer = {"workspace": "team-b"}
    assert check_registered_model(ref, client=registry).version_state == "unreadable"
    monkeypatch.delenv("MLFLOW_WORKSPACE")
    registry.answer = {"workspace": "default"}
    default = read_registered_model("credit", version="1", client=registry)
    assert default.registry_workspace is None


@pytest.mark.parametrize(
    ("answer", "later", "state"),
    [
        # The model was made again from the same run, or from no run at all.
        ({}, {"creation_timestamp": 1_800_000_000_000}, "changed"),
        ({"run_id": "", "model_id": None}, {"creation_timestamp": 1_800_000_000_000}, "changed"),
        ({"run_id": "", "model_id": None}, {}, "unreadable"),
        ({}, {"creation_timestamp": None}, "unreadable"),
        ({"creation_timestamp": None}, {}, "unreadable"),
    ],
)
def test_the_same_number_alone_is_not_the_same_version(
    answer: dict[str, Any], later: dict[str, Any], state: str
) -> None:
    registry = Registry()
    registry.answer = answer
    ref = read_registered_model("credit", version="1", client=registry)
    registry.answer = {**answer, **later}
    assert check_registered_model(ref, client=registry).version_state == state


def test_another_reference_is_never_taken_for_a_recorded_one(capsule: Path) -> None:
    first, elsewhere = Registry("https://host/team-a"), Registry("https://host/team-b")
    again, other_run = Registry("https://host/team-a"), Registry("https://host/team-a")
    again.made["1"] += 1
    other_run.runs["1"] = OTHER_RUN
    for registry in (first, elsewhere, again, other_run):
        ref = read_registered_model("credit", version="1", client=registry)
        assert record_registered_model(capsule, ref) is True
        assert record_registered_model(capsule, ref) is False
    facet = facet_from_capsule(_manifest(capsule))
    assert facet is not None and len(facet.registered_models or []) == 4


@pytest.mark.parametrize("uri", ["sqlite:///{}/typo.db", "sqlite+pysqlite:///{}/typo.db?x=1"])
def test_a_sqlite_file_is_not_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uri: str
) -> None:
    made: list[str] = []

    def client(**kwargs: str) -> Registry:
        made.append(kwargs["registry_uri"])
        return Registry()

    monkeypatch.setitem(sys.modules, "mlflow", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mlflow.tracking", SimpleNamespace(MlflowClient=client))
    uri = uri.format(tmp_path)
    with pytest.raises(MlflowLinkError, match="does not exist"):
        read_registered_model("credit", version="1", registry_uri=uri)
    assert made == []
    (tmp_path / "typo.db").touch()
    read_registered_model("credit", version="1", registry_uri=uri)
    assert made == [uri]


def test_another_registry_is_never_reported_as_the_same() -> None:
    ref = read_registered_model("credit", alias="champion", client=Registry("https://host/team-a"))
    # Each one is a copy: the same name, number, run and creation time.
    for uri in ("https://host/team-b", "https://copy.example/team-a", None):
        now = check_registered_model(ref, client=Registry(uri))
        assert (now.version_state, now.alias_state, now.alias_version) == (
            "unreadable", "unreadable", None,
        )


@pytest.mark.parametrize("uri", ["sqlite:////srv/a.db", "databricks://prod", "/srv/mlruns"])
def test_an_address_that_names_no_single_registry_never_answers_same(uri: str) -> None:
    registry = Registry(uri)
    ref = read_registered_model("credit", alias="champion", client=registry)
    now = check_registered_model(ref, client=registry)
    assert (now.version_state, now.alias_state) == ("unreadable", "unreadable")
    registry.aliases["champion"] = "2"  # a difference is still reported
    assert check_registered_model(ref, client=registry).alias_state == "moved"


@pytest.mark.parametrize(
    ("answer", "grade", "absent"),
    [
        ({}, "source_linked", ()),
        ({"model_id": None}, "source_linked", ("logged_model_id",)),
        ({"run_id": None}, "source_linked", ("source_run_id",)),
        ({"run_id": None, "model_id": None}, "version_only",
         ("source_run_id", "logged_model_id")),
        ({"creation_timestamp": None}, "version_only", ("version_created_at",)),
    ],
)
def test_the_completeness_grade_says_what_is_missing(
    answer: dict[str, Any], grade: str, absent: tuple[str, ...]
) -> None:
    registry = Registry()
    registry.answer = answer
    ref = read_registered_model("credit", version="1", client=registry)
    graded = grade_registered_model(ref)
    # MLflow gives neither of the last two, so no grade stands for a verified model.
    assert (graded.grade, graded.missing) == (
        grade, (*absent, "weights_digest", "execution_evidence")
    )


def test_an_unnamed_registry_links_no_source(capsule: Path) -> None:
    ref = read_registered_model("credit", version="1", client=Registry(uri=None))
    assert record_registered_model(capsule, ref) is True
    facet = facet_from_capsule(_manifest(capsule))
    assert facet is not None and facet.registered_models is not None
    graded = grade_registered_model(facet.registered_models[0])
    assert graded.grade == "version_only"
    assert graded.missing[0] == "registry_source"
