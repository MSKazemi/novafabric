---
section: Added
---

- **A static Evidence Explorer page, as source (experimental, not published).**
  `examples/hf-static-space/` holds one self-contained HTML page for looking inside two synthetic
  recorded runs: step timelines, a structural diff with the first divergence, an evidence glossary, a
  SHA-256 checksum lab and the verbatim output of the real `nova verify` (exit 0 and, after a one-byte
  edit, exit 1) and `nova diff`. It needs no server, login or network (`default-src 'none'`). It is
  **not** a signature verifier and says so; no Hugging Face Space has been created or uploaded. A
  builder regenerates the fixtures with the real CLI in an isolated sandbox, and
  `tests/test_example_hf_static_space.py` pins the claims.
