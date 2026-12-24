---
section: Added
---

- **A capsule can name the MLflow registered model version a run used (experimental, Python API only).**
  `novafabric.interop.mlflow_registry` reads a version by number or through an alias and records it in
  the optional `facets.model_provenance.registered_models`. An alias is always kept with the version
  it named, and is refused when it was read after the run finished. The creation time is kept too, so
  that a model made again under the same number is noticed. Credentials in the registry URI are not
  recorded, and a redirect is refused. The entry is the caller's statement, not proof of execution. See
  [MLflow registered models](docs/integrations/mlflow-registry.md).
