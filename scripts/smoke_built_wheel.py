#!/usr/bin/env python3
"""Run the installed release wheel before it is uploaded to PyPI.

``publish-pypi.yml`` builds its own distributions, and a test run from the source tree cannot
see a packaging defect. Run this with the interpreter of a clean venv that holds the built
wheel. It exits 1 unless:

* the package was installed into that venv, at the version of the release tag;
* every ``force-include`` target of the wheel is present;
* ``nova --version`` names that version and the tagged commit;
* ``nova capture`` of a trivial command writes one capsule and ``nova validate`` accepts it.

Stdlib only, no network. The release workflow calls it; see docs/release-process.md.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import os
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path


class SmokeError(Exception):
    """The installed wheel does not behave like a release."""


def force_include_targets(pyproject: Path) -> list[str]:
    """Where ``pyproject.toml`` says files from outside ``src/`` land in the wheel."""
    config = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    return list(config["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"].values())


def missing_targets(site: Path, targets: list[str]) -> list[str]:
    """Targets absent under *site*. A directory must hold a file to count as present."""

    def present(path: Path) -> bool:
        return path.is_file() or (path.is_dir() and any(f.is_file() for f in path.rglob("*")))

    return [t for t in targets if not present(site / t)]


def _run(argv: list[str], cwd: Path, env: dict[str, str]) -> str:
    what = "nova " + argv[1]
    try:
        done = subprocess.run(  # noqa: S603 - the venv's own nova with fixed arguments
            argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=300
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SmokeError(f"{what} did not run: {exc}") from exc
    if done.returncode != 0:
        raise SmokeError(f"{what} exited {done.returncode}:\n{done.stdout}{done.stderr}")
    return done.stdout.strip()


def run_smoke(
    *,
    version: str,
    sha: str,
    pyproject: Path,
    prefix: Path,
    package_dir: Path,
    installed_version: str,
) -> None:
    """Check the install in the venv at *prefix*; raise :class:`SmokeError` on any failure."""
    if not package_dir.is_relative_to(prefix):
        raise SmokeError(f"{package_dir} is not installed in {prefix}: a source tree was imported")
    if installed_version != version:
        raise SmokeError(f"the installed version is {installed_version}, the tag says {version}")
    missing = missing_targets(package_dir.parent, force_include_targets(pyproject))
    if missing:
        raise SmokeError(f"packaged files missing from the installed wheel: {missing}")

    nova = prefix / "bin" / "nova"
    with tempfile.TemporaryDirectory(prefix="nova-wheel-smoke-") as tmp:
        work = Path(tmp)
        capsules = work / "capsules"
        # Nothing of the runner's own NovaFabric settings, and nothing written outside `work`.
        env = {k: v for k, v in os.environ.items() if not k.startswith("NOVAFABRIC_")}
        env.update(
            HOME=str(work),
            NOVAFABRIC_HOME=str(work / "home"),
            NOVAFABRIC_CAPSULE_DIR=str(capsules),
        )
        printed = _run([str(nova), "--version"], work, env)
        if printed != f"novafabric {version} (build {sha})":
            raise SmokeError(f"nova --version printed {printed!r}, expected {version} at {sha}")
        python = str(prefix / "bin" / "python")
        _run([str(nova), "capture", python, "-c", "print('release smoke')"], work, env)
        written = sorted(p for p in capsules.glob("*") if p.is_dir())
        if len(written) != 1:
            raise SmokeError(f"expected one capsule from the capture, found {len(written)}")
        _run([str(nova), "validate", str(written[0])], work, env)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--version", required=True, help="the release tag without its 'v'")
    parser.add_argument("--sha", required=True, help="the tagged commit")
    parser.add_argument("--pyproject", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        # Located, not imported: this process must not be the one that runs package code.
        spec = importlib.util.find_spec("novafabric")
        if spec is None or spec.origin is None:
            raise SmokeError(f"novafabric is not installed for {sys.executable}")
        run_smoke(
            version=args.version,
            sha=args.sha,
            pyproject=args.pyproject,
            prefix=Path(sys.prefix),
            package_dir=Path(spec.origin).parent,
            installed_version=importlib.metadata.version("novafabric"),
        )
    except (SmokeError, OSError, KeyError, ValueError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"the built wheel works: novafabric {args.version} (build {args.sha})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
