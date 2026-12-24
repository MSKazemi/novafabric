---
section: Security
---

- **The approval check no longer quotes a stored envelope that nothing has vouched for** (works today).
  `POST /api/seal/{capsule_id}/verify` (`nova serve`) and `POST /v0/seal/{capsule_id}/verify` (`nova server`)
  repeated the `payloadType` of a proposal, approval or policy, a number in a proposal that has no canonical
  JSON, and the subject of an untrusted expired certificate. They now name the problem and an error reference;
  verdicts and exit codes are unchanged. The full reason is in the server log, and the CLI still prints it.
