"""Checks for the static Evidence Explorer page in ``examples/hf-static-space``.

The page is synthetic, offline and not published anywhere. These tests pin what it claims:
two files to deploy, no network or external resources, only allowed links, no secret or
private material, honest wording, fixtures that match their signed digests, and a rebuild
with the real CLI that reproduces the pass and the tamper failure.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from novafabric.capture.secrets import scan_text_rule_ids

ROOT = Path(__file__).resolve().parents[1] / "examples" / "hf-static-space"
SPACE = ROOT / "space"
INDEX = (SPACE / "index.html").read_text()
FIXTURES = json.loads((ROOT / "fixtures" / "fixtures.json").read_text())

_spec = importlib.util.spec_from_file_location("space_build", ROOT / "tools" / "build.py")
assert _spec and _spec.loader
build = importlib.util.module_from_spec(_spec)
sys.modules["space_build"] = build
_spec.loader.exec_module(build)

#: Hosts a link may point at. Everything else is a defect.
ALLOWED_LINK_HOSTS = {"github.com", "novafabric.ai", "arxiv.org", "huggingface.co"}


def test_space_deploy_set_is_exactly_two_files() -> None:
    assert sorted(p.name for p in SPACE.iterdir()) == ["README.md", "index.html"]


def test_space_readme_declares_a_static_sdk_with_an_existing_app_file() -> None:
    front = (SPACE / "README.md").read_text().split("---")[1]
    assert re.search(r"^sdk: static$", front, re.M)
    app_file = re.search(r"^app_file: (\S+)$", front, re.M)
    assert app_file and (SPACE / app_file.group(1)).is_file()


def test_index_is_in_sync_with_template_and_fixtures() -> None:
    payload = json.dumps(FIXTURES, sort_keys=True).replace("</", "<\\/")
    expected = build.TEMPLATE.read_text().replace(build.PLACEHOLDER, payload)
    assert INDEX == expected, "run `python tools/build.py space`"


def test_page_loads_nothing_external_and_makes_no_requests() -> None:
    assert not re.search(r"<script[^>]+\bsrc=", INDEX)
    assert not re.search(r"<link[^>]+\bhref=", INDEX)
    assert not re.search(r"<(img|iframe|video|audio|source|embed|object)\b", INDEX)
    assert not re.search(r"\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon)\b", INDEX)
    assert not re.search(r"\bimport\s*\(|@import|url\(", INDEX)
    assert "connect-src" not in INDEX  # falls back to default-src 'none'
    assert "default-src 'none'" in INDEX


def test_every_link_goes_to_an_allowed_public_host() -> None:
    hrefs = re.findall(r'href="([^"]+)"', INDEX)
    assert hrefs
    for href in hrefs:
        host = re.match(r"https://([^/]+)", href)
        assert host, f"non-https or relative link: {href}"
        assert host.group(1) in ALLOWED_LINK_HOSTS, href
    assert all('rel="noopener noreferrer"' in tag for tag in re.findall(r"<a [^>]+>", INDEX))


def test_page_is_mobile_and_accessible_by_construction() -> None:
    assert '<html lang="en">' in INDEX
    assert 'name="viewport" content="width=device-width, initial-scale=1"' in INDEX
    assert "prefers-reduced-motion" in INDEX and "prefers-color-scheme" in INDEX
    assert 'for="evidence-text"' in INDEX and 'aria-live="polite"' in INDEX
    assert "innerHTML" not in INDEX  # fixture text is only ever inserted as text


def test_layout_has_no_fixed_width_wider_than_a_375_px_phone() -> None:
    """Static stand-in for a visual pass: what the CSS declares, not how a browser lays it out."""
    css = re.search(r"<style>(.*?)</style>", INDEX, re.S)
    assert css
    # Drop media-query conditions (`@media (min-width:44rem)`), keep the declarations.
    declarations = re.sub(r"@media[^{]*", "", css.group(1))
    pattern = r"(?<![-\w])(min-width|width|max-width):\s*([\d.]+)(px|rem|em)"
    for match in re.finditer(pattern, declarations):
        prop, value, unit = match.groups()
        pixels = float(value) * (1 if unit == "px" else 16)
        if prop == "max-width":
            continue  # a cap, not a floor: it cannot force a scroll bar
        assert pixels <= 375, match.group(0)
    assert "white-space:nowrap" not in declarations.replace(" ", "")
    assert "overflow-x:scroll" not in declarations.replace(" ", "")
    # Long unbroken tokens (digests, JSON) must be allowed to wrap.
    assert declarations.count("overflow-wrap:anywhere") >= 3


def test_every_external_link_in_the_example_is_on_an_allowed_host() -> None:
    """Reads text only; this test never touches the network."""
    sources = [
        ROOT / "README.md",
        SPACE / "README.md",
        SPACE / "index.html",
        ROOT / "template" / "index.template.html",
    ]
    found: dict[str, set[str]] = {}
    for path in sources:
        for url in re.findall(r"https?://[^\s\"'<>)\]`]+", path.read_text()):
            assert url.startswith("https://"), f"{path.name}: plain http link {url}"
            host = re.match(r"https://([^/:]+)", url)
            assert host, url
            found.setdefault(host.group(1), set()).add(url)
    assert found
    assert set(found) <= ALLOWED_LINK_HOSTS, sorted(set(found) - ALLOWED_LINK_HOSTS)
    # The page itself stays within the narrower set.
    page_hosts = {
        m.group(1) for m in re.finditer(r"https://([^/\"]+)", INDEX)
    }
    assert page_hosts <= ALLOWED_LINK_HOSTS, page_hosts


def _known_digests() -> set[str]:
    digests: set[str] = set()
    for run in FIXTURES["runs"].values():
        digests.update(run["signed_digests"].values())
    return digests


def test_no_private_or_secret_material_reaches_the_published_files() -> None:
    # The scanner's bare-64-hex rule (together-api-key) fires on every SHA-256 evidence
    # digest. Mask exactly the digests in the fixtures and scan the rest: any *other*
    # 64-hex string, or any other rule, still fails.
    known = _known_digests()
    assert known
    for name in ("README.md", "index.html"):
        text = (SPACE / name).read_text()
        for digest in known:
            text = text.replace(digest, "DIGEST")
        # The two public paper pages; any other ``papers/`` path still fails below.
        for paper in ("2609.12582", "2610.34594"):
            text = text.replace(f"https://huggingface.co/papers/{paper}", "PAPER-PAGE")
        assert scan_text_rule_ids(text) == [], name
        for needle in ("/home/", "/tmp/", "/Users/", ".claude", "design/",
                       "HF_TOKEN", "BEGIN ", "PRIVATE KEY", "Bearer ", "papers/"):
            assert needle.lower() not in text.lower(), f"{name} contains {needle!r}"


def test_claims_are_honest() -> None:
    lowered = INDEX.lower()
    for required in ("synthetic", "does <strong>not</strong> verify signatures",
                     "not affiliated with", "checksum comparison"):
        assert required in lowered, required
    for forbidden in ("hugging face certified", "hugging face-certified", "official partner",
                      "proves the model is safe", "verified by hugging face", "tamper-proof"):
        assert forbidden not in lowered, forbidden


def test_embedded_files_match_their_signed_digests_and_tamper_breaks_them() -> None:
    for key, run in FIXTURES["runs"].items():
        for rel, meta in run["files"].items():
            raw = meta["text"].encode()
            assert hashlib.sha256(raw).hexdigest() == meta["signed_sha256"], (key, rel)
            assert run["signed_digests"][rel] == meta["signed_sha256"]
            assert len(raw) == meta["bytes"]
    tamper = FIXTURES["tamper"]
    original = FIXTURES["runs"]["a"]["files"][tamper["file"]]
    assert original["text"].count(tamper["find"]) == 1
    edited = original["text"].replace(tamper["find"], tamper["replace"]).encode()
    assert hashlib.sha256(edited).hexdigest() != original["signed_sha256"]


def test_fixture_transcripts_record_real_cli_outcomes() -> None:
    assert FIXTURES["runs"]["a"]["verify_exit_code"] == 0
    assert FIXTURES["runs"]["b"]["verify_exit_code"] == 0
    assert FIXTURES["tamper"]["verify_exit_code"] == 1
    assert "Evidence binding (per-file sha256): FAIL" in FIXTURES["tamper"]["verify_transcript"]
    assert "modified: tool-calls.jsonl" in FIXTURES["tamper"]["verify_transcript"]
    assert "FAIL" not in FIXTURES["runs"]["a"]["verify_transcript"]
    assert FIXTURES["diff"]["exit_code"] == 0
    assert FIXTURES["first_divergence"]["step"] == 1
    for blob in json.dumps(FIXTURES).split("\\n"):
        assert "<sandbox>" not in blob


def test_example_readme_labels_the_status_and_is_indexed() -> None:
    readme = (ROOT / "README.md").read_text()
    assert "experimental" in readme.lower() and "not published" in readme.lower()
    assert "Not a signature verifier" in readme
    for needle in ("/home/", "design/", ".claude", "papers/"):
        assert needle not in readme, needle
    index = (ROOT.parent / "README.md").read_text()
    assert "[`hf-static-space/`](hf-static-space/)" in index


def _bundle_block() -> str:
    """The shell block of the README's Evidence Bundle section, as a reader would paste it."""
    section = (ROOT / "README.md").read_text().split("## Reproduce with an Evidence Bundle")[1]
    block = re.search(r"```bash\n(.*?)```", section.split("\n## ")[0], re.S)
    assert block
    return block.group(1)


