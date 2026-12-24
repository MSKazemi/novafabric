---
section: Added
---

- **The topology viewer now says when the server does not match it** *(experimental)*. It reads
  `GET /api/version` once and shows a notice when the API contract MAJOR differs, or the server
  lacks the stream protocol or a data format the viewer decodes. Nothing is blocked, and a server
  whose answer cannot be read gets no notice.
