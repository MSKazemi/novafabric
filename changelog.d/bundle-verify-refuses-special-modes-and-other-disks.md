---
section: Security
---

- **Evidence Bundle verification refuses a member with a setuid, setgid or sticky mode.** `nova verify`, `nova serve` and the browser verifier now refuse a bundle whose directory gives a member one of those mode bits. Extraction tools that honour modes act on them, and they changed no signed content, so a bundle altered this way used to verify. Bundles written by NovaFabric carry none and verify as before; the file permissions rwx are still not checked. [Browser verifier](docs/browser-verifier/README.md).
