"""``scripts/ocb_sync.py``: the OCB config and CI builder pin follow collector/go.mod (#220).

Dependabot bumps ``collector/go.mod`` only; ``TestBuilderConfigVersionsMatchGoMod`` then fails
until the OCB config and the ``collector-ci.yml`` builder pin follow. The script makes that one
command (``make ocb-sync``). These tests drive it on small fixture trees (rewrite and ``--check``
modes, and each malformed input), and check that the real repository is in sync.
"""

from __future__ import annotations

import importlib.util
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ocb_sync.py"

_spec = importlib.util.spec_from_file_location("ocb_sync", SCRIPT)
assert _spec and _spec.loader
ocb_sync = importlib.util.module_from_spec(_spec)
sys.modules["ocb_sync"] = ocb_sync
_spec.loader.exec_module(ocb_sync)

GO_MOD = """module github.com/MSKazemi/novafabric/collector

go 1.26.5

require (
\tgo.opentelemetry.io/collector/component v{stable}
\tgo.opentelemetry.io/collector/confmap v{stable}
\tgo.opentelemetry.io/collector/confmap/provider/envprovider v{stable}
\tgo.opentelemetry.io/collector/otelcol v{unstable}
)

require (
\tgithub.com/knadh/koanf/providers/confmap v1.0.1 // indirect
\tgo.opentelemetry.io/collector/confmap/xconfmap v{unstable} // indirect
)
"""

CONFIG = """# Build it:
#   go install go.opentelemetry.io/collector/cmd/builder@v{unstable}
providers:
  - gomod: go.opentelemetry.io/collector/confmap/provider/envprovider v{stable}
receivers:
  - gomod: go.opentelemetry.io/collector/receiver/otlpreceiver v{unstable}
processors:
  - gomod: github.com/MSKazemi/novafabric/collector v0.0.0
    import: github.com/MSKazemi/novafabric/collector/pkg/novasealbatchsigner
    path: .
"""

CI = """jobs:
  build:
    steps:
      - name: Build the OCB distribution
        run: |
          go install go.opentelemetry.io/collector/cmd/builder@v{unstable}
"""

DOC = """```bash
go install go.opentelemetry.io/collector/cmd/builder@v{unstable}
```
"""


def make_tree(
    root: Path,
    *,
    mod: tuple[str, str] = ("0.170.0", "1.76.0"),
    pins: tuple[str, str] = ("0.170.0", "1.76.0"),
    ci: str | None = None,
) -> Path:
    """A minimal checkout: go.mod requires ``mod``; the other files carry ``pins``."""
    unstable, stable = pins
    files = {
        "collector/go.mod": GO_MOD.format(unstable=mod[0], stable=mod[1]),
        "collector/ocb/builder-config.yaml": CONFIG.format(unstable=unstable, stable=stable),
        ".github/workflows/collector-ci.yml": ci or CI.format(unstable=unstable),
        "docs/collector-reference.md": DOC.format(unstable=unstable),
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def snapshot(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text() for p in sorted(root.rglob("*")) if p.is_file()}


def test_in_sync_tree_passes_check_and_rewrite_is_a_no_op(tmp_path: Path) -> None:
    root = make_tree(tmp_path)
    before = snapshot(root)
    assert ocb_sync.main(["--root", str(root), "--check"]) == 0
    assert ocb_sync.main(["--root", str(root)]) == 0
    assert snapshot(root) == before


def test_check_reports_drift_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, pins=("0.166.0", "1.72.0"))
    before = snapshot(root)
    assert ocb_sync.main(["--root", str(root), "--check"]) == 1
    err = capsys.readouterr().err
    assert "otelcol v0.170.0, confmap v1.76.0" in err
    for rel in (
        "collector/ocb/builder-config.yaml",
        ".github/workflows/collector-ci.yml",
        "docs/collector-reference.md",
    ):
        assert rel in err
    assert "make ocb-sync" in err
    assert snapshot(root) == before


