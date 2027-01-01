---
section: Security
---
- Release checks are stricter: an image scan report that lists nothing scanned is refused; the
  Compose bundle check also reads a `ports` list indented level with its key or under a quoted key,
  and refuses a list written inline; and the published Helm chart
  must hold nothing outside its own directory, with only the two top-level `Chart.yaml` files
  compared by their metadata.
