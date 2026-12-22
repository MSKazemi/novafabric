"""``build_airgap_bundle.py --wheelhouse``: the closure from local wheels only.

Real ``pip`` over tiny hand-built wheels, with only ``uv export`` stubbed: that
pip contacts no index, ignores ambient pip configuration and checks every local
wheel against its pinned hash is pip's behaviour, so a stub could not show it.
"""

from __future__ import annotations

import functools
import hashlib
import shutil
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

from novafabric.evidence.signing import generate_keypair
from novafabric.export_blob.airgap import build_bundle
from packaging_metadata.test_airgap_closure import (
    _project,
    _run_verifier,
    builder,
)


@functools.cache
def _python_with_pip() -> str | None:
    for candidate in (sys.executable, "/usr/bin/python3", shutil.which("python3")):
        if candidate and Path(candidate).is_file():
            done = subprocess.run(
                [candidate, "-m", "pip", "--version"], capture_output=True, check=False
            )
            if done.returncode == 0:
                return candidate
    return None


@pytest.fixture()
def pip_python() -> str:
    found = _python_with_pip()
    if found is None:
        pytest.skip("no interpreter with pip on this host")
    return found


def _wheel(directory: Path, name: str, payload: str = "x = 1\n") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{name}-1.0-py3-none-any.whl"
    info = f"{name}-1.0.dist-info"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{name}.py", payload)
        z.writestr(f"{info}/METADATA", f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n")
        z.writestr(f"{info}/WHEEL", "Wheel-Version: 1.0\nTag: py3-none-any\n")
        z.writestr(f"{info}/RECORD", "")
    return path


def _stub_uv(tmp_path: Path, pinned: Path) -> Path:
    digest = hashlib.sha256(pinned.read_bytes()).hexdigest()
    requirement = f"dep_a==1.0 \\\n    --hash=sha256:{digest}"
    uv = tmp_path / "uv"
    uv.write_text(
        f"#!{sys.executable}\n"
        + textwrap.dedent(
            f"""
            import sys
            if sys.argv[1:] == ["--version"]:
                print("uv 0.0.0-stub")
            elif sys.argv[1] == "export" and "--offline" in sys.argv:
                print({requirement!r})
            else:
                sys.exit("stub uv: export must be --offline: " + " ".join(sys.argv[1:]))
            """
        )
    )
    uv.chmod(0o755)
    return uv


def _build(tmp_path: Path, pip_python: str, wheelhouse: Path, pinned: Path) -> dict[str, Path]:
    proj, wheel = _project(tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    members, _ = builder.build_closure(
        wheel=wheel,
        extras_spec="",
        project_dir=proj,
        pip_python=pip_python,
        python_version=None,
        platforms=[],
        staging=staging,
        uv=str(_stub_uv(tmp_path, pinned)),
        wheelhouse=wheelhouse,
    )
    return members


def test_only_the_pinned_wheels_are_bundled_and_the_bundle_verifies(
    tmp_path: Path, pip_python: str
) -> None:
    house = tmp_path / "house"
    pinned = _wheel(house, "dep_a")
    _wheel(house, "unrelated")  # in the wheelhouse, not in the lock

    members = _build(tmp_path, pip_python, house, pinned)

    assert sorted(m for m in members if m.startswith("wheels/")) == [
        "wheels/dep_a-1.0-py3-none-any.whl",
        "wheels/novafabric-9.9.9-py3-none-any.whl",
    ]
    priv, pub = generate_keypair(tmp_path / "keys")
    bundle = build_bundle(tmp_path / "b.tar", members, signing_key=priv, nova_version="9.9.9")
    r = _run_verifier("--bundle", str(bundle), "--public-key", str(pub))
    assert r.returncode == 0, r.stderr


def test_a_changed_wheel_is_refused(tmp_path: Path, pip_python: str) -> None:
    house = tmp_path / "house"
    pinned = _wheel(tmp_path / "locked", "dep_a")
    _wheel(house, "dep_a", payload="x = 2\n")  # same name and version, other bytes

    with pytest.raises(builder.ClosureError, match="(?i)hash"):
        _build(tmp_path, pip_python, house, pinned)


def test_a_missing_wheel_is_refused_even_if_pip_config_offers_it(
    tmp_path: Path, pip_python: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = tmp_path / "elsewhere"
    pinned = _wheel(elsewhere, "dep_a")
    house = tmp_path / "house"
    house.mkdir()
    conf = tmp_path / "pip.conf"
    conf.write_text(f"[global]\nfind-links = {elsewhere}\n")
    monkeypatch.setenv("PIP_FIND_LINKS", str(elsewhere))
    monkeypatch.setenv("PIP_CONFIG_FILE", str(conf))

    with pytest.raises(builder.ClosureError, match="dep_a"):
        _build(tmp_path, pip_python, house, pinned)


def test_a_wheelhouse_that_is_not_a_directory_is_named(tmp_path: Path) -> None:
    pinned = _wheel(tmp_path / "locked", "dep_a")

    with pytest.raises(builder.ClosureError, match="--wheelhouse .* is not a directory"):
        _build(tmp_path, sys.executable, tmp_path / "nope", pinned)


def test_wheelhouse_needs_closure_wheel(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        builder.main(["--out", str(tmp_path / "x.tar"), "--signing-key", "k", "--wheelhouse", "w"])
    assert exc.value.code == 2
    assert "--wheelhouse needs --closure-wheel" in capsys.readouterr().err


def test_main_builds_from_a_wheelhouse(
    tmp_path: Path, pip_python: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The flag reaches the builder: without it this stub uv refuses the export."""
    house = tmp_path / "house"
    pinned = _wheel(house, "dep_a")
    proj, wheel = _project(tmp_path)
    uv = _stub_uv(tmp_path, pinned)
    monkeypatch.setattr(
        builder, "build_closure", functools.partial(builder.build_closure, uv=str(uv))
    )
    priv, pub = generate_keypair(tmp_path / "keys")
    out = tmp_path / "b.tar"

    code = builder.main(
        [
            "--out", str(out), "--signing-key", str(priv),
            "--closure-wheel", str(wheel), "--project-dir", str(proj),
            "--pip-python", pip_python, "--wheelhouse", str(house),
        ]
    )  # fmt: skip

    assert code == 0
    r = _run_verifier("--bundle", str(out), "--public-key", str(pub))
    assert r.returncode == 0, r.stderr
