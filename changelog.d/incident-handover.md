---
section: Added
---

- **`nova incident handover` signs which Evidence Bundles belong to an incident (experimental).** It
  writes a DSSE envelope with the incident record (without its title or history), each bundle's
  SHA-256 and run ids, and the linked runs with no bundle. It says who signed each bundle: with an
  evidence trust list, a bundle signed by another key is refused; without one, bundles are marked
  `unanchored`. Check it with `nova verify-envelope`. It states no cause, and the signature does not
  show that the record is true or that the evidence is complete.
