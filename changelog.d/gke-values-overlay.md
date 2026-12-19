---
section: Added
---

- **Optional GKE values overlay for the Helm chart, and IAM notes for the Compute Engine example
  (experimental, not run on Google Cloud).** `deploy/helm/novafabric/values-gke.yaml` layers on
  `values-production.yaml`: it names the `standard-rwo` disk class and keeps the Service
  `ClusterIP` with no Ingress. The chart README gives install and cleanup commands, and the
  Compute Engine example lists the roles for whoever applies it. Both are checked offline only.
