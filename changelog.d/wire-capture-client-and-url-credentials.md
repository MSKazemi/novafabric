---
section: Fixed
---

- **HTTP capture no longer breaks a read from a temporary response (works today).** With capture on,
  `pool.urlopen(..., preload_content=False).read()` and `requests.post(..., stream=True).raw.read()`
  (and `.stream()`) raised `AttributeError`.
- **A credential in a request URL's query is no longer recorded (works today).** The values of `key`,
  `api_key`, `api-key`, `apikey`, `token`, `access_token`, `sig`, `signature`, `x-goog-api-key` and
  the AWS `x-amz-` credential, security token and signature are recorded as
  `[REDACTED:url-credential]` in `endpoint` and in network events. A value the secret scanner
  recognises keeps its own rule name. Capsules already written are unchanged: check any that
  called such a URL, and rotate the credential.
- **Two kinds of model-host calls are no longer missing from the capsule (works today).** An `httpx`
  request with a multipart or generator body is recorded, without its response body, so mocked
  replay does not serve it. An `aiohttp` session with `base_url` is recorded at every capture level.
