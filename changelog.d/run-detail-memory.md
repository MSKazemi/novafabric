---
section: Fixed
---

- **The dashboard run detail holds less memory for a record near the byte limit.** A single record of
  4,000,000 bytes of emoji text peaked at 6.2 times its size unpaged and 8.2 times paged; it now peaks
  at about 3.3 and 3.5 times. The response is unchanged.
