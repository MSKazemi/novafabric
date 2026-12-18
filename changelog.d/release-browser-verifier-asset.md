---
section: Added
---

- **Release process (planned for v0.114.0):** the GitHub Release attaches the offline browser verifier,
  `bundle-verifier.html`, built from the tagged commit, with `bundle-verifier.html.sha256`
  (`<hex>  bundle-verifier.html`, `sha256sum -c` compatible), so users can check the page they run.
  The hash file is not signed. No release carries these assets yet.
