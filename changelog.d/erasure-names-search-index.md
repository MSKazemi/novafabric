---
section: Fixed
---

- **A delete or purge now says when indexed text may remain in the content-search index**
  (experimental). When the deleted capsule's own manifest, or another capsule's manifest, does not
  say which run it has, and rows that may be of the run stay in the `nova search` index,
  `not_erased` names `local-search-index`, and `nova capsule delete` and `nova retention apply`
  exit 4. `nova restore` reports the same store when it keeps such rows.
