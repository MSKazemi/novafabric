# Update pre-check advice, decision and outcome

**Status: experimental.** This is a technology preview: do not rely on it in production, and expect
the format to change. It is a Python API only; there is no `nova` command and no collector. Tested
on synthetic data only, not on a cluster or with Red Hat OpenShift Lightspeed or any other
advising tool. NovaFabric starts, approves and performs no upgrade.

## What is supported

| Item | State |
|---|---|
| Record format `0.1.0` | Read. `schema_version` may be left out, which means `0.1.0` |
| Any other `schema_version` | Refused: all three results are `unknown` |
| Python | 3.12 or later, as for NovaFabric itself |
| Capsule manifest | `capsule.yaml` or `capsule.json`, sealed or not, up to 16 MiB |
| OpenShift or Kubernetes versions | None tested. Version strings are compared as exact text, never parsed or ordered |
| Advising tools | None tested. No tool's own output format is read; your recorder writes the sections below |
| Collecting from a cluster | Not implemented |

If the vendor of an advising tool calls a feature a preview, recording its advice here does not
change that.

## The record

A recorder you write puts up to three separate sections into the capsule manifest, under
`extensions["io.novafabric.upgrade_precheck"]`, before the capsule is sealed:

```json
{
  "schema_version": "0.1.0",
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
computes the digest; the plan text is not stored. Write `"conditions": []` only when the tool reported
that it found none. When `conditions` is left out, it reads as not recorded and a reason says so. Text
values are at most 256 printable characters with no surrounding spaces. Store no credentials. Identities and object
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
| `decision` | `approved`, `rejected` | The same plan digest as the advice, an identity other than the advising source, a proof from another source than the advising one, an assessment time that is not later than the decision |
| `outcome` | `succeeded`, `failed`, `rolled_back` | Advice with an assessment time; observations newer than it, from another source than the advising one, that agree |

`succeeded` and `failed` refer to the target version. `rolled_back` needs an earlier observation
of the target version followed by a completed return to the starting version. One unreadable
observation makes the outcome `unknown`, and so do more than 1000.

All three are `unknown` when the capsule itself is refused: a missing, truncated or oversized manifest,
a symbolic link in the capsule, an incomplete capture, a manifest without a run id, or an invalid seal.
`reasons` names which. A section the reader does not know is ignored and named there too.

## Limits

- `approved` and `succeeded` together do not show that the approved plan is what was run. The
  executed command is not recorded.
- Sources, identities and times are what the recorder wrote. Different source names do not show
  independent systems, and the proof reference is not looked up.
- `seal: valid` means the capsule was not changed after sealing; it does not check who signed it
  (use `nova verify` with your trusted key). With `seal: absent` anyone could have edited it,
  and a manifest cut where it still parses cannot be told from a shorter record.
