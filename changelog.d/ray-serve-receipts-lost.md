---
section: Added
---

- **Ray Serve receipts say how many were lost (experimental).** Each receipt has `receipts_lost`: the
  number of requests of that replica whose receipt was dropped or could not be written so far. Before,
  only a log warning told you. The [page](docs/integrations/ray-serve.md#cost-and-limits) says how to
  add them up and has the measured rates.
