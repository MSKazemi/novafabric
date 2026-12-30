---
section: Fixed
---

- **Console: the sidebar drops its counts while the server is unreachable** (experimental).
  Numbers such as open incidents, read before an outage, stayed beside their views. They are
  now removed, and read again when the server is back. When the restarted server no longer
  knows the sign-in, they are not read: the view's next request asks for the token, as before.
