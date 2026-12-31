---
section: Fixed
---
- The experimental Ray Serve and Ray Train adapters cut a long value (a model id a caller sent, a
  checkpoint or dataset reference) to length before the secret rules saw it, so a key lying across
  the cut could be stored in part. A value that has to be cut is now redacted first.
