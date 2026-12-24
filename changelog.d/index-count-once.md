---
section: Changed
---

- **The runs index is counted only where the total is used.** The run-history CSV no longer
  counts every matching run again for each 1,000 rows, a text search whose matches end on
  the first page compares each command once instead of twice, and "is there an index?" reads
  one row instead of all of them. The rows and the totals are the same.
