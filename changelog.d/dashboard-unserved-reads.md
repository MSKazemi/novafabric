---
section: Fixed
---

- **The dashboard no longer calls routes that the server says it does not serve for its sidebar counts,
  suggestions and palette search (experimental).** The Holds and Incidents counts were requested on every
  view, and without the registry or incidents every palette search said it had failed, and Lineage showed
  an error instead of its graph. A bare "Not Found" from a server without the route now says that the
  server has no such route and that the releases may differ.
  A test now fails when the packaged dashboard names another release than the package.
