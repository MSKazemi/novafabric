# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""H5: ``nova lineage-store migrate --from-ocs`` must never report success for nothing.

The command built an empty in-memory ObjectCapsuleStore, never read
``--ocs-data-dir``, and printed ``ok loaded=0 … committed=yes`` with exit 0.
NovaFabric has no on-disk ObjectCapsuleStore backend for it to read, so it now
refuses with a non-zero exit and writes nothing. L12: the group help named
targets (Postgres, KuzuDB) the command does not have.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def _migrate(tmp_path: Path, *extra: str) -> object:
    return runner.invoke(
        app,
        [
            "lineage-store", "migrate", "--from-ocs",
            "--ocs-tenant", "org", "--ocs-run-ids", "run-1,run-2",
            "--db", str(tmp_path / "lineage.db"), *extra,
        ],
    )


@pytest.mark.parametrize("mode", ["--dry-run", "--commit"])
def test_from_ocs_refuses_instead_of_reporting_an_empty_success(
    tmp_path: Path, mode: str
) -> None:
    result = _migrate(tmp_path, mode)
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    text = " ".join(result.output.split())
    assert "not implemented" in text
    assert "ok loaded" not in text
    assert "committed=yes" not in text
    assert not (tmp_path / "lineage.db").exists(), "the target store was created"


def test_from_ocs_refuses_even_when_the_data_dir_holds_capsules(tmp_path: Path) -> None:
    """The directory is named in the refusal, so the operator knows it was not read."""
    data = tmp_path / "ocs"
    (data / "org" / "run-1").mkdir(parents=True)
    (data / "org" / "run-1" / "capsule.zip").write_bytes(b"PK\x03\x04")
    result = _migrate(tmp_path, "--commit", "--ocs-data-dir", str(data))
    assert result.exit_code == 1, result.output
    assert str(data) in "".join(result.output.split())
    assert not (tmp_path / "lineage.db").exists()


def test_from_ocs_refuses_before_checking_its_other_arguments(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["lineage-store", "migrate", "--from-ocs", "--db", str(tmp_path / "l.db")]
    )
    assert result.exit_code == 1, result.output
    assert "not implemented" in " ".join(result.output.split())


def test_group_help_names_only_the_sqlite_target() -> None:
    """L12: the group's own description names SQLite as the migration target, nothing else."""
    from novafabric.cli.lineage_migrate import lineage_store_app

    result = runner.invoke(app, ["lineage-store", "--help"])
    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert "Lineage store migration (into a SQLite lineage store)" in text
    assert "Postgres" not in text
    assert "Postgres" not in str(lineage_store_app.info.help)


def test_migrate_help_says_from_ocs_is_not_implemented() -> None:
    result = runner.invoke(app, ["lineage-store", "migrate", "--help"])
    assert result.exit_code == 0, result.output
    assert "not implemented" in " ".join(result.output.split()).lower()


# A23: --ocs-tenant / --ocs-run-ids exist but nothing reads them. Passing one must
# be refused, not silently ignored, so nobody believes it narrowed a migration.


@pytest.mark.parametrize(
    ("flag", "value"),
    [("--ocs-tenant", "org"), ("--ocs-run-ids", "run-1,run-2"), ("--ocs-tenant", "")],
)
def test_an_unread_ocs_option_is_refused_before_any_work(
    tmp_path: Path, flag: str, value: str
) -> None:
    # The Parquet path does not exist: exit 2 (not the "not found" exit 1) proves the
    # refusal comes first, and no target store is created.
    result = runner.invoke(
        app,
        [
            "lineage-store", "migrate", str(tmp_path / "missing.parquet"),
            flag, value, "--commit", "--db", str(tmp_path / "lineage.db"),
        ],
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    text = " ".join(result.output.split())
    assert f"{flag} is not implemented yet; omit it." in text
    assert "Parquet file not found" not in text
    assert not (tmp_path / "lineage.db").exists(), "the target store was created"


def test_both_unread_ocs_options_name_the_first_one(tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "lineage-store", "migrate",
            "--ocs-tenant", "org", "--ocs-run-ids", "run-1",
            "--db", str(tmp_path / "lineage.db"),
        ],
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert "--ocs-tenant is not implemented yet; omit it." in " ".join(result.output.split())


def test_from_ocs_still_refuses_first_with_exit_1_when_ocs_options_are_given(
    tmp_path: Path,
) -> None:
    result = _migrate(tmp_path)
    assert result.exit_code == 1, result.output
    assert "omit it" not in result.output


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ([], "Provide a Parquet source file."),
        (["missing.parquet"], "Parquet file not found"),
    ],
)
def test_omitting_both_ocs_options_leaves_the_parquet_path_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, args: list[str], message: str
) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["lineage-store", "migrate", *args, "--db", str(tmp_path / "lineage.db")]
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    text = " ".join(result.output.split())
    assert message in text
    assert "omit it" not in text
