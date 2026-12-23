# Comparing two assessment cycles

**Status: experimental.** Python API only (`novafabric.evidence.assessment_cycle`); there is
no CLI command. It runs offline.

If you assess an agent system every quarter or year, you can sign what you declare about
each period and compare two periods, with their Evidence Bundles verified first.

NovaFabric does not test your system for a certification body, issue certificates or submit
anything. The result is an internal comparison, not an audit result.

```python
from novafabric.evidence.assessment_cycle import CycleManifest, diff_cycles, sign_cycle
from novafabric.evidence.signing import LocalSigner

signed_q2 = sign_cycle(CycleManifest.model_validate(q2_data), LocalSigner(key_path))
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

## What is reported

- **Changes:** added or removed items, changed permissions, models, digests and outcomes,
  and new failures.
- **Gaps:** missing or unknown control coverage, expected third-party reports that are not
  there, failures without an open remediation, and dropped failing cases.
- **Unknown or not comparable:** missing sections or values, a different standard or
  control-map version (controls are then not compared), a control ID that only one cycle lists
  (`not_comparable`, never reported as added, removed or unchanged), results no bundle backs, a bundle
  reused from the earlier cycle and overlapping periods.

No comparison is returned if either manifest or any bundle fails verification, a signer is
not trusted, the systems differ, or the cycles are out of order.

## Limits

The inventories are what the signer declared. Only an evaluation result's `run_id` is
checked against the runs the bundles sign; its outcome is not re-derived. A `third_party`
source label is also a declaration, not proof of an external test.
