# Importing an identity provider's delegation token

**Status: experimental.** Python API only (`novafabric.trust.delegation_import`); there is no
CLI command, and nothing writes the result into a capsule or an Evidence Bundle for you.

An identity provider can issue a signed JWT that says one party acts for another (the
`act` claim of RFC 8693). NovaFabric can check such a token offline and use it as the
start of a [delegation chain](developer-guide.md): the user authorised the agent in the
token, and the agent signed any further hops itself.

```python
from novafabric.trust.delegation_import import TrustedIssuer, verify_token_delegation

anchor = TrustedIssuer(
    issuer="https://idp.example.test",
    audience="https://tools.example.test",
    keys={"2026-01": issuer_public_key_pem},
)
result = verify_token_delegation(
    token,
    trusted_issuers=[anchor],
    chain=chain,                   # optional: hops signed by the token's actor
    actor_keys=[agent_principal],  # the Ed25519 key you pin for that actor
    at=run_started_at,             # default: now
)
record = result.imported.model_dump()  # claims and a token digest, not the token
```

## What is accepted

- A compact signed JWT of at most 16 KiB with a `kid`, signed with `EdDSA` (Ed25519),
  `ES256` or `RS256` (2048 bits or more) by a key you pinned for that issuer and audience.
- Claims `iss`, `aud`, `sub`, `exp`, `act.sub`, and `scope` (space-separated) or `scp`.
  `nbf` and `iat` are honoured when present.
- With a chain: no hop may hold a scope the token did not grant, or expire after it.

Anything else raises `DelegationTokenError` (a chain fault may raise its parent,
`DelegationError`). Key URLs and keys carried inside the token are ignored, and NovaFabric
never fetches keys from the network.

## What a pass does not show

- **Not that the token was used for this run.** The record says `run_binding: not_proven`.
- **Not that the token was not revoked.** No revocation source is consulted
  (`revocation: not_checked`).
- **Not that an old key was good at that time.** The keys are the ones you pin now.
- **Prior actors** (nested `act`) are what the issuer wrote. They carry no authority.
- The record contains identifiers such as `sub`, which may be personal data. Treat it
  like any other capsule content before you store or share it.
