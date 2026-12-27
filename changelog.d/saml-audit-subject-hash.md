---
section: Security
---

- **SAML audit records name the subject by a hash (experimental, off by default).** The record of a
  verified sign-in held the subject, often an email address, as it came from the identity provider. It
  now holds a SHA-256 of it in `sub_hash` and `actor_token_fp`; `args.subject` and `args.roles` are
  replaced by `args.sub_hash` and `args.mapped_roles`. Records already written are not changed.
- **Rejected SAML assertions are recorded** with a reason code and no identity data beyond the hash,
  at most a fixed number per hour for each server process. A later record counts the ones left out,
  and those whose write failed. A signed assertion with a malformed time is counted with the verified
  rejections, not with the unsigned ones.
- **SAML checks and requests are stricter and better formed.** Every `AudienceRestriction` of an
  assertion must now name this server, a `DOCTYPE` is refused wherever it stands before the root
  element, and the sign-in request is valid XML when a configured URL holds `&`.
