---
section: Security
---

- **An API key whose stored roles are not a list of names is refused** (works today). `nova server` answers 401 and logs
  the key id. Before, roles of another JSON type could be read as role names, and text that is not JSON answered 503.
- **Error messages of two services are safer to show** (works today).
  - `nova lineage emit-openlineage` prints a receiver's answer on one line, without control characters, and shortens it.
  - An AWS KMS error leaves out the client's own text when the endpoint URL holds user info, a query or a fragment, or
    is malformed. For any other endpoint the error is unchanged.
