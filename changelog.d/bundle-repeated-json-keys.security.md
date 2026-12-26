---
section: Security
---

- **Evidence Bundle verification refuses a JSON object that names a key twice** (works today).
  Two readers could keep different values, so what was verified might not be what another tool
  shows. `nova verify`, the server routes and the
  [browser verifier](docs/browser-verifier/README.md) now fail such a bundle. Bundles written by
  earlier releases verify as before. The evidence detail route and the finance retention export no
  longer read such a document either.