def test_the_page_lists_the_evidence_bundle_commands_of_the_readme() -> None:
    block = _bundle_block()
    for command in ("nova export-evidence", "nova verify run-a.zip"):
        assert command in block
        assert any(command in line for line in FIXTURES["reproduce"]), command
        assert command in INDEX, command


def test_every_published_capture_recipe_turns_payload_capture_on() -> None:
    """Without it there is no recorded result to edit, and the tampered copy verifies."""
    readme = (ROOT / "README.md").read_text()
    recipes = [b for b in re.findall(r"```bash\n(.*?)```", readme, re.S) if "nova capture" in b]
    assert len(recipes) == 2
    recipes.append("\n".join(FIXTURES["reproduce"]))
    for recipe in recipes:
        before_capture = recipe.split("nova capture")[0]
        assert "export NOVA_CAPTURE_LEVEL=forensic" in before_capture, recipe


@pytest.mark.skipif(
    not (Path(sys.executable).parent / "nova").exists() or shutil.which("bash") is None,
    reason="needs bash and the `nova` console script next to this interpreter",
)
def test_the_readme_evidence_bundle_commands_pass_then_catch_the_edit(tmp_path: Path) -> None:
    """Run the README block as written: the bundle verifies, the edited copy does not."""
    env = build._sandbox_env(tmp_path)
    env["TMPDIR"] = str(tmp_path)
    # A reader's shell does not have the builder's capture level: the block must set it itself.
    del env["NOVA_CAPTURE_LEVEL"]
    done = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", _bundle_block()],
        cwd=ROOT.parents[1], env=env, capture_output=True, text=True, timeout=300, check=False,
    )
    output = done.stdout + done.stderr
    assert done.returncode == 1, output  # the last command is the failing verify
    first, _, second = output.partition("Evidence Bundle verification: tampered.zip")
    assert "Evidence Bundle verification PASSED" in first, output
    assert "Evidence Bundle verification FAILED" in second, output
    assert "run-capsule/tool-calls.jsonl" in second, output


@pytest.mark.skipif(
    not (Path(sys.executable).parent / "nova").exists(),
    reason="the `nova` console script is not installed next to this interpreter",
)
def test_rebuilding_the_fixtures_with_the_real_cli_reproduces_the_claims(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Re-run capture, seal, verify, tamper and diff from scratch (no network)."""
    monkeypatch.setattr(build, "FIXTURES", tmp_path / "fixtures.json")
    fresh = build.build_fixtures()
    assert fresh["runs"]["a"]["verify_exit_code"] == 0
    assert fresh["tamper"]["verify_exit_code"] == 1
    assert fresh["first_divergence"]["step"] == 1
    assert [e["tool"] for e in fresh["runs"]["a"]["events"]] == [
        e["tool"] for e in FIXTURES["runs"]["a"]["events"]
    ]
    # Run ids and timestamps are new; the structure, answers and outcomes are not.
    assert fresh["runs"]["a"]["answer"] == FIXTURES["runs"]["a"]["answer"]
    assert fresh["runs"]["b"]["answer"] == FIXTURES["runs"]["b"]["answer"]
