---
section: Security
---
- Release checks are stricter: an image scan report that lists nothing scanned is refused; the
  Compose bundle check reads every way of writing a `ports` entry; and the published Helm chart
  must hold nothing outside its own directory, with only the two top-level `Chart.yaml` files
  compared by their metadata.
