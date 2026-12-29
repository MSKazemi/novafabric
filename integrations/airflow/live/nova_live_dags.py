"""Synthetic DAGs of ``check.py``, which writes the settings read here to the environment."""

from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, get_current_context, task
from novafabric_airflow import NovaCaptureOperator, NovaVerifyOperator, completeness, receipts

ROOT = Path(os.environ["NOVA_LIVE_ROOT"])
NOVA = os.environ["NOVA_LIVE_NOVA"]
PYTHON = os.environ["NOVA_LIVE_PYTHON"]
API = os.environ["NOVA_LIVE_API"]
CA = os.environ["NOVA_LIVE_CA"]
AGENT = [PYTHON, os.environ["NOVA_LIVE_AGENT"]]
DEPLOYMENT = "live-a"
SLEEPER = (
    "import os, sys, time; p = sys.argv[1];"
    "open(p + '.new', 'w').write(str(os.getpid())); os.replace(p + '.new', p);"
    "time.sleep(600)"
)
# Both leave what they got outside the capsule: the first as it is, the second as digests.
ECHO = "import json, sys; open(sys.argv[1], 'w').write(json.dumps(sys.argv[2:]))"
TOKEN_USER = (
    "import hashlib, json, os, sys; got = sys.argv[2:];"
    "open(sys.argv[1], 'w').write(json.dumps("
    "[hashlib.sha256(a.encode()).hexdigest() for a in got]));"
    "print(got[0], got[3], os.environ['AIRFLOW_CONN_NOVA_LIVE'])"
)

STORES: dict[str, Any] = {
    "capsule_root": str(ROOT / "capsules"), "receipt_root": str(ROOT / "receipts"),
}
# check.py wants its work folder on a disk, which is as durable as this check needs.
CAPTURE: dict[str, Any] = {
    **STORES, "nova_executable": NOVA, "retries": 0, "durable_capsule_root": True,
}
VERIFY: dict[str, Any] = {
    "capsule_root": STORES["capsule_root"], "nova_executable": NOVA, "retries": 0,
}

with DAG("nova_live_operators", schedule=None, catchup=False):
    ok = NovaCaptureOperator(
        task_id="ok", command=AGENT,
        arguments=["--note", "{{ dag_run.conf['note'] }}"], **CAPTURE,
    )
    ok >> NovaVerifyOperator(
        task_id="check_ok", capture_task_id="ok", require_seal=True, ca_bundle=CA,
        require_archived=True, **VERIFY,
    )

    failing = NovaCaptureOperator(
        task_id="failing", command=AGENT, arguments=["--fail"],
        **{**CAPTURE, "retries": 1, "retry_delay": timedelta(seconds=1)},
    )
    check_failing = NovaVerifyOperator(
        task_id="check_failing", capture_task_id="failing", trigger_rule="all_done", **VERIFY,
    )
    [failing, check_failing] >> EmptyOperator(task_id="deliver_failing")
    failing >> check_failing

    mapped = NovaCaptureOperator.partial(
        task_id="mapped", command=AGENT, **CAPTURE,
    ).expand(arguments=[["--note", "zero"], ["--note", "one"]])
    mapped >> NovaVerifyOperator.partial(
        task_id="check_mapped", capture_task_id="mapped",
        capsule_root=STORES["capsule_root"], retries=0,
    ).expand(nova_executable=[NOVA, NOVA])

    uncaptured = NovaCaptureOperator(
        task_id="uncaptured", command=AGENT,
        **{**CAPTURE, "nova_executable": str(ROOT / "no-such-nova")},
    )
    check_uncaptured = NovaVerifyOperator(
        task_id="check_uncaptured", capture_task_id="uncaptured", **VERIFY,
    )
    uncaptured >> check_uncaptured >> EmptyOperator(task_id="deliver_uncaptured")
    uncaptured >> EmptyOperator(task_id="unrelated")

with DAG("nova_live_interrupt", schedule=None, catchup=False):
    for name, limit in (("timeout", timedelta(seconds=60)), ("killed", None)):
        NovaCaptureOperator(
            task_id=name, command=[PYTHON, "-c", SLEEPER, str(ROOT / f"{name}.pid")],
            execution_timeout=limit, **CAPTURE,
        )

with DAG("nova_live_security", schedule=None, catchup=False, params={"text": "default"}):
    NovaCaptureOperator(
        task_id="hostile", command=[PYTHON, "-c", ECHO, str(ROOT / "hostile.json")],
        arguments=["{{ dag_run.conf['text'] }}", "{{ params.text }}", "{{ run_id }}",
                   "{{ dag_run.conf['option'] }}"],
        **CAPTURE,
    )
    NovaCaptureOperator(
        task_id="tokens", command=[PYTHON, "-c", TOKEN_USER, str(ROOT / "tokens.json")],
        arguments=["{{ dag_run.conf['token'] }}", "--password", "{{ conn.nova_live.password }}",
                   "{{ dag_run.conf | tojson }}"],
        **CAPTURE,
    )

