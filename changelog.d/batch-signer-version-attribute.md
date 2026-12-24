---
section: Fixed
---

- **`novaseal_batch_signer` also rejects an unknown envelope version given in the `nova.envelope_version`
  attribute (experimental).** NovaFabric's own OTLP mapping puts the version there and only the payload in
  the body, but the processor read the body alone, so it signed and forwarded a record of any version.
  Such records are now dropped, logged and counted like the others.
