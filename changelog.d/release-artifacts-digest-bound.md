---
section: Security
---
- The release workflows now record the digest of the release manifest, the Compose bundle and the
  Python distributions in the job that makes them, and refuse to sign or publish a file that has
  changed since. Later jobs of a run execute the release and share its artifact store.
