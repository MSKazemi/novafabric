---
section: Fixed
---

- **Console: the lineage graph names every kind of relationship.** `depends_on`,
  `migration_source`, `member_of_session`, `read_memory` and `wrote_memory` edges were drawn with
  no colour of their own and no label. A `produced_by` edge was labelled `produced`, which read
  as the reverse of the arrow it was on; it now carries its recorded name.
