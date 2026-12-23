---
section: Fixed
---

- **Helm: with the bundled Postgres, the app Service no longer routes to the Postgres pod.** The app
  pod carries a new label, `novafabric.ai/component: app`, which the Service selects. The Deployment
  selectors are unchanged, so `helm upgrade` works; the upgrade replaces the app pod. Because the
  app Deployment's selector still matches both pods, read the token with `kubectl exec svc/<name>`,
  not `kubectl exec deploy/<name>`, as the install notes now say.
