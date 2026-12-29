---
section: Security
---
- **Saved views (experimental) neither read nor write a view file that is a link.** `nova view
  save` (and saving from the dashboard) wrote through a link in the views directory, which can
  come with a cloned project: the save created or replaced a file outside the directory. It is
  now refused, also with `--force`, and a view file is replaced as a whole, keeping its
  permissions. `nova view list`, `show`, `run` and `nova trend --view` no longer follow a linked
  view file; if you linked shared views into the directory, copy the files instead. A views
  directory that is itself a link is still followed.
