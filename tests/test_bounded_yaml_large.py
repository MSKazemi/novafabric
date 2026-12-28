"""A large document is read with libyaml, and reads as PyYAML's own loader reads it."""

from __future__ import annotations

import random

import pytest
import yaml

from novafabric import _bounded_yaml
from novafabric._bounded_yaml import MAX_DEPTH, BoundedSafeLoader, CapsuleManifestLoader

LOADERS = [BoundedSafeLoader, CapsuleManifestLoader]
#: Past the length up to which a text is kept, so what follows it is a large document.
PAD = "pad: '" + "x" * _bounded_yaml._KEPT_TEXT_CHARS + "'\n"

needs_libyaml = pytest.mark.skipif(
    _bounded_yaml._LARGE_PARSER is None, reason="this PyYAML has no libyaml binding"
)


def _by_the_loader(text: str, loader_class: type[BoundedSafeLoader]) -> object:
    loader = loader_class(text)
    try:
        return loader.get_single_data()
    finally:
        loader.dispose()


def _shown(value: object) -> str:
    """Types, order and ``nan`` included, and which objects are one object."""
    return f"{value!r}\n{yaml.dump(value, sort_keys=False)}"


#: What the fast path reads itself.
READ = [
    "a: 1\nb: [1, 2.5, .nan, -.inf, 0x1F, 0o7, 017, 1_000, +3]\nc: 190:20:30\n",
    "a: [yes, No, on, OFF, true, null, Null, ~, '']\nb:\nc: {}\nd: []\n",
    "when: 2026-07-24\nagain: 2026-07-24\nat: 2026-07-24T10:00:00Z\nt: 2026-07-24 10:00:00 +02:00\n",
    "command: [python, -V]\nenv: {A: '1', B: \"two words\"}\n",
    "- a: 1\n  b:\n  - c\n  - d: e\n-\n- - - x\n",
    "text: a long line\n  folded into one\n\n  and a second\nurl: http://host:80/a#b\n",
    "q: \"a \\\"quote\\\" and \\x41 \\u00e9 \\\n  joined\"\ns: 'it''s\n\n  two'\n",
    "1: x\n1.5: y\nfalse: z\n'1': w\n",  # keys that are not strings
    "---\n# a comment\na: 1  # another\n",
    "[a, b]\n",
    "plain\n",
    "? a\n: b\n",
    "a: !x\n".replace("!x", "'!x &y *z %w @v |u >t'"),
]

#: What it leaves to the loader.
LEFT = [
    # A repeated key: the loader keeps the last value, or the sealed loader refuses.
    "a: 1\na: 2\n",
    "1: x\ntrue: y\n1.0: z\n",  # one key in Python
    "a: &x 1\nb: *x\n",
    "a: &x [1]\n",
    "a: !!str 1\n",
    "a: !!python/name:os.system x\n",
    "a: ! 1\n",
    "a: |\n  b\n",
    "a: >\n  b\n",
    "a: 1\n<<: {b: 2}\n",
    "a: =\n",
    "a:\tb\n",
    "a: b\r\n",
    "a: é\n",
    "﻿a: 1\n",
    "a: [b?]\n",
    "a: {b:c}\n",
    "z: [? , : ]\n",  # empty in [], which PyYAML refuses and libyaml reads
    "? [a]\n: 1\n",
    "%YAML 1.1\n---\na: 1\n",
    "a: 1\n---\nb: 2\n",
    "a: 1\n---\n",
    "b: [190:20:30]\n",
    "a: 2026-13-45\n",
    "a: [1\n",
    "a: b: c\n",
    "a: 0x_\n",
    "a: " + "[" * MAX_DEPTH + "]" * MAX_DEPTH + "\n",
]


@needs_libyaml
@pytest.mark.parametrize("loader_class", LOADERS)
@pytest.mark.parametrize("text", READ)
def test_what_is_read_by_libyaml_reads_as_the_loader_reads_it(
    text: str, loader_class: type[BoundedSafeLoader]
) -> None:
    value = _bounded_yaml._load_large(text, loader_class)

    assert value is not _bounded_yaml._NOT_READ
    assert _shown(value) == _shown(_by_the_loader(text, loader_class))


