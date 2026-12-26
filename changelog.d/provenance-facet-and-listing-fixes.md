---
section: Fixed
---

- **`nova provenance show`, `verify`, `output` and `watermark show` no longer read a damaged facet as none** (experimental).
  A `media_provenance` or `watermark_presence` facet that is in the capsule and is malformed now exits `2` and names
  the field. It exited `0` and said that the capsule carried no facet. The same now holds when `facets` itself is
  not a mapping, also for the console read operations (HTTP 422).
- **`nova aibom validate` gives a bounded answer.** At most 100 errors, with a count of the others, and a long value
  of the document is cut in each. The console read operation also stops at its time limit and validates one document
  at a time (HTTP 429 meanwhile).
- **`nova prompt list` no longer fails on one incomplete registry record.** It is left out, with a warning. Listing
  all prompts also reads the registry once instead of once per prompt.
