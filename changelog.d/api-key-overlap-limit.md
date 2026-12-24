---
section: Fixed
---

- **An API key overlap window over 100 years is refused** (works today). A huge
  `NOVA_API_KEY_ROTATE_OVERLAP_S` passed the start check, and then every rotation failed with an
  internal error. `nova server start` now warns about it, a rotation answers `400`, and `nova server
  api-key rotate`, `--overlap-seconds` included, exits `2`. No key is rotated.
