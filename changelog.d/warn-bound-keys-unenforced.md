---
section: Added
---
- `nova server start` and `nova doctor --check-server` warn when API keys name a workspace while
  `api_keys.enforce_workspace_binding` is off, because such keys are not limited to the workspace.
