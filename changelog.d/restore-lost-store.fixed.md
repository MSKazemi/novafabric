---
section: Fixed
---

- **`nova restore` of a manifest-only set reports an object store that fails part-way** (works today). Once the first
  check had passed, a lost connection or a commit that could not be parsed ended the command in a traceback, and the
  replay of recorded crypto shreds did not run. The steps that need the store now fail with a reason, the other steps
  run, and the command exits 1. A metadata database that cannot be written is a failed step as well.
- **A rebuild of the metadata database stops when the object store no longer answers** (works today). `nova
  rebuild-metadata-db` and `nova restore` asked again for every run, each time with a timeout; they now say how many
  runs were not rebuilt. A store counts as lost when two runs in a row get no answer, or when it no longer accepts the
  login. A damaged or refused object stops only its own run. A run that cannot be read counts towards `--sample`. The
  text of a commit that cannot be parsed is no longer repeated in the result.
- **`nova restore --force` of a manifest-only set moves an older `nova-metadata-rebuild.db` aside** (works today). The
  rebuild added to that file, so runs that are not in the store stayed in it although the restore reported success.
