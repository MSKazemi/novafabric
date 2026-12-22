---
section: Fixed
---

- **The run reports stay bounded when there is no runs index.** Run history reads at most 2000
  capsules and says what it left out; its CSV is then named `run-history-partial.csv`. The CSV
  holds every run read, not only the first 1000. Cost burn, throughput and executive summary give
  no total over more than 2000 capsules and ask you to rebuild the runs index.
