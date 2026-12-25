---
section: Added
---

- **The Runs saved views bar shows what a saved view stores (experimental).** A small arrow
  next to a view's name opens its record, as `nova view show <id>` prints it: id, name,
  description, tags, dates, hash and the stored query. It also says whether the run list can
  apply the view and, when it cannot, why; that reason used to be only in a tooltip, which a
  keyboard or touch user could not read. It sends no request. The controls of a view (its
  name, the arrow and the delete button) are now at least 24 x 24 px. The display settings, the
  creator and the file stay in the CLI. `nova view show` is counted as on a screen, marked
  limited, in the command coverage.
