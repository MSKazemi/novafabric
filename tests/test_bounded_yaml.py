"""The shared YAML loader reads what ``yaml.safe_load`` reads, within size and depth limits."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml

from novafabric import _bounded_yaml
from novafabric._bounded_yaml import (
    MAX_DEPTH,
    YamlLimitError,
    safe_load,
    safe_load_capsule,
    top_level_texts,
)

REPO = Path(__file__).resolve().parents[1]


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


_SCANNED = ("src/novafabric", "scripts", "examples")
_READERS = {
    "compose",
    "compose_all",
    "full_load",
    "full_load_all",
    "load",
    "load_all",
    "parse",
    "safe_load",
    "safe_load_all",
    "scan",
    "unsafe_load",
    "unsafe_load_all",
}
# (file, PyYAML function, Loader): the only direct calls allowed, each with a bounded loader
_ALLOWED = {
    ("src/novafabric/spec/validator.py", "load", "_UniqueKeyLoader"),
    ("src/novafabric/support_bundle/_collect.py", "compose", "BoundedSafeLoader"),
    ("src/novafabric/capsule/_unseal.py", "compose", "BoundedSafeLoader"),
    # reads parser events only, to count values before anything is built
    ("src/novafabric/diff/_shape.py", "parse", "BoundedSafeLoader"),
}


def _direct_yaml_reads(source: str, path: str) -> list[str]:
    """Uses of PyYAML in *source* that read a document without the shared limits."""
    tree = ast.parse(source)
    modules = {
        alias.asname or "yaml"
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "yaml" or (alias.asname is None and alias.name.startswith("yaml."))
    }

    def is_yaml(node: ast.expr) -> bool:
        while isinstance(node, ast.Attribute):  # yaml.loader.SafeLoader
            node = node.value
        return isinstance(node, ast.Name) and node.id in modules

    allowed: set[ast.expr] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            for keyword in node.keywords:
                value = keyword.value
                if keyword.arg != "Loader" or not isinstance(value, (ast.Name, ast.Attribute)):
                    continue
                loader = value.id if isinstance(value, ast.Name) else value.attr
                if (path, node.func.attr, loader) in _ALLOWED and not is_yaml(value):
                    allowed.add(node.func)

    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "yaml":
            found.append(f"{path}:{node.lineno} from {node.module} import")
        elif (
            isinstance(node, ast.Attribute)
            and node not in allowed
            and is_yaml(node.value)
            and (node.attr in _READERS or node.attr.endswith("Loader"))
        ):
            found.append(f"{path}:{node.lineno} yaml.{node.attr}")
    return found


@pytest.mark.parametrize(
    "source",
    [
        "import yaml\nyaml.safe_load(t)\n",
        "import yaml\nyaml.load_all(t, Loader=yaml.Loader)\n",
        "import yaml\nyaml.compose(t)\n",
        "import yaml\nyaml.compose_all(t)\n",
        "import yaml\nyaml.parse(t)\n",
        "import yaml\nyaml.scan(t)\n",
        "import yaml\nyaml.load(t, Loader=yaml.CSafeLoader)\n",
        "import yaml\nyaml.CLoader(t).get_single_data()\n",
        "import yaml\nclass L(yaml.SafeLoader): pass\n",
        "import yaml\nyaml.loader.SafeLoader(t)\n",
        "import yaml as other\nother.safe_load(t)\n",
        "from yaml import safe_load\n",
        "from yaml.loader import SafeLoader\n",
    ],
)
def test_the_guard_sees_an_unbounded_read(source: str) -> None:
    assert _direct_yaml_reads(source, "scripts/example.py")


@pytest.mark.parametrize(
    ("source", "path"),
    [
        ("import yaml\nyaml.safe_dump(d)\n", "scripts/example.py"),
        ("_bounded_yaml.safe_load(t)\n", "scripts/example.py"),
        (
            "import yaml\nyaml.load(t, Loader=_UniqueKeyLoader)\n",
            "src/novafabric/spec/validator.py",
        ),
    ],
)
def test_the_guard_accepts_a_bounded_read(source: str, path: str) -> None:
    assert _direct_yaml_reads(source, path) == []


def test_the_exemption_is_for_one_file_only() -> None:
    source = "import yaml\nyaml.load(t, Loader=_UniqueKeyLoader)\n"
    assert _direct_yaml_reads(source, "src/novafabric/other/validator.py")


def test_the_exempted_loader_is_bounded() -> None:
    from novafabric.spec import validator

    assert issubclass(validator._UniqueKeyLoader, _bounded_yaml.BoundedSafeLoader)


def test_nothing_reads_yaml_around_the_shared_loader() -> None:
    found = []
    for directory in _SCANNED:
        for file in sorted((REPO / directory).rglob("*.py")):
            path = file.relative_to(REPO).as_posix()
            if path != "src/novafabric/_bounded_yaml.py":
                found += _direct_yaml_reads(file.read_text(encoding="utf-8"), path)
    assert found == []


# ── a text read before is not parsed again ───────────────────────────────────


@pytest.fixture()
def composed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """One entry for every document that was parsed; nothing is kept from earlier tests."""
    monkeypatch.setattr(_bounded_yaml, "_kept", type(_bounded_yaml._kept)())
    monkeypatch.setattr(_bounded_yaml, "_kept_bytes", 0)
    seen: list[int] = []
    real = _bounded_yaml.BoundedSafeLoader.compose_document

    def counting(self: _bounded_yaml.BoundedSafeLoader) -> object:
        seen.append(1)
        return real(self)

    monkeypatch.setattr(_bounded_yaml.BoundedSafeLoader, "compose_document", counting)
    return seen


def test_the_same_text_is_parsed_once_and_each_caller_has_its_own_copy(
    composed: list[int],
) -> None:
    text = "a: {b: [1, 2]}\nwhen: 2026-07-24T10:00:00Z\n"
    first = safe_load(text)
    first["a"]["b"].append("changed")
    first["new"] = 1
    assert safe_load(text) == yaml.safe_load(text)
    assert len(composed) == 1


def test_another_text_loader_or_limit_is_parsed(
    composed: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "when: 2026-07-24\nl: [[1]]\n"
    assert not isinstance(safe_load(text)["when"], str)
    assert isinstance(_bounded_yaml.safe_load_capsule(text)["when"], str)
    assert safe_load(text + "x: 1\n")["x"] == 1
    assert len(composed) == 3
    monkeypatch.setattr(_bounded_yaml, "MAX_DEPTH", 2)
    with pytest.raises(YamlLimitError):
        safe_load(text)


def test_a_refused_document_is_refused_again(composed: list[int]) -> None:
    for _ in range(2):
        with pytest.raises(yaml.YAMLError):
            safe_load("a: [1\n")
    assert len(composed) == 2 and not _bounded_yaml._kept


def test_what_is_kept_is_bounded(composed: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_bounded_yaml, "_KEPT_BYTES", 1_000)
    for n in range(50):
        safe_load(f"n: {n}\npad: {'x' * 100}\n")
    kept = _bounded_yaml._kept
    assert 0 < len(kept) < 50
    assert _bounded_yaml._kept_bytes == sum(map(len, kept.values())) <= 1_000
    safe_load(f"pad: {'x' * (_bounded_yaml._KEPT_TEXT_CHARS + 1)}\n")
    assert _bounded_yaml._kept_bytes <= 1_000  # a long text is not kept


def test_the_number_of_kept_texts_is_bounded(
    composed: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # The byte limit does not see what each entry costs besides its value.
    monkeypatch.setattr(_bounded_yaml, "_KEPT_ENTRIES", 10)
    for n in range(50):
        safe_load(f"{n}")
    kept = _bounded_yaml._kept
    assert len(kept) == 10
    assert _bounded_yaml._kept_bytes == sum(map(len, kept.values()))
    assert safe_load("49") == 49 and len(composed) == 50  # the newest are the ones kept
    assert safe_load("0") == 0 and len(composed) == 51


def test_a_busy_cache_is_passed_by_never_waited_for(
    composed: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    # A child forked while another thread holds the lock never sees it released.
    class Held:
        def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
            assert not blocking, "waited for the lock"
            return False

        def __enter__(self) -> None:
            raise AssertionError("waited for the lock")

        def __exit__(self, *_: object) -> None: ...

    safe_load("a: 1\n")
    kept = dict(_bounded_yaml._kept)
    with monkeypatch.context() as patch:
        patch.setattr(_bounded_yaml, "_kept_lock", Held())
        assert safe_load("a: 1\n") == {"a": 1}
        assert safe_load("b: 2\n") == {"b": 2}
    assert dict(_bounded_yaml._kept) == kept
    assert len(composed) == 3
    assert safe_load("a: 1\n") == {"a": 1}  # and it is used again once it is free
    assert len(composed) == 3


# ── the fast look at a few keys ──────────────────────────────────────────────

_NAMES = frozenset({"at", "end"})


@pytest.mark.parametrize(
    "text",
    [
        "at: '1'\nb: [1, {c: d}]\nend: \"2\"\n",
        "  at: '1'\n  b: |\n    at: '2'\n",
        "b: {at: '1'}\nc: x\n",
        "at: '1'\nat: '2'\n",
        "b: 1\n",
    ],
)
def test_top_level_texts_are_what_the_loader_reads(text: str) -> None:
    loaded = safe_load_capsule(text)
    assert top_level_texts(text, _NAMES) == {k: loaded[k] for k in _NAMES if k in loaded}


@pytest.mark.parametrize(
    "rest",
    [
        "b: &x 1\n", "b: !!str 1\n", "<<: {at: '2'}\n", "? [at]\n: 1\n", "at: 1\n",
        "b: 2026-13-45\n", "b: 0x_\n", "b:\tc\n", "b: [c?]\n", "b: |#\n  c\n", "at: [x]\n",
        "---\nb: 1\n", "b: " + "[" * MAX_DEPTH + "]" * MAX_DEPTH + "\n",
    ],
)
def test_top_level_texts_leaves_what_is_unusual_to_the_loader(rest: str) -> None:
    assert top_level_texts("at: '1'\n" + rest, _NAMES) is None


@pytest.mark.parametrize("text", ["", "- at\n", "at\n"])
def test_top_level_texts_of_no_mapping(text: str) -> None:
    assert top_level_texts(text, _NAMES) is None


@pytest.mark.parametrize("rest", ["b: [1\nc: 2\n", "b: *nowhere\n", "b: 'x\n"])
def test_top_level_texts_does_not_pass_a_broken_document(rest: str) -> None:
    try:
        assert top_level_texts("at: '1'\n" + rest, _NAMES) is None
    except yaml.YAMLError:
        pass
    with pytest.raises(yaml.YAMLError):
        safe_load_capsule("at: '1'\n" + rest)