@pytest.mark.parametrize("loader_class", LOADERS)
@pytest.mark.parametrize("text", LEFT)
def test_what_could_read_differently_is_left_to_the_loader(
    text: str, loader_class: type[BoundedSafeLoader]
) -> None:
    assert _bounded_yaml._load_large(text, loader_class) is _bounded_yaml._NOT_READ


@needs_libyaml
@pytest.mark.parametrize("as_bytes", [False, True], ids=["str", "bytes"])
def test_a_large_document_is_not_composed_in_python(
    monkeypatch: pytest.MonkeyPatch, as_bytes: bool
) -> None:
    composed: list[int] = []
    real = BoundedSafeLoader.compose_document
    monkeypatch.setattr(
        BoundedSafeLoader,
        "compose_document",
        lambda self: composed.append(1) or real(self),
    )
    text = PAD + "data: [" + "0," * 100 + "0]\n"

    value = _bounded_yaml.safe_load(text.encode() if as_bytes else text)

    assert value["data"] == [0] * 101
    assert composed == []


@pytest.mark.parametrize("tail", ["a: é\n", "a: &x 1\nb: *x\n", "a: !!str 1\n"])
def test_a_large_document_left_to_the_loader_loads(tail: str) -> None:
    assert _shown(_bounded_yaml.safe_load(PAD + tail)) == _shown(
        _by_the_loader(PAD + tail, BoundedSafeLoader)
    )


@pytest.mark.parametrize(
    "tail",
    ["a: [1\n", "z: [? , : ]\n", "a: b: c\n", "a: *nowhere\n", "a: 2026-13-45\n", "a: 1\n---\nb: 2\n",
     "a: " + "[" * MAX_DEPTH + "]" * MAX_DEPTH + "\n"],
)
def test_a_large_document_is_refused_as_before(tail: str) -> None:
    with pytest.raises(yaml.YAMLError) as expected:
        _by_the_loader(PAD + tail, BoundedSafeLoader)

    with pytest.raises(yaml.YAMLError) as found:
        _bounded_yaml.safe_load(PAD + tail)

    assert type(found.value) is type(expected.value)
    assert str(found.value) == str(expected.value)


@needs_libyaml
@pytest.mark.parametrize(
    "form",
    ["{}: 1\n", "'{}': 1\n", "- {}: 1\n", "{{{}: 1}}\n", "[{}: 1]\n", "a:\n  {}: 1\n"],
)
def test_the_longest_key_is_the_loaders(form: str) -> None:
    for length in range(1015, 1035):  # an unquoted or quoted key may take 1024 characters
        text = form.format("k" * length)
        value = _bounded_yaml._load_large(text, BoundedSafeLoader)
        if value is not _bounded_yaml._NOT_READ:
            assert _shown(value) == _shown(_by_the_loader(text, BoundedSafeLoader)), length


_PIECES = [
    "a", "b", "0", "1", "9", ".", "_", "-", "+", " ", " ", " ", "  ", "\n", "\n", ":", ": ",
    "- ", ",", ", ", "[", "]", "{", "}", "'", '"', "#", " #", "?", "? ", "\\", "/", "=",
    "<<", "~", "|", ">", "&", "*", "!", "%", "@", "`", "---", "...", "null", "yes",
    "2026-01-02", "e", "x", "$", "^", ";", "(", ")", "<",
]


def differences(seed: int, count: int) -> tuple[int, list[str]]:
    """Of *count* random texts: how many libyaml read, and those it read otherwise."""
    chance = random.Random(seed)
    read = 0
    wrong: list[str] = []
    for _ in range(count):
        text = "".join(chance.choices(_PIECES, k=chance.randint(1, 24)))
        value = _bounded_yaml._load_large(text, BoundedSafeLoader)
        if value is _bounded_yaml._NOT_READ:
            continue
        read += 1
        try:
            same = _shown(_by_the_loader(text, BoundedSafeLoader)) == _shown(value)
        except (yaml.YAMLError, ValueError, LookupError, TypeError, AttributeError):
            same = False
        if not same:
            wrong.append(text)
    return read, wrong


@needs_libyaml
def test_random_texts_read_by_libyaml_read_the_same() -> None:
    read, wrong = differences(seed=1, count=30_000)

    assert wrong[:20] == []
    assert read > 1_000  # the check is of something
