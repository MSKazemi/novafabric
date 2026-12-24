---
section: Fixed
---

- **An expired session ends in every dashboard view** (experimental): the compliance exports, the
  Home cost and health cards and the run costs now go back to the connect form when the server no
  longer accepts the sign-in, as every other view did. One refused route still does not end it.
- **An unhandled server error carries the security headers** (experimental): the 500 of `nova serve`
  and `nova server` has the same headers as any other answer. Its body is unchanged and names no cause.
