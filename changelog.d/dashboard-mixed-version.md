---
section: Fixed
---

- **An older server is no longer said to lack features it has** (experimental): on a server whose API
  contract is older than a feature's name, such as 0.122.0, the version notice says that the server
  cannot report the feature, not that it does not serve it.
- **A dashboard page left open across a server upgrade says so** (experimental): a view that can no
  longer be loaded asks for a page reload. Before, it showed the browser's error and a button that
  could not help.
