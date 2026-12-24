---
section: Fixed
---

- **Commands run at the same time no longer duplicate or lose stored records.** Two submits of one annotation item
  could both append its human scores, although only one completed the item. Concurrent `nova server scim-map-group`
  edits could drop each other's mappings (they now take turns through a `<config>.lock` file beside the config and
  replace the config in one step). Concurrent registrations of one score config name could fail with a database
  integrity error. A promotion proposal or approval whose write stopped part way was left truncated.
