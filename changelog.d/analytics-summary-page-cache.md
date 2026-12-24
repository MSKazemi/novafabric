---
section: Changed
---

- **`GET /api/analytics/summary` reads far fewer database pages in a large runs index.** Its
  connections now use a page cache of up to 16 MB. With 100,000 runs stored out of date order, a
  request whose totals are already cached read a page about 198,000 times; it now reads about 5,600.
  The answer is the same.
