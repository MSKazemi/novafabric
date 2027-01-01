---
section: Added
---
- **A model call made with `urllib.request` is recorded (experimental).** A `POST` to a URL-registry model host was only counted as lost; it now has a model-call record and a network event, with the reply copied as the workload reads it. Mocked replay does not intercept `urllib.request`, so a strict replay refuses such a capsule and names the reason.
