"""The shared YAML loader reads what ``yaml.safe_load`` reads, within size and depth limits."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from novafabric import _bounded_yaml
from novafabric._bounded_yaml import MAX_DEPTH, YamlLimitError, safe_load

SRC = Path(__file__).resolve().parents[1] / "src" / "novafabric"


def _aliased(levels: int, width: int = 10) -> str:
    """A short document whose aliases stand for ``width ** levels`` scalars."""
    lines = [f"l0: &l0 [{', '.join(['x'] * width)}]"]
    for n in range(1, levels):
        lines.append(f"l{n}: &l{n} [{', '.join([f'*l{n - 1}'] * width)}]")
    return "\n".join(lines) + "\n"


def _merged(levels: int, width: int = 10) -> str:
    """The same growth, written with merge keys."""
    lines = ["m0: &m0 {k: v}"]
    for n in range(1, levels):
        lines.append(f"m{n}: &m{n} {{<<: [{', '.join([f'*m{n - 1}'] * width)}]}}")
    return "\n".join(lines) + "\n"


# ── what still loads ─────────────────────────────────────────────────────────


def test_what_yaml_dump_writes_for_a_repeated_object_loads() -> None:
    packages = [{"name": f"p{i}", "version": "1.0"} for i in range(500)]
    text = yaml.dump({"a": packages, "b": packages, "c": {"again": packages}})
    assert "*id001" in text
    assert safe_load(text) == yaml.safe_load(text)


def test_merge_keys_load() -> None:
    text = "base: &b {os: linux, arch: x86_64}\nhost: {<<: *b, arch: arm64}\n"
    assert safe_load(text)["host"] == {"os": "linux", "arch": "arm64"}


def test_a_large_document_without_aliases_loads() -> None:
    text = "items:\n" + "- value\n" * (_bounded_yaml.MAX_ALIAS_EXPANSION // 4)
    assert len(safe_load(text)["items"]) == _bounded_yaml.MAX_ALIAS_EXPANSION // 4


def test_nesting_up_to_the_limit_loads() -> None:
    depth = MAX_DEPTH - 1  # the innermost scalar is a level of its own
    assert safe_load("[" * depth + "x" + "]" * depth) is not None


def test_empty_text_bytes_and_streams(tmp_path: Path) -> None:
    assert safe_load("") is None
    assert safe_load(b"a: 1\n") == {"a": 1}
    (tmp_path / "f.yaml").write_text("a: 1\n")
    with (tmp_path / "f.yaml").open() as stream:
        assert safe_load(stream) == {"a": 1}


def test_python_tags_stay_refused() -> None:
    with pytest.raises(yaml.constructor.ConstructorError):
        safe_load("!!python/object/apply:os.getcwd []")


# ── what is refused ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        _aliased(7),
        _merged(7),
        # one long scalar, repeated: few nodes, much content
        f"s: &s {'y' * 10_000}\nl: [{', '.join(['*s'] * 100)}]\n",
    ],
    ids=["aliases", "merge-keys", "repeated-scalar"],
)
def test_repeated_content_over_the_limit_is_refused(text: str) -> None:
    with pytest.raises(YamlLimitError, match="repeat too much content"):
        safe_load(text)


@pytest.mark.parametrize(
    "text",
    ["a: &a [*a]\n", "a: &a {b: *a}\n", "a: &a {<<: *a}\n", "&r [[*r]]\n"],
)
def test_a_node_that_contains_itself_is_refused(text: str) -> None:
    with pytest.raises(YamlLimitError, match="contains itself"):
        safe_load(text)


def test_deep_nesting_is_refused() -> None:
    with pytest.raises(YamlLimitError, match="nested too deeply"):
        safe_load("[" * 100_000 + "]" * 100_000)


def test_depth_reached_through_aliases_is_refused() -> None:
    chain = ["n0: &n0 [x]"] + [f"n{i}: &n{i} [*n{i - 1}]" for i in range(1, MAX_DEPTH + 5)]
    with pytest.raises(YamlLimitError, match="nested too deeply"):
        safe_load("\n".join(chain))


def test_the_errors_match_what_readers_already_catch() -> None:
    assert issubclass(YamlLimitError, yaml.YAMLError)
    assert not issubclass(YamlLimitError, ValueError)
    with pytest.raises(RecursionError):
        safe_load("[" * (MAX_DEPTH + 1) + "]" * (MAX_DEPTH + 1))


def test_a_refusal_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    with pytest.raises(YamlLimitError):
        safe_load("a: &a [*a]\n")
    assert [r.getMessage() for r in caplog.records] == ["yaml_document_refused"]


# ── every reader uses it ─────────────────────────────────────────────────────


def test_no_module_calls_pyyaml_loading_directly() -> None:
    banned = {"safe_load", "safe_load_all", "load", "load_all", "full_load", "unsafe_load"}
    found = []
    for path in SRC.rglob("*.py"):
        if path.name == "_bounded_yaml.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in {"yaml", "_yaml", "_y"}
                and node.attr in banned
                # spec/validator.py passes its BoundedSafeLoader subclass
                and not (path.name == "validator.py" and node.attr == "load")
            ):
                found.append(f"{path.relative_to(SRC)}:{node.lineno} yaml.{node.attr}")
            if isinstance(node, ast.ImportFrom) and node.module == "yaml":
                found.append(f"{path.relative_to(SRC)}:{node.lineno} from yaml import")
    assert found == []
