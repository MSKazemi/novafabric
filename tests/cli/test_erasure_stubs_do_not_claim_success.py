"""`nova erasure` must not report a GDPR erasure it did not perform.

Both subcommands were stubs that printed success and did nothing. `request` said
**"GDPR erasure request queued"** and exited 0 — writing no queue row, destroying
no key — even for a run id that did not exist. `status` returned **"pending"** for
any id, including ids never created.

On an Art.17 surface that is the worst possible failure mode: the operator records
an erasure as started and nothing started. A loud failure is strictly better than
a false success, so these now exit non-zero and name the working path.

The real implementations are `nova pii erase` (ADR-0069) and the dashboard's erasure
flow on `nova serve` (`POST /api/compliance/erasure/request`), which uses the
persisted queue in `pii/erasure_queue.py`. The stubs used to name a `/v0/erasure`
server route that does not exist; ADR-0210 D7 only plans it, so they now say so.
Wiring this command to that queue changes what a compliance command *does* and is
an owner decision (ADR-0210).
"""

from __future__ import annotations

from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


def test_request_does_not_report_a_queued_erasure() -> None:
    result = runner.invoke(app, ["erasure", "request", "--run-id", "does-not-exist"])

    assert result.exit_code != 0, "a no-op must not exit 0 on a GDPR surface"
    assert "queued" not in result.output.lower().replace("never queued", ""), (
        "the word 'queued' as a success claim is exactly the defect"
    )
    assert "not implemented" in result.output.lower()


def test_request_names_the_working_command() -> None:
    """A refusal that does not say what to use instead just relocates the problem."""
    result = runner.invoke(app, ["erasure", "request", "--run-id", "r"])
    assert "nova pii erase" in result.output


def test_status_does_not_report_pending_for_an_unknown_id() -> None:
    result = runner.invoke(app, ["erasure", "status", "--request-id", "never-existed"])

    assert result.exit_code != 0
    assert "status=pending" not in result.output, (
        "reporting 'pending' for an id that was never created is a fabricated state"
    )


def _flat(text: str) -> str:
    """Output with Rich's line wrapping undone."""
    return " ".join(text.split())


def test_request_does_not_point_at_a_server_route_that_does_not_exist() -> None:
    """No `/v0/erasure` route exists in `novafabric.server`; ADR-0210 D7 plans one."""
    out = _flat(runner.invoke(app, ["erasure", "request", "--run-id", "r"]).output)
    assert "POST /v0/erasure" not in out
    assert "/v0) erasure route is planned, not implemented" in out
    assert "POST /api/compliance/erasure/request" in out  # what nova serve does have
    assert "nova pii erasure-queue list (experimental)" in out


def test_status_names_where_queued_requests_are_listed() -> None:
    out = _flat(runner.invoke(app, ["erasure", "status", "--request-id", "x"]).output)
    assert "nova pii erasure-queue list (experimental)" in out


def test_the_module_text_labels_the_server_route_planned() -> None:
    from novafabric.cli import erasure

    for text in (erasure.__doc__ or "", erasure.erasure_request_cmd.__doc__ or ""):
        flat = _flat(text)
        assert "server route, which uses" not in flat
        assert "planned" in flat and "not implemented" in flat
        assert "cap-003 gate" not in flat  # the gate is crypto-shredding's, ADR-0210 D6


def test_the_group_help_does_not_promise_erasure() -> None:
    result = runner.invoke(app, ["erasure", "--help"])
    assert "NOT IMPLEMENTED" in result.output


def test_the_real_erasure_command_still_works() -> None:
    """The redirect must point somewhere real."""
    result = runner.invoke(app, ["pii", "erase", "--help"])

    assert result.exit_code == 0, result.output
    # It destroys the subject's DEK; what that erases is labelled by the claim
    # guard (tests/pii/test_erasure_claims_match_the_code.py).
    assert "destroy" in result.output.lower() and "dek" in result.output.lower()
