# SCITT signed statements (experimental)

An [Evidence Bundle](concepts.md) can be described by a **Signed Statement** as defined by the
IETF SCITT architecture ([RFC 9943](https://www.rfc-editor.org/rfc/rfc9943.html)): a COSE_Sign1
message ([RFC 9052](https://www.rfc-editor.org/rfc/rfc9052.html)) whose protected header names an
issuer and a subject.

> **Status: experimental.** Library API only; there is no CLI command. NovaFabric builds and
> verifies the Issuer's Signed Statement offline. It does **not** register statements with a
> Transparency Service and does **not** verify Receipts. Interoperability with third-party SCITT
> or COSE implementations has not been tested yet.

## Use

```python
from pathlib import Path

from novafabric.envelopes.scitt import sign_evidence_bundle, verify_signed_statement
from novafabric.evidence.signing import LocalSigner

signer = LocalSigner(Path("signing.key"))
statement = sign_evidence_bundle(
    Path("bundle.zip"), signer, issuer="https://issuer.example"
)
Path("bundle.scitt.cose").write_bytes(statement)

verify_signed_statement(
    statement, public_pem=signer.public_pem, bundle_path=Path("bundle.zip")
)
```

Verification needs a public key you obtained out of band. The statement carries only a key
identifier, so it never vouches for its own key. The `issuer` string is self-asserted.

## What is in the statement, and what stays by reference

Protected header:

| COSE label | Value |
|---|---|
| 1 `alg` | `-19` (Ed25519, [RFC 9864](https://www.rfc-editor.org/rfc/rfc9864.html)); `-8` (EdDSA) on request, for older verifiers |
| 3 `content type` | `application/vnd.novafabric.evidence-bundle-reference+json` |
| 4 `kid` | the signer's key id (SHA-256 of its public key PEM), as bytes |
| 15 `CWT Claims` | `iss` as given; `sub` defaults to `urn:novafabric:evidence-bundle:<bundle_id>` |

Payload (JSON):

| Field | Source |
|---|---|
| `type` | `https://novafabric.io/scitt/evidence-bundle-reference/v0` |
| `bundle_id`, `manifest_hash` | the bundle's `manifest.json` |
| `bundle_sha256` | digest of the bundle ZIP file |
| `subjects[]` | `run_id` and `capsule_hash` of each Run Capsule in the bundle |
| `bundle_signer_fingerprints` | keys that signed the bundle's own attestations |
| `bundle_members_signed` | whether the bundle's members statement covers every member |

**By reference only** (never in the statement): prompts, model responses, tool calls, inputs,
outputs, environment, lineage and every other capsule file. A Transparency Service that registers
the statement learns the identifiers and digests above and nothing else. Run ids are identifiers
you chose or NovaFabric generated; check that they carry nothing sensitive before registering.

A statement is made only for a bundle that passes its own verification recipe.

## A note on names

A NovaFabric **Run Capsule** is the directory that records one run. Individual IETF submissions
use similar words for different things; in particular the "Agent Action Capsule" of
`draft-mih-…-agent-action-capsule` is not a Run Capsule, and NovaFabric does not implement that
draft. Those drafts are individual submissions, not IETF standards.