# The same task in a run started by hand and in the runs of a backfill.
with DAG("nova_live_daily", schedule="@daily", start_date=datetime(2026, 1, 1, tzinfo=UTC),
         catchup=False):
    NovaCaptureOperator(task_id="daily", command=AGENT, **CAPTURE)


def _get(path: str, token: str | None = None) -> Any:
    request = urllib.request.Request(API + path)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as answer:
        return json.load(answer)


# What may be called archived. Each case captures, is checked for its archive state, and is
# checked again by a task that requires ``ARCHIVED``.
with DAG("nova_live_archive", schedule=None, catchup=False):

    @task(retries=0)
    def change() -> None:
        """Alter the evidence of the ``changed`` case after its capture."""
        run = get_current_context()["dag_run"]
        (receipt,) = receipts.load(
            STORES["receipt_root"], dag_id=run.dag_id, dag_run_id=run.run_id,
            task_id="changed", map_index=-1,
        ).receipts
        (ROOT / "capsules" / receipt.capsule_path / "added-later.txt").write_text(
            "x", encoding="utf-8")

    for name, settings in (
        ("undeclared", {"durable_capsule_root": False}),
        ("memory", {"capsule_root": os.environ["NOVA_LIVE_VOLATILE"], "receipt_root": None}),
        ("unlisted", {"archive_file_systems": ["nfs4"]}),
        ("changed", {}),
    ):
        root = str(settings.get("capsule_root", STORES["capsule_root"]))
        checking = {**VERIFY, "capsule_root": root, "capture_task_id": name}
        captured = NovaCaptureOperator(task_id=name, command=AGENT, **{**CAPTURE, **settings})
        between = captured >> change() if name == "changed" else captured
        between >> NovaVerifyOperator(task_id=f"check_{name}", **checking)
        between >> NovaVerifyOperator(
            task_id=f"require_{name}", require_archived=True, **checking)

with DAG("nova_live_gate", schedule=None, catchup=False):

    @task(retries=0)
    def damage() -> None:
        """Do to the evidence what the run's conf asks for."""
        run = get_current_context()["dag_run"]
        how = (run.conf or {}).get("damage")
        found = receipts.load(
            STORES["receipt_root"], dag_id=run.dag_id, dag_run_id=run.run_id,
            task_id="plan", map_index=-1, deployment=DEPLOYMENT,
        ).receipts
        for receipt in found:
            if how == "withhold":
                for path in (ROOT / "receipts").rglob("*.json"):
                    if receipt.capsule_run_id in path.read_text(encoding="utf-8"):
                        path.unlink()
            elif how == "edit":
                capsule = ROOT / "capsules" / receipt.capsule_path
                (capsule / "added-later.txt").write_text("x", encoding="utf-8")

    @task(retries=0, trigger_rule="all_done")
    def gate() -> None:
        run = get_current_context()["dag_run"]
        policy = completeness.Policy(
            expected=frozenset({("plan", -1), ("work", 0), ("work", 1)}),
            not_captured=frozenset({"damage", "gate", "publish", "unrelated"}),
            ca_bundle=CA,
        )
        token = _get("/auth/token")["access_token"]
        base = f"/api/v2/dags/{run.dag_id}/dagRuns/{run.run_id}/taskInstances?limit=3&offset="
        pages = [_get(f"{base}0", token)]
        while (offset := 3 * len(pages)) < pages[0]["total_entries"]:
            pages.append(_get(f"{base}{offset}", token))
        states = completeness.task_states(pages, dag_id=run.dag_id, dag_run_id=run.run_id)
        report = completeness.evaluate(
            policy, states, STORES["capsule_root"], STORES["receipt_root"],
            dag_id=run.dag_id, dag_run_id=run.run_id, deployment=DEPLOYMENT, nova=NOVA,
        )
        (ROOT / f"gate-{run.run_id}.json").write_text(
            json.dumps(asdict(report)), encoding="utf-8")
        completeness.require_pass(report)

    plan = NovaCaptureOperator(task_id="plan", command=AGENT, deployment=DEPLOYMENT, **CAPTURE)
    work = NovaCaptureOperator.partial(
        task_id="work", command=AGENT, deployment=DEPLOYMENT, **CAPTURE,
    ).expand(arguments=[["--note", "zero"], ["--note", "one"]])
    damaged = damage()
    plan >> work >> damaged >> gate() >> EmptyOperator(task_id="publish")
    damaged >> EmptyOperator(task_id="unrelated")
