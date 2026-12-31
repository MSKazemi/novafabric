# Comparing two assessment cycles

**Status: experimental.** Signing a cycle is Python only (`novafabric.evidence.assessment_cycle`).
Comparing two is in Python and in the CLI, as `nova diff --cycles`. Both run offline.

If you assess an agent system every quarter or year, you can sign what you declare about
each period and compare two periods, with their Evidence Bundles verified first.

NovaFabric does not test your system for a certification body, issue certificates or submit
anything. The result is an internal comparison, not an audit result.

## Sign a cycle

```python
import json
from pathlib import Path

from novafabric.evidence.assessment_cycle import CycleManifest, sign_cycle
from novafabric.evidence.signing import LocalSigner

signed_q2 = sign_cycle(CycleManifest.model_validate(q2_data), LocalSigner(key_path))
Path("q2.json").write_text(json.dumps(signed_q2))
```

## Compare two cycles from the command line

Capture each run with the name your cycle file uses as `system_id`
(`nova capture --system-id demo-support-agent`, or `NOVAFABRIC_SYSTEM_ID`), so that the
comparison can check which system a bundle comes from. Choose a name that does not look like a
secret: a name that holds 64 lowercase hexadecimal digits in a row is refused at capture, also after
a prefix such as `model-` (`sha256:<hex>` is accepted). Then put the Evidence Bundles of each cycle in
a directory of their own, and give the public keys you
already trust: one for the cycle files and one for the bundles. A key counts only for the use you
give it for; if one signer signed both, give its key twice.

```bash
nova diff --cycles q1.json q2.json \
  --previous-bundles q1-bundles/ --current-bundles q2-bundles/ \
  --public-key signer.pub.pem --bundle-key signer.pub.pem
```

For two synthetic quarters, where the second adds a tool, revokes a permission and has a new
failure, with every run naming the system, it prints:

```text
Assessment cycles 2026-Q1 -> 2026-Q2 (demo-support-agent)
Standard: DEMO-STD/1.0/r1 -> DEMO-STD/1.0/r1
Internal comparison of signer-declared inventories. Not an audit result or a certification.
Changes: 4
  agents planner: permission_removed (refund)
  tools send_email: added
  evaluations case-1: new_failure (pass -> fail)
  remediations rem-1: added
Gaps: 0
Unknown or not comparable: 0
```

If a cycle file or a bundle does not verify, the command prints one `error:` line on stderr,
nothing on stdout, and exits `2`. In a bundle directory only `.zip` files are read; a `note:` line
on stderr names what else is there, for example `X.ZIP`. Options and exit codes:
[CLI reference](cli-reference.md#nova-diff---cycles-experimental).

## Compare two cycles from Python

```python
from novafabric.evidence.assessment_cycle import diff_cycles

diff = diff_cycles(
    signed_q1, [q1_bundle], signed_q2, [q2_bundle],
    trusted_cycle_signers=[cycle_public_pem],
    trusted_bundle_signers=[bundle_public_pem],
)
print(diff.render_text())
```

## What a cycle declares

System ID, period, standard ID and version, control-map revision, the SHA-256 of each
Evidence Bundle (`sha256:<hex>`), and optionally: agents (permissions, model, deployment
digest), tools, policies, approvals and third-party reports (digests only), evaluation
results, remediations and per-control coverage. Controls are identifiers only; do not copy
a standard's text. Leave a section out when you do not know it: it is reported as not
inventoried, never as unchanged.

`period_start` and `period_end` are moments, both included. Every run in a listed bundle has to
start and finish between them, by the times its signed `capsule.yaml` records. To cover all of
31 March, end the period at `2026-03-31T23:59:59.999999Z`, not at `2026-03-31T00:00:00Z`.

A signed cycle file leaves out every field you did not set, and `sign_cycle` refuses a manifest
too large to be read back.

## What is reported

- **Changes:** added or removed items, changed permissions, models, digests and outcomes,
  and new failures.
- **Gaps:** missing or unknown control coverage, expected third-party reports that are not
  there or have no digest, a report the earlier cycle expected and the later one neither expects
  nor supplies (`expected_report_dropped`), failures without an open remediation, and earlier
  failures that are not resolved: a case that fails again, as `fail` or `error` (`still_failing`),
  that was not run again (`failing_case_not_rerun`), or that the later cycle does not list, also
  when it lists no evaluation results at all (`failing_case_dropped`).
- **Unknown or not comparable:** missing sections or values, a different standard or
  control-map version (controls are then not compared), a control ID that only one cycle lists
  (`not_comparable`, never reported as added, removed or unchanged), results no bundle backs, a bundle
  reused from the earlier cycle, overlapping periods, one cycle ID in both files
  (`same_cycle_id_in_both`), and the ones in this table:

  | Kind | Reported when |
  |---|---|
  | `previous_bundle_scope_limited`, `current_bundle_scope_limited` | A bundle says that it leaves out runs its producer listed, or that an operator picked its runs. One that holds every run its producer listed is not reported |
  | `previous_seal_does_not_cover_everything`, `current_seal_does_not_cover_everything` | A bundle notes something its capsule's seal does not cover. `nova verify` prints the same notes |
  | `previous_bundle_names_no_system`, `current_bundle_names_no_system` | A run in a bundle names no system, so nothing checks that it is of this one. Runs captured without `system_id`, and every run captured by a release without the field |
  | `report_reused_from_previous_cycle` | A third-party report has the digest of a report of the earlier cycle, under the same or another name |
  | `time_between_periods_not_covered` | More than one second lies between the end of the earlier period and the start of the later one |

No comparison is returned if either manifest or any bundle fails verification, any signature
on a cycle file is not from a trusted cycle signer, a bundle holds a run outside its cycle's
period or does not date one, a run names another system than its cycle, a signer is not trusted, one of the keys you give is not an Ed25519
public key (even if another one verifies), the systems differ, or the cycles are out of order.

Text and JSON output write control characters in names as escapes.

## Limits

The inventories are what the signer declared. Only an evaluation result's `run_id` is
checked against the runs the bundles sign; its outcome is not re-derived. A `third_party`
source label is also a declaration, not proof of an external test. A run's `system_id` is a
declaration too: the signatures show who signed the capsule that says it, not that the run was
of that system. A run that names none is listed as unknown, so `--assert-no-regressions` exits
`2` for runs captured without it.
