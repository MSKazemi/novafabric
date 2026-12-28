---
section: Security
---

- **The policy gate of a protected label reads one file for every checker.** A relative
  `nova label protect --policy-ref` was stored as typed and read from the approver's current
  directory; it is now stored as an absolute path. An empty or blank `--policy-ref` (an unset
  shell variable) was accepted and then allowed moves with the built-in default; it is now
  refused. Upgrade step: a protection already stored with a relative or blank value refuses
  every move until you reject the pending move, run `nova label protect` with the absolute path
  of the policy and `--required-approvals` set to the current number (left out, it defaults to
  1), approve that protection change, and propose the move again.
- **Policy decisions on protected labels are audited.** Every allow and deny of
  `nova label approve-move` is written to the audit log, a refusal prints its `decision_id` for
  `nova policy explain`, and no move is applied when the entry cannot be written. As before, a
  refused `approve-move` still exits 0: read its output, not the exit code.
- **`nova policy sign` and `POST /api/policy/sign` store nothing they cannot stand behind.** A
  private key that does not match the certificate, and a certificate that is expired or not yet
  valid, are now refused instead of reported as signed.
