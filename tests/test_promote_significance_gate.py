"""Tests for the opt-in statistical-significance eval gate wired into
``promote_asset()`` (ADR-0080, gap-004).

Invariant: the significance gate is **opt-in**. With ``significance_gate=False``
(the default) promotion behaves exactly as before — the existing single-score
``_has_passing_eval`` gate stays in force and SPRT is never consulted. With
``significance_gate=True``, an agent promotion to a gated status is blocked only
when a Wald SPRT over the recent pass/fail sequence yields a *statistically
significant* regression (``ACCEPT_H1``); noise (``ACCEPT_H0``) and inconclusive
evidence (``CONTINUE``) do NOT block.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from novafabric.policy._models import PolicyDecision
from novafabric.registry.service import (
    PromotionBlockedError,
    promote_asset,
    register_asset,
)
from novafabric.registry.store import get_connection, init_schema
from novafabric.spec.models import AssetStatus
from novafabric.spec.validator import validate_spec

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _allow_engine() -> MagicMock:
    engine = MagicMock()
    engine.evaluate.return_value = PolicyDecision(
        allow=True, reason="ok", decision_id="dec-allow"
    )
    return engine


def _register_agent(tmp_db: Path, fixtures_dir: Path) -> str:
    """Register the valid agent fixture; return its asset_id."""
    spec = validate_spec(fixtures_dir / "valid_agent.yaml")
    register_asset(spec, fixtures_dir / "valid_agent.yaml", db_path=tmp_db)
    conn = get_connection(tmp_db)
    init_schema(conn)
    try:
        row = conn.execute(
            "SELECT id FROM assets WHERE name = ? AND version = ?",
            (spec.name, spec.version),
        ).fetchone()
        return str(row["id"])
    finally:
        conn.close()


_SCORE_DIGEST = "sha256:" + "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def _write_scores_file(path: Path, observations: list[int], metric: str = "task_pass") -> Path:
    """Write a scores.jsonl of boolean *metric* scores from a 0/1 sequence."""
    from novafabric.eval.scores import Score, ScoreSource, ScoreValueType, write_scores

    scores = [
        Score(
            subject=_SCORE_DIGEST,
            name=metric,
            value=bool(o),
            value_type=ScoreValueType.BOOLEAN,
            source=ScoreSource.CODE,
            evaluator_id="ev",
            eval_card_digest=_SCORE_DIGEST,
        )
        for o in observations
    ]
    write_scores(path, scores)
    return path


def _seed_eval_sequence(tmp_db: Path, asset_id: str, observations: list[int]) -> None:
    """Insert ``observations`` (0/1) as chronologically-ordered eval_results rows."""
    conn = get_connection(tmp_db)
    init_schema(conn)
    base = datetime(2026, 6, 11, tzinfo=timezone.utc)
    try:
        for i, passed in enumerate(observations):
            run_at = (base + timedelta(seconds=i)).isoformat().replace("+00:00", "Z")
            conn.execute(
                """
                INSERT INTO eval_results
                    (id, asset_id, suite_name, passed, score_json, run_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    asset_id,
                    "basic_rca_suite",
                    int(passed),
                    json.dumps({"score": float(passed)}),
                    run_at,
                ),
            )
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Significance gate behaviour
# ---------------------------------------------------------------------------


