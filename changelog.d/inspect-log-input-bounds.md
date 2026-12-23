---
section: Fixed
---

- **Importing an Inspect log now bounds the input** *(experimental)*. `nova eval import-inspect`
  refuses a log that is not a regular file, is over 256 MiB or is nested more than 512 levels, and
  the `.eval` importer applies the same nesting limit to each member it parses. A sample's `scores`
  that is not an object is now named under `omitted` instead of disappearing.
