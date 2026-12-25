---
section: Fixed
---

- **`nova restore` and `nova rebuild-metadata-db` say what happened when the object store fails part-way** (works today,
  tested without a real store). In v0.122.0 these commands could not use an S3 store at all, so this concerns you only
  now that they can, or if you call the Python functions, which raised or asked the lost store again for every run.
  - `nova restore` of a manifest-only set reports each step that needs the store as failed, with a reason, does the other
    steps, such as the replay of recorded crypto shreds, and exits 1. A metadata database that cannot be written is a
    failed step as well.
  - A rebuild stops when two runs in a row get no answer, or when the store no longer accepts the login, and says how many
    runs were not rebuilt. A damaged or refused object stops only its own run. A run that cannot be read counts towards
    `--sample`. The text of a commit that cannot be parsed is not repeated in the result.
  - `nova restore --force` moves an older `nova-metadata-rebuild.db` aside and does not add to it, so runs that are not in
    the store do not stay in it.
