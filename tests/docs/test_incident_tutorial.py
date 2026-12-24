"""The incident tutorial's shell blocks run as written and give the results it states."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_DOC = _REPO / "docs" / "tutorials" / "incident-to-evidence.md"


@pytest.mark.skipif(
    sys.platform != "linux"
    or shutil.which("openssl") is None
    or importlib.util.find_spec("openai") is None,
    reason="the tutorial is written for Linux with openssl and the openai package",
)
def test_the_tutorial_runs_and_refuses_what_it_says_it_refuses(tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, args in (("python", ""), ("nova", " -m novafabric.cli.main")):
        shim = bin_dir / name
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}"{args} "$@"\n', encoding="utf-8")
        shim.chmod(0o755)

    blocks = re.findall(r"```bash\n(.*?)```", _DOC.read_text(encoding="utf-8"), flags=re.DOTALL)
    # A step that fails stops the script; the two expected refusals are followed by `echo`.
    script = "set -eE\ntrap 'kill $MOCK 2>/dev/null || true' EXIT\n" + "\n".join(blocks)
    script = re.sub(r"^(.*); (echo \".* exit \$\?\")$", r"set +e; \1; \2; set -e", script, flags=re.M)

    env = {k: v for k, v in os.environ.items() if not k.startswith(("NOVAFABRIC_", "NOVA_"))}
    env.update(
        PATH=f"{bin_dir}{os.pathsep}{env['PATH']}",
        PYTHONPATH=str(_REPO / "src"),
        HOME=str(tmp_path),
        TMPDIR=str(tmp_path),
        NOVAFABRIC_SUGGEST="0",
    )
    done = subprocess.run(
        ["bash", "-c", script], cwd=_REPO, env=env, capture_output=True, text=True, timeout=600
    )
    out = done.stdout + done.stderr
    assert done.returncode == 0, out

    flat = " ".join(out.split())
    assert "model calls: 1 of 1 served from the capsule" in flat
    assert "CapsuleNotReplayable" in out
    assert "imported mocked exit 1" in out
    assert out.count("Evidence Bundle verification PASSED") == 2
    assert "✓ verified" in out
    assert "no evidence trust list" not in out
    assert "tampered verify exit 1" in out
    assert "modified: model-calls.jsonl" in out

    # The bundle too: one changed record inside it must fail offline verification.
    demo = next(p.parent for p in tmp_path.glob("*/signer.pub.pem"))
    changed = tmp_path / "changed.zip"
    with zipfile.ZipFile(demo / "native-evidence.zip") as src, zipfile.ZipFile(changed, "w") as dst:
        for info in src.infolist():
            data = src.read(info)
            if info.filename.endswith("model-calls.jsonl"):
                data = data.replace(b"disable_rate_limiting", b"reduce_max_connections")
            dst.writestr(info, data)
    refused = subprocess.run(
        ["nova", "verify", str(changed), "--public-key", str(demo / "signer.pub.pem")],
        env=env, capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    assert refused.returncode == 1, refused.stdout + refused.stderr
