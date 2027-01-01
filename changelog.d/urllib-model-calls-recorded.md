---
section: Added
---
- **A model call made with `urllib.request` is recorded (experimental).** A `POST` to a URL-registry model host was only counted as lost; it now has a model-call record and a network event. No prompt or reply text is stored unless the run started with `NOVA_CAPTURE_LEVEL=forensic`. Mocked replay does not intercept `urllib.request`, so a strict replay refuses such a capsule and names the reason.
