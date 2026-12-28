---
section: Fixed
---

- **`nova eval import-inspect` no longer gives different aggregate scores the same name.** A scorer
  with several `results.scores` entries (a dict-valued scorer, or several epoch reducers) now has them
  named apart, for example `rubric[harmfulness]/accuracy` and `match[max]/accuracy`, in JSON and
  `.eval` imports; a scorer with one entry keeps `<scorer>/<metric>`. For a capsule that was not
  sealed at import, `export-inspect` writes each imported entry back under its own name, scorer and
  reducer, with all its metrics in one entry; an aggregate NovaFabric computes itself is written as
  `<name>~computed` when that name is taken. A sealed capsule takes no import record, so its export
  names each entry by the score name and has no reducer: import before sealing. A capsule imported
  before keeps the names it has: import the log into a new capsule.
