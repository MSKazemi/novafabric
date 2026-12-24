---
section: Fixed
---

- **The Go `EventEnvelope` reads and writes `payload` as the JSON object the schema defines.** The field
  was a `[]byte`, which Go's JSON encoder treats as a base64 string: decoding an envelope with a payload,
  such as one from the Python writer, failed, and an envelope encoded by Go did not match
  `event-envelope-v1`. The field is now a `json.RawMessage`. No NovaFabric binary encodes this type yet;
  a Go program that imports `collector/pkg/envelope` keeps assigning a `[]byte`. The CloudEvents and OTLP
  mappings produce the same bytes as before.
