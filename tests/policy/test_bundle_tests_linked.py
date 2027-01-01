"""The pre-check of ``nova policy test`` sees tests behind a directory link."""

from __future__ import annotations

from pathlib import Path

from novafabric.policy._bundle_tests import nothing_to_test

_RULE = "package p\n\ntest_allow if { true }\n"


def test_tests_in_a_linked_directory_are_seen(tmp_path: Path) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "p_test.rego").write_text(_RULE, encoding="utf-8")
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "tests").symlink_to(shared, target_is_directory=True)
    assert nothing_to_test(str(bundle)) is None


def test_a_link_back_into_the_bundle_ends(tmp_path: Path) -> None:
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "p.rego").write_text("package p\n", encoding="utf-8")
    (bundle / "again").symlink_to(bundle, target_is_directory=True)
    assert nothing_to_test(str(bundle)) == "no test_ rule"
