---
section: Changed
---

- **The topology viewer is type-checked with TypeScript 7.1.** Build-time only; the built bundle is
  byte for byte the same. The TypeScript SDK stays on TypeScript 5: its type generator,
  `openapi-typescript`, does not run on a newer compiler and gets no more updates.
