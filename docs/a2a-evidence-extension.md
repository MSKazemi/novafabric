# Agent Card evidence extension (experimental)

An [A2A](https://a2a-protocol.org/latest/specification/) Agent Card is an agent's own description of
itself. This optional extension lets a card name one [Evidence Bundle](concepts.md), so that a reader
has something to check.

> **Status: experimental (v0).** Library API only; there is no CLI command. The format is NovaFabric's
> own. It is not part of the A2A specification and has not been submitted to any extension registry.
> It was written against A2A v1.0.1 and has not been tested with other A2A implementations.

## The entry

One object in the card's `capabilities.extensions`:

```json
{
  "uri": "https://novafabric.ai/a2a/evidence/v0",
  "description": "Names a NovaFabric Evidence Bundle by digest. This is a claim: obtain the bundle and verify it with a signer key you already trust.",
  "params": {
    "bundle_sha256": "sha256:<64 lowercase hex digits>",
    "bundle_url": "https://agents.example.com/evidence/bundle.zip"
  }
}
```

| Field | Meaning |
|---|---|
| `uri` | Identifies the extension. It is compared as a string; no page is served there today. A breaking change gets a new URI. |
| `params.bundle_sha256` | SHA-256 of the bundle ZIP file. Mandatory. |
| `params.bundle_url` | Where to get the bundle. Optional. |

`required` is left out, which means false. An entry marked as required is refused.

`bundle_url` must be an https address with a public DNS name. A user name, a password, a query, a
fragment, a `;`, an IP address, a local host name and text that looks like a secret are refused, by the
builder and by the reader. So is `name=value` in the path if the name is that of a credential, such as
`token=`, also when it is percent-encoded, and a URL that is percent-encoded five times or more. A local
host name is one without a dot, or one that ends in `.local`, `.localhost`, `.localdomain`, `.internal`,
`.intranet`, `.private`, `.corp`, `.home`, `.home.arpa` or `.lan`. No name is looked up, so another name
can still lead to a private address. The secret check is pattern matching, so read the address yourself before you publish the card.

## Use

```python
from pathlib import Path

from novafabric.a2a.evidence_extension import (
    build_evidence_extension,
    read_evidence_extension,
    verify_evidence_claim,
)

# Publisher: add the entry to your card (a dict) before you sign it.
entry = build_evidence_extension(
    Path("bundle.zip"), bundle_url="https://agents.example.com/evidence/bundle.zip"
)
card["capabilities"].setdefault("extensions", []).append(entry)

# Reader: what does the card claim?
claim = read_evidence_extension(Path("agent-card.json").read_bytes())

# Reader: check a copy of the bundle, with a key obtained out of band.
if claim is not None:
    result = verify_evidence_claim(
        claim, Path("downloaded.zip"), trusted_public_pems=[Path("signer.pub").read_bytes()]
    )
```

`build_evidence_extension` refuses a bundle that does not pass its own verification.
`read_evidence_extension` returns `None` when the card does not use the extension, and raises
`EvidenceExtensionError` when the card or the entry is malformed. It accepts at most 1 MiB and 256
extensions, and ignores `params` it does not know.

## What a claim does not prove

- **The entry alone proves nothing.** Reading it does not fetch or check a bundle. NovaFabric never
  downloads `bundle_url`; if you do, treat it as an address chosen by a stranger.
- **You need a signer key from another source.** Anybody can sign a bundle and name it in a card, so
  `verify_evidence_claim` refuses to run without a trusted key.
- **Nothing ties the bundle to the agent.** A card can name somebody else's genuine bundle. Compare
  `result.manifest["subject"]` with the run you expected.
- **An older bundle can have members that no signature covers.** Check `result.fully_verified`.
- **The card's own signature is not checked here.**
