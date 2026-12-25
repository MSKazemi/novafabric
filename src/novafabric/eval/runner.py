from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any

from novafabric._stored_record import reading_stored_record, stored_json
from novafabric.registry.service import get_asset
from novafabric.registry.store import get_connection, init_schema


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def run_evals(
    agent_name: str,
    agent_version: str,
    db_path: Path | None = None,
    dataset_version: str | None = None,
    suite_error_text: Callable[[str, BaseException], str] | None = None,
) -> dict[str, Any]:
    """Run an asset's eval suites and persist versioned provenance (ADR-0085).

    ``dataset_version`` (optional) pins the eval dataset version into every result
    so a stored result can be tied back to exactly what was measured. The asset's
    own version is always pinned. Both are additive and backward-compatible.

    ``suite_error_text`` (optional) builds the ``reason`` recorded when a suite
    raises, from the suite name and the exception. The default puts the
    exception's message in the reason; ``nova serve`` passes one that keeps
    library and OS error text out of the HTTP response.
    """
    asset = get_asset(agent_name, agent_version, db_path=db_path)
    # Pin the asset version actually resolved (not the caller's ref, which may be
    # "latest" or a normalized alias).
    pinned_asset_version = str(asset["version"])
    with reading_stored_record("a stored asset spec", f"{agent_name}@{pinned_asset_version}"):
        spec_data = stored_json(asset["spec_json"], dict)
    # `spec:` is optional for most asset types and is then stored as null.
    eval_suite_names: list[str] = (spec_data.get("spec") or {}).get("evals", [])

    available = {ep.name: ep for ep in entry_points(group="novafabric.evals")}

    suite_results: list[dict[str, Any]] = []
    for suite_name in eval_suite_names:
        if suite_name not in available:
            suite_results.append(
                {
                    "suite_name": suite_name,
                    "passed": False,
                    "reason": (
                        f"eval suite '{suite_name}' is not registered as a "
                        "novafabric.evals entry point"
                    ),
                }
            )
        else:
            try:
                fn = available[suite_name].load()
                raw = fn(spec_data)
                verdict = raw.get("passed") if isinstance(raw, dict) else raw
                result: dict[str, Any] = {
                    "suite_name": suite_name,
                    # Only a real True passes: bool("false") is True, and the
                    # promote gate trusts the stored flag.
                    "passed": verdict is True,
                    "score": raw.get("score") if isinstance(raw, dict) else None,
                }
                if not isinstance(verdict, bool):
                    result["reason"] = (
                        f"suite returned passed={verdict!r}, not a boolean — counted as a failure"
                    )
                suite_results.append(result)
            except Exception as exc:
                reason = (
                    suite_error_text(suite_name, exc)
                    if suite_error_text is not None
                    else f"suite raised exception: {exc}"
                )
                suite_results.append(
                    {
                        "suite_name": suite_name,
                        "passed": False,
                        "reason": reason,
                    }
                )

    # No suite is no evidence: all([]) would report a pass for an asset that
    # declares nothing to evaluate.
    overall_passed = bool(suite_results) and all(s["passed"] for s in suite_results)

    # Version pinning (ADR-0085): attach the resolved asset version to every
    # result, and the dataset version when one was supplied. Omitted cleanly
    # from the return shape when not provided so existing callers are unaffected.
    for s in suite_results:
        s["asset_version"] = pinned_asset_version
        if dataset_version is not None:
            s["dataset_version"] = dataset_version

    from novafabric.capture.teardown import novafabric_version  # noqa: PLC0415

    recorded_by = novafabric_version()
    conn = get_connection(db_path)
    init_schema(conn)
    try:
        # The promote gate reads the newest run_at, so a result recorded after the
        # clock stepped back must not sort behind the one it supersedes.
        conn.execute("BEGIN IMMEDIATE")
        newest = conn.execute(
            "SELECT MAX(run_at) FROM eval_results WHERE asset_id = ?", (asset["id"],)
        ).fetchone()[0]
        for s in suite_results:
            conn.execute(
                """
                INSERT INTO eval_results
                    (id, asset_id, suite_name, passed, score_json, run_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(uuid.uuid4()),
                    asset["id"],
                    s["suite_name"],
                    int(s["passed"]),
                    # null score: suite ran but returned no numeric score (binary
                    # pass/fail). asset_version/dataset_version pin provenance
                    # (ADR-0085); dataset_version is null when not supplied.
                    json.dumps(
                        {
                            "score": s.get("score"),
                            "asset_version": pinned_asset_version,
                            "dataset_version": dataset_version,
                            # What the release comparison report selects on.
                            "novafabric_version": recorded_by,
                        }
                    ),
                    max(_now(), newest or ""),
                ),
            )
        conn.commit()
    finally:
        conn.close()

    return {"passed": overall_passed, "suites": suite_results}
