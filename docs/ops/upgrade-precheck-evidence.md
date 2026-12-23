# Update pre-check advice, decision and outcome

**Status: experimental.** A Python API only; there is no `nova` command and no collector. Tested
on synthetic data only, not on a cluster or with Red Hat OpenShift Lightspeed or any other
advising tool. NovaFabric starts, approves and performs no upgrade.

A recorder you write puts up to three separate sections into the capsule manifest, under
`extensions["io.novafabric.upgrade_precheck"]`, before the capsule is sealed:

```json
{
  "advice": {
    "source": "precheck-tool",
    "plan_digest": "sha256:<64 hex digits of the proposed plan>",
    "assessed_at": "2026-01-01T10:00:00Z",
    "from_version": "5.0.1",
    "target_version": "5.0.2",
    "conditions": [{"kind": "ClusterOperator", "name": "ingress", "condition": "Degraded"}]
  },
  "decision": {
    "verdict": "approved",
    "plan_digest": "sha256:<the same digest>",
    "decided_by": "admin-a",
    "decided_at": "2026-01-01T11:00:00Z",
    "proof": {"source": "change-tickets", "reference": "CHG-1"}
  },
  "observations": [
    {
      "source": "clusterversion-export",
      "observed_at": "2026-01-01T12:00:00Z",
      "version": "5.0.2",
      "state": "Completed"
    }
  ]
}
```

`advice.source_version` and `observations[].resource_version` are optional. `plan_digest()`
computes the digest; the plan text is not stored. Store no credentials. Identities and object
names can be sensitive.

```python
from pathlib import Path

from novafabric.evidence.upgrade_precheck import read_upgrade_precheck

report = read_upgrade_precheck(Path("capsule-dir"))
print(report.seal, report.advice, report.decision, report.outcome, report.reasons)
```

## Results

Each fact is established on its own; anything else is `unknown`, with a reason.

| Field | Values | Needed for a value other than `unknown` |
|---|---|---|
| `advice` | `recorded` | A well-formed advice section |
| `decision` | `approved`, `rejected` | The same plan digest as the advice, an identity, a proof from another source than the advising one, not dated before the assessment |
| `outcome` | `succeeded`, `failed`, `rolled_back` | Advice with an assessment time; observations newer than it, from another source than the advising one, that agree |

`succeeded` and `failed` refer to the target version. `rolled_back` needs an earlier observation
of the target version followed by a completed return to the starting version. One unreadable
observation makes the outcome `unknown`. An invalid seal makes all three `unknown`.

## Limits

- `approved` and `succeeded` together do not show that the approved plan is what was run. The
  executed command is not recorded.
- Sources, identities and times are what the recorder wrote. Different source names do not show
  independent systems, and the proof reference is not looked up.
- `seal: valid` means the capsule was not changed after sealing; it does not check who signed it
  (use `nova verify` with your trusted key). With `seal: absent` anyone could have edited it.
