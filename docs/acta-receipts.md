# Veritas Acta receipts (experimental)

An [Evidence Bundle](concepts.md) can be referred to by a signed receipt in the format of
[`draft-farley-acta-signed-receipts-04`](https://datatracker.ietf.org/doc/draft-farley-acta-signed-receipts/04/),
so that tools that read that format can check NovaFabric's signature.

> **Status: experimental.** Library API only; there is no CLI command. The format is an individual
> IETF Internet-Draft: it is not endorsed by the IETF, it can change, and this page tracks revision
> 04 only. On 2026-12-26, on main at `32371c5cee6`, `scripts/acta_independent_verify.py` with
> `@veritasacta/verify` 0.11.1 accepted the receipt and refused a changed payload, signature, `kid`
> and another key ([the verifier is by the draft's author](#checking-with-another-verifier)).

## Use

```python
from pathlib import Path

from novafabric.envelopes.acta import export_evidence_bundle_receipt, verify_receipt
from novafabric.evidence.signing import LocalSigner

signer = LocalSigner(Path("signing.key"))
receipt = export_evidence_bundle_receipt(Path("bundle.zip"), signer)
Path("bundle.acta.json").write_bytes(receipt)

verify_receipt(receipt, public_pem=signer.public_pem, bundle_path=Path("bundle.zip"))
```

Verification needs a public key you obtained out of band. The receipt carries only a key
identifier, so it never vouches for its own key.

## What is in the receipt

The envelope shape of the draft: `payload` and `signature` (`alg` `EdDSA`, `kid`, `sig` as
lowercase hex), with an Ed25519 signature over the RFC 8785 canonical bytes of `payload`.

| Payload member | Source |
|---|---|
| `type` | `novafabric:evidence-bundle` |
| `issued_at` | the time of export, UTC |
| `issuer_id` | the signer's key identifier, equal to `signature.kid`; self-asserted |
| `bundle_id`, `manifest_hash` | the bundle's `manifest.json` |
| `bundle_sha256` | digest of the bundle ZIP file |
| `subjects[]` | `run_id` and `capsule_hash` of each Run Capsule in the bundle |
| `bundle_signer_fingerprints` | keys that signed the bundle's own attestations |
| `bundle_members_signed` | whether the bundle's members statement covers every member |

Prompts, responses, tool calls and other capsule content are not in the receipt. A receipt is made
only for a bundle that passes its own verification recipe.

## What it is not

The draft defines one receipt type of its own, the access-decision receipt
(`protectmcp:decision`). NovaFabric does **not** emit it: an Evidence Bundle records no policy
decision, and none is invented. A NovaFabric receipt uses a namespaced type, which the draft
allows. A tool that only understands decision receipts can check the signature but has no use for
the payload.

## What `verify_receipt` checks

It checks an envelope-shape `EdDSA` receipt under your key, refuses a repeated JSON member name,
and, when `issuer_id` is present, requires it to equal `signature.kid`. With `bundle_path` it also
verifies the bundle and compares every referenced member. It raises `ActaUndecidableError` when a
check could not run and `ActaError` when a check failed.

It is not a conforming verifier in the draft's sense. It does not check the flat receipt shape,
`previousReceiptHash` chain links, key validity windows (so it says nothing about whether the key
was valid at `issued_at`), evidence entries, `ES256` or `ML-DSA-65`, and it refuses a payload that
carries a key.

## Checking with another verifier

The author of the draft publishes a verifier,
[`@veritasacta/verify`](https://github.com/VeritasActa/verify) (Apache-2.0). It shares no code with
NovaFabric, but it is not independent of the draft: both have the same author.

`scripts/acta_independent_verify.py` (experimental, in the source repository) downloads release
0.11.1 and its dependencies, refuses an archive whose SHA-512 is not the pinned one, captures a run
and signs a receipt for its bundle. The verifier must accept that receipt, and must refuse it with a
changed payload, signature or `kid`, or under another key. The script runs third-party code, so use
a disposable machine; it needs Node 18 or later.

```bash
uv run python scripts/acta_independent_verify.py
```

The status note above gives the result of a run. That release describes itself as following
revision 03 of the draft, with some checks from the revision 04 text; a pass shows that it accepts
the signature and envelope, not that it knows the `novafabric:evidence-bundle` type or compared the
receipt with the bundle.

## Not covered

- No decision receipts from tool-permission events, approvals or gateway records.
- No receipt chaining.
- No JWK Set export of the public key; a third-party tool needs the key in the form it accepts.
