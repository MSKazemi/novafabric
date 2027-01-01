---
section: Changed
---

- `nova evidence sample-index` now checks each bundle's signer against the evidence trust list: a
  signer outside a configured list is refused, and the index records `signer_trust` (`anchored` or
  `unanchored`) for each sample with a bundle. Each bundle is opened once, so the digest and the
  verdict are of the same file.
