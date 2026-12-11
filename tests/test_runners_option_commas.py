"""Commas inside a runner-option value are not item separators.

- ``extra_env=NO_PROXY=localhost,127.0.0.1`` used to give ``NO_PROXY=localhost``
  and silently drop ``127.0.0.1``. It now fails setup and points to the JSON form.
- ``extra_volumes=/data:/data:ro,z`` used to become two ``-v`` flags,
  ``/data:/data:ro`` and ``z``; Docker's options field is comma-separated, so the
  ``z`` is joined back onto its spec.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from novafabric.runners import RunnerJobSpec
from novafabric.runners._docker import DockerRunner
from novafabric.runners._options import RunnerOptionError, coerce_str_dict, coerce_str_list

# ---------------------------------------------------------------------------
# extra_env / node_selector: k=v form
# ---------------------------------------------------------------------------


def test_a_value_cut_by_a_comma_is_refused() -> None:
    with pytest.raises(RunnerOptionError, match="'NO_PROXY' contains a comma"):
        coerce_str_dict("NO_PROXY=localhost,127.0.0.1", name="extra_env")


def test_the_refusal_names_the_option_and_the_json_form() -> None:
    with pytest.raises(RunnerOptionError) as info:
        coerce_str_dict("A=1,TOKEN=sk-secret,tail", name="extra_env")
    message = str(info.value)
    assert message.startswith("extra_env:")
    assert "'TOKEN'" in message
    assert "JSON object" in message


def test_the_refusal_never_echoes_a_value() -> None:
    with pytest.raises(RunnerOptionError) as info:
        coerce_str_dict("API=sk-must-not-be-echoed,second-half", name="extra_env")
    assert "sk-must-not-be-echoed" not in str(info.value)
    assert "second-half" not in str(info.value)


def test_a_refusal_is_a_value_error_like_every_other_option_error() -> None:
    with pytest.raises(ValueError):
        coerce_str_dict("A=1,b")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("A=1,B=2", {"A": "1", "B": "2"}),
        ("A=1,B=x=y", {"A": "1", "B": "x=y"}),
        ("A=1,,B=2,", {"A": "1", "B": "2"}),
        ("A=", {"A": ""}),
        ("not a dict", {}),  # no k=v item at all: not this form, unchanged
        ("", {}),
    ],
)
def test_well_formed_and_non_kv_strings_are_unchanged(raw: str, expected: dict[str, str]) -> None:
    assert coerce_str_dict(raw) == expected


def test_the_json_form_still_carries_a_comma() -> None:
    assert coerce_str_dict('{"NO_PROXY":"localhost,127.0.0.1"}') == {
        "NO_PROXY": "localhost,127.0.0.1"
    }


def _docker_spec(tmp_path: Path, **opts: object) -> RunnerJobSpec:
    capsule = tmp_path / "capsule"
    capsule.mkdir()
    return RunnerJobSpec(
        run_id="01TESTOPTIONCOMMAS0000000000",
        command=["python", "-c", "pass"],
        env={},
        capsule_dir=capsule,
        runner_options={"image": "python:3.12-slim", **opts},
    )


def test_docker_fails_setup_before_running_anything(tmp_path: Path) -> None:
    with patch("novafabric.runners._docker.subprocess.run") as run:
        result = DockerRunner().run(
            _docker_spec(tmp_path, extra_env="NO_PROXY=localhost,127.0.0.1")
        )
    assert result.runner_status == "failed_setup"
    assert result.exit_code == 127
    assert "contains a comma" in (result.runner_error or "")
    run.assert_not_called()


# ---------------------------------------------------------------------------
# extra_volumes: -v specs
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/data:/data:ro,z", ["/data:/data:ro,z"]),
        ("/data:/data:ro,Z,nocopy", ["/data:/data:ro,Z,nocopy"]),
        ("/a:/a:ro,z,/b:/b", ["/a:/a:ro,z", "/b:/b"]),
        ("/a:/a:rw,/b:/b:ro,z", ["/a:/a:rw", "/b:/b:ro,z"]),
    ],
)
def test_mount_options_stay_on_their_spec(raw: str, expected: list[str]) -> None:
    assert coerce_str_list(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/host:/work", ["/host:/work"]),
        ("a,b", ["a", "b"]),
        ("a, ,b", ["a", "b"]),
        ("", []),
        # A spec without an options field: a following "ro" is not joined.
        ("/a:/a,ro", ["/a:/a", "ro"]),
        # Not a Docker mount option: a separate item.
        ("/a:/a:ro,/anon", ["/a:/a:ro", "/anon"]),
        # A leading option with nothing before it is kept as its own item.
        ("ro,/a:/a", ["ro", "/a:/a"]),
    ],
)
def test_other_strings_split_as_before(raw: str, expected: list[str]) -> None:
    assert coerce_str_list(raw) == expected


def test_a_real_list_is_never_rejoined() -> None:
    assert coerce_str_list(["/a:/a:ro", "z"]) == ["/a:/a:ro", "z"]
