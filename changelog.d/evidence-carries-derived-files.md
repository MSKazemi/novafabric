---
section: Added
---

- **`nova export-evidence --include-derived` carries three post-seal files in the bundle
  (opt-in).** `c2pa-manifest.json`, `aibom.json` and `system-card.intoto.json`, when added after
  sealing, are placed under `derived/`. With the flag, each of the three that ships must be UTF-8
  JSON and pass a secret scan of its text, its decoded strings, the payload of a signed (DSSE)
  envelope and JSON held in a string. A file that cannot be opened that way refuses the export,
  as does a finding, or a string that names `payloadType` or holds `\u` escapes and is not JSON
  from end to end.
  Carried files are listed as not covered by the seal and named with their digests in the signed
  run statement; `nova verify` checks each one against that statement. The default export is
  unchanged.