class TestPromoteSignificanceGate:
    def test_old_passes_do_not_outvote_later_failures(
        self, tmp_db: Path, fixtures_dir: Path
    ) -> None:
        """The newest results are weighed first: 12 passes then 188 failures blocks."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        _seed_eval_sequence(tmp_db, asset_id, [1] * 12 + [0] * 188)

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ), pytest.raises(PromotionBlockedError, match="significance gate"):
            promote_asset(
                "kube-rca-agent", "v1.0.0", AssetStatus.staging, actor="tester",
                db_path=tmp_db, significance_gate=True,
            )

    def test_noise_does_not_block(self, tmp_db: Path, fixtures_dir: Path) -> None:
        """A high pass-rate sequence (no regression) must NOT block promotion."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        # 30 runs, almost all passing → pass-rate ~0.97, holds H0 (acceptable).
        seq = [1] * 29 + [0]
        _seed_eval_sequence(tmp_db, asset_id, seq)

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            result = promote_asset(
                "kube-rca-agent",
                "v1.0.0",
                AssetStatus.staging,
                actor="tester",
                significance_gate=True,
                db_path=tmp_db,
            )

        assert result["status"] == "staging"

    def test_significant_regression_blocks(
        self, tmp_db: Path, fixtures_dir: Path
    ) -> None:
        """A clear, sustained drop in pass-rate must block promotion."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        # 30 runs mostly failing → pass-rate ~0.13 << regression threshold → ACCEPT_H1.
        seq = [0] * 26 + [1] * 4
        _seed_eval_sequence(tmp_db, asset_id, seq)

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            with pytest.raises(PromotionBlockedError) as exc_info:
                promote_asset(
                    "kube-rca-agent",
                    "v1.0.0",
                    AssetStatus.staging,
                    actor="tester",
                    significance_gate=True,
                    db_path=tmp_db,
                )

        assert "regression" in str(exc_info.value).lower()

    def test_inconclusive_does_not_block(
        self, tmp_db: Path, fixtures_dir: Path
    ) -> None:
        """Too few observations → CONTINUE → defer, do not block (fail-open on noise)."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        _seed_eval_sequence(tmp_db, asset_id, [1, 0, 1])

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            result = promote_asset(
                "kube-rca-agent",
                "v1.0.0",
                AssetStatus.staging,
                actor="tester",
                significance_gate=True,
                db_path=tmp_db,
            )

        assert result["status"] == "staging"

    def test_scores_file_source_blocks(
        self, tmp_db: Path, fixtures_dir: Path, tmp_path: Path
    ) -> None:
        """NF-007: with --scores-file, the gate sources the sequence from scores.jsonl.

        eval_results is seeded all-passing (would NOT block), proving the verdict comes
        from the scores file's regression sequence, not the eval table.
        """
        asset_id = _register_agent(tmp_db, fixtures_dir)
        _seed_eval_sequence(tmp_db, asset_id, [1] * 30)  # passing → would not block
        scores = _write_scores_file(tmp_path / "scores.jsonl", [0] * 26 + [1] * 4)

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            with pytest.raises(PromotionBlockedError) as exc_info:
                promote_asset(
                    "kube-rca-agent",
                    "v1.0.0",
                    AssetStatus.staging,
                    actor="tester",
                    significance_gate=True,
                    sig_scores_path=scores,
                    db_path=tmp_db,
                )

        assert "regression" in str(exc_info.value).lower()

    def test_scores_file_source_no_block(
        self, tmp_db: Path, fixtures_dir: Path, tmp_path: Path
    ) -> None:
        """A high pass-rate scores.jsonl does not block, even if eval_results regressed."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        _seed_eval_sequence(tmp_db, asset_id, [0] * 26 + [1] * 4)  # would block if used
        scores = _write_scores_file(tmp_path / "scores.jsonl", [1] * 29 + [0])

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            result = promote_asset(
                "kube-rca-agent",
                "v1.0.0",
                AssetStatus.staging,
                actor="tester",
                significance_gate=True,
                sig_scores_path=scores,
                db_path=tmp_db,
            )

        assert result["status"] == "staging"

    def test_gate_disabled_by_default(self, tmp_db: Path, fixtures_dir: Path) -> None:
        """Default (significance_gate=False) keeps legacy behaviour: a regression
        sequence does NOT block as long as there is one passing eval."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        seq = [0] * 26 + [1] * 4  # would be ACCEPT_H1 if the gate ran
        _seed_eval_sequence(tmp_db, asset_id, seq)

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            result = promote_asset(
                "kube-rca-agent",
                "v1.0.0",
                AssetStatus.staging,
                actor="tester",
                db_path=tmp_db,
            )

        # Legacy single-score gate passes (one passing eval exists), gate ignored.
        assert result["status"] == "staging"

    def test_equal_run_at_keeps_insertion_order(
        self, tmp_db: Path, fixtures_dir: Path
    ) -> None:
        from novafabric.registry.service import _recent_eval_sequence

        asset_id = _register_agent(tmp_db, fixtures_dir)
        conn = get_connection(tmp_db)
        try:
            for passed in (0, 0, 1, 1):
                conn.execute(
                    "INSERT INTO eval_results (id, asset_id, suite_name, passed, run_at) "
                    "VALUES (?, ?, 'suite', ?, '2026-01-01T00:00:00Z')",
                    (str(uuid.uuid4()), asset_id, passed),
                )
            assert _recent_eval_sequence(conn, asset_id) == [0, 0, 1, 1]
            assert _recent_eval_sequence(conn, asset_id, limit=2) == [1, 1]
        finally:
            conn.close()

    def test_force_bypasses_significance_gate(
        self, tmp_db: Path, fixtures_dir: Path
    ) -> None:
        """force=True bypasses the significance gate even on a clear regression."""
        asset_id = _register_agent(tmp_db, fixtures_dir)
        _seed_eval_sequence(tmp_db, asset_id, [0] * 26 + [1] * 4)

        with patch(
            "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
        ):
            result = promote_asset(
                "kube-rca-agent",
                "v1.0.0",
                AssetStatus.staging,
                actor="tester",
                significance_gate=True,
                force=True,
                db_path=tmp_db,
            )

        assert result["status"] == "staging"


@pytest.mark.parametrize(("older", "blocked"), [("ds-v1", True), ("ds-v2", False)])
def test_passes_on_another_dataset_version_do_not_excuse_a_failure(
    tmp_db: Path, fixtures_dir: Path, older: str, blocked: bool
) -> None:
    """30 passes excuse one newer failure only when both measured the same dataset."""
    asset_id = _register_agent(tmp_db, fixtures_dir)
    _seed_eval_sequence(tmp_db, asset_id, [1] * 30 + [0])
    conn = get_connection(tmp_db)
    try:
        conn.execute(
            "UPDATE eval_results SET score_json = "
            "json_object('dataset_version', CASE passed WHEN 1 THEN ? ELSE 'ds-v2' END)",
            (older,),
        )
        conn.commit()
    finally:
        conn.close()

    with patch(
        "novafabric.registry.service.get_policy_engine", return_value=_allow_engine()
    ):
        def promote() -> dict[str, object]:
            return promote_asset(
                "kube-rca-agent", "v1.0.0", AssetStatus.staging, actor="tester",
                db_path=tmp_db, significance_gate=True,
            )

        if blocked:
            with pytest.raises(PromotionBlockedError, match="same dataset version"):
                promote()
        else:
            assert promote()["status"] == "staging"
