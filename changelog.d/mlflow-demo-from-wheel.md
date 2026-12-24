---
section: Changed
---

- **The offline MLflow demo runs from an installed package** (experimental).
  [Its page](examples/mlflow-demo/README.md) now installs NovaFabric in a new environment and shows how to
  look at the capsules; the demo says whether every step was as expected, exits 1 if not, and reports
  how long each step took. `integrations/mlflow/live/demo_from_wheel.py` runs it from a built wheel
  outside the checkout, and every command of the page as written.
