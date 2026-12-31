---
section: Security
---
- **Kubernetes runner (experimental): the workload pod gets no service account token unless you name an
  account** with `--runner-option service_account=...`. A workload that calls the Kubernetes API with
  the default account now has to name it. The pod's log is read up to the same cap as a local run
  (64 MiB); a longer one is cut and the capsule says the output is incomplete.
