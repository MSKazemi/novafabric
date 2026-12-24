---
section: Fixed
---

- **The Go KMS keystore keeps the previous key when a cache refresh finds a new one.** The cache expires
  after 5 minutes and the rotation timer runs every hour, so a refresh usually sees a new key first. It
  dropped the old key, and `PreviousSigner` returned nothing in the 30-second overlap window. A later
  rotation that finds the key unchanged no longer replaces the previous key either. No NovaFabric binary
  uses this keystore yet.
