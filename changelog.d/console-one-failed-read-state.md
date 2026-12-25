---
section: Changed
---

- **The console says a failed read the same way in most views.** A read that failed is *Could not
  load …*, one the server refused is *Refused: …*, and data kept from an earlier read is *Stale: could not
  refresh …*, each with the server's reason and, where the view can ask again, a **Retry** button.
  Before, a refused read of the legal holds, the tokens and roles, the vocabularies or the runs of the compliance pickers
  looked like any other failure ([dashboard](docs/dashboard.md)).
- **A refused refresh removes what was on screen.** When the server answers a refresh with 401 or 403, the
  Admin, Holds, Lineage and Registry tabs now remove the tokens, holds, edges or assets they showed, because
  the reader may no longer see them. Panels that already did this for a 403 now do it for a 401 too. Any other
  failure keeps the earlier data and says *Stale*. A one-time token still open in Admin stays on screen.