def test_rewrite_moves_every_pin_to_go_mod(tmp_path: Path) -> None:
    root = make_tree(tmp_path / "actual", pins=("0.166.0", "1.72.0"))
    assert ocb_sync.main(["--root", str(root)]) == 0
    assert snapshot(root) == snapshot(make_tree(tmp_path / "expected"))
    # The rewrite converges: a second --check finds nothing.
    assert ocb_sync.main(["--root", str(root), "--check"]) == 0


def test_v1_and_v0_lines_take_different_versions(tmp_path: Path) -> None:
    root = make_tree(tmp_path, pins=("0.1.0", "1.1.0"))
    assert ocb_sync.main(["--root", str(root)]) == 0
    config = (root / "collector/ocb/builder-config.yaml").read_text()
    assert "envprovider v1.76.0" in config
    assert "otlpreceiver v0.170.0" in config
    assert "builder@v0.170.0" in config
    # The local module's own line is not an upstream pin and is left alone.
    assert "github.com/MSKazemi/novafabric/collector v0.0.0" in config


def test_other_modules_named_confmap_do_not_count(tmp_path: Path) -> None:
    """``confmap/provider/...`` and ``koanf/providers/confmap`` are not the confmap module."""
    gomod = GO_MOD.format(unstable="0.170.0", stable="1.76.0")
    assert ocb_sync.read_releases(gomod) == ocb_sync.Releases("v0.170.0", "v1.76.0")


@pytest.mark.parametrize("missing", ["otelcol", "confmap"])
def test_go_mod_without_the_anchor_module_is_an_error(
    tmp_path: Path, missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path, pins=("0.1.0", "1.1.0"))
    gomod = root / "collector/go.mod"
    lines = [
        ln
        for ln in gomod.read_text().splitlines()
        if not ln.strip().startswith(f"go.opentelemetry.io/collector/{missing} ")
    ]
    gomod.write_text("\n".join(lines) + "\n")
    before = snapshot(root)
    assert ocb_sync.main(["--root", str(root)]) == 2
    assert f"go.opentelemetry.io/collector/{missing} is not required" in capsys.readouterr().err
    assert snapshot(root) == before


@pytest.mark.parametrize("count", [0, 2])
def test_ci_must_install_the_builder_exactly_once(
    tmp_path: Path, count: int, capsys: pytest.CaptureFixture[str]
) -> None:
    line = "          go install go.opentelemetry.io/collector/cmd/builder@v0.1.0\n"
    ci = "jobs:\n  build:\n    steps:\n      - run: |\n" + line * count
    if count == 0:
        ci += "          echo none\n"
    root = make_tree(tmp_path, pins=("0.1.0", "1.1.0"), ci=ci)
    before = snapshot(root)
    assert ocb_sync.main(["--root", str(root)]) == 2
    assert f"found {count}" in capsys.readouterr().err
    assert snapshot(root) == before


def test_missing_file_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = make_tree(tmp_path)
    (root / "docs/collector-reference.md").unlink()
    assert ocb_sync.main(["--root", str(root), "--check"]) == 2
    assert "docs/collector-reference.md: not found" in capsys.readouterr().err


def test_config_without_upstream_pins_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = make_tree(tmp_path)
    (root / "collector/ocb/builder-config.yaml").write_text("dist:\n  name: x\n")
    assert ocb_sync.main(["--root", str(root)]) == 2
    assert "no `gomod: go.opentelemetry.io/collector/...` line" in capsys.readouterr().err


def test_the_repository_is_in_sync() -> None:
    """The committed config, CI pin and docs match collector/go.mod."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr


def test_script_is_executable_and_the_make_target_runs_it() -> None:
    assert os.stat(SCRIPT).st_mode & stat.S_IXUSR
    makefile = (REPO / "Makefile").read_text(encoding="utf-8")
    assert "\nocb-sync:\n\tpython3 scripts/ocb_sync.py\n" in makefile


def test_the_go_lockstep_test_names_the_command() -> None:
    go_test = REPO / "collector" / "pkg" / "novasealbatchsigner" / "factory_test.go"
    assert "make ocb-sync" in go_test.read_text(encoding="utf-8")
