---
section: Fixed
---

- **The dashboard now says when the server cannot fill the Runs aggregate strip or the Home evidence counts**
  *(experimental)*: on a server that does not serve `analytics` or `evidence`, the strip showed a raw request error
  and the counts a bare dash. Both now name the server's release, the missing capability, the dashboard's release
  and how to upgrade, and do not call the absent route.
