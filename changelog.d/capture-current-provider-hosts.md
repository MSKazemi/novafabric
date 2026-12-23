### Fixed

- Capture (works today): the URL registry now also matches Cohere's and Together's current API
  hosts, `api.cohere.com` and `api.together.ai`. Before, `httpx`/`requests` calls to them left no
  model-call record. The older hosts still match. A registry override file replaces the vendored
  list, so add the new hosts there too if you use one.
