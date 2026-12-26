---
section: Fixed
---

- **The Ray Serve example starts when it runs under `uv run`** (experimental). Ray started each
  replica with `uv run` too, so none started where `uv` was not on the path. The example now pins
  Ray in its own `requirements.txt` (NovaFabric does not depend on Ray), and its
  [README](examples/ray-serve-capture/README.md) records a run from a built wheel without a
  network, with the latency figures.
