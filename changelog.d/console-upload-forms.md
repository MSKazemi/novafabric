---
section: Added
---

- **The Commands tab can run the checks of a file you hold** *(experimental)*. On a server started with
  `nova serve --experimental --console-read`, the forms of `a2a-card verify`, `assure-alarm check`,
  `assure-impact report`, `assure-run check`, `passport verify`, `mcp card validate`,
  `eval dataset-version verify`, `replay-equivalence check`, `insurance sla verify`,
  `insurance coverage check`, `assure-baseline verify`, `eval suite-chain verify`, `safety-case verify` and
  `evidence runai verify` take the files in the browser. A file over its size cap, or one that holds the text
  `PRIVATE KEY`, is not sent; a key in another format (DER, PKCS#12, JWK, UTF-16) is not detected.
