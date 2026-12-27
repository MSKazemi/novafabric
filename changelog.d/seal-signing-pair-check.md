---
section: Fixed
---

- **`nova seal propose`, `approve` and `bypass` refuse a key and certificate that verification
  would refuse.** A private key that does not match the certificate, and an expired or
  not-yet-valid certificate, now exit 1 before anything is signed or stored;
  `POST /api/seal/{capsule_id}/bypass` answers 422. Earlier releases reported success. A
  certificate may start up to five minutes in the future, to allow for clocks that disagree;
  `nova policy sign` and `POST /api/policy/sign` allow the same. With a pinned CA bundle,
  verification still refuses such a certificate until its start time.
  Signing now refuses these certificates also where verification with `--insecure-self-signed`
  accepts them, so a development flow that signs with an expired certificate has to renew it.
