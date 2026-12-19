---
section: Security
---

- **Secret redaction now covers more of what a replay writes** (works today). The capture secret
  rules are applied to intervention check details, in `replay_result.yaml` and in the intervention
  capsule's `capsule.yaml`, and to replay schema-drift messages. `nova scan-secrets` also reads
  `replay_result.yaml` when the directory holds one. Only what the secret rules recognise is masked.
  Files written earlier are not rewritten: run `nova scan-secrets` on a replay directory to check it.
