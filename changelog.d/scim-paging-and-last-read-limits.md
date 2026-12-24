---
section: Fixed
---

- **SCIM lists are paged and bounded** (works today). `GET /scim/v2/Groups` now takes `startIndex` and
  `count` as `/Users` does, and applies `filter` (`eq` on `displayName` or `externalId`), which it
  ignored before: an unsupported filter is now a 400. **Both lists return at most 200 resources, also
  without `count`**, the number `ServiceProviderConfig` already advertised; a client that read all
  users in one request must ask for the next page. A very large `startIndex` is an empty page instead
  of a 500.
- **Shared `nova serve`: redact, score submission, validate-distributed and knowledge-graph ingest
  answer 413 for a run over the read limits** (works today), naming the limit and the setting. An ISO
  42001 export keeps only the run id and asset name of each run, and is refused when those are over the
  byte limit together. A local server has no limit unless one is set.
- **More answers say when rows are left out** (works today): lineage provenance, blast radius and
  replay chain and the role list on `nova serve`, and the replay chain and a workspace's memberships on
  `nova server` stop at 10,000 rows with a truncated marker. A replay chain with many paths no longer
  makes the server walk all of them.
