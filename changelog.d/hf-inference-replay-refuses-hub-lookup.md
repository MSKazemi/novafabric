---
section: Fixed
---

- **A mocked replay no longer sends a Hugging Face client's model lookup to the Hub.** A
  `huggingface_hub` client given an explicit provider first asks `GET https://huggingface.co/api/models/<id>`
  which provider serves the model; capture never recorded that request, so a replay could only let it run
  live. A default `nova replay` of a capsule with Hugging Face model calls now refuses it before any
  connection is opened (the divergence `hub_lookup_unserved`, a new divergence kind; replay status `failure`); `--permissive`
  still lets it run and reports it. Calls made without an explicit provider ask no such question and
  replay as before. The replay support matrix and the Hugging Face guide now say that this path is tested
  end to end through the real `InferenceClient` and what the replay does not cover (experimental).
- **A mocked replay no longer sends a `huggingface_hub` 2.x client's background registry fetch either.**
  The anonymous `GET https://huggingface.co/api/agent-harnesses` (at most once a day, cached in
  `HF_HOME`, errors swallowed by the client) is answered locally with a `404` before any connection is
  opened, under the strict and the `--permissive` policy alike. It is not a divergence and changes no
  replay status. `replay_result.yaml` lists it under the new, additive and optional
  `replay_contract.side_requests_unserved` (`method`, `host`, `path`, `status`, `count`, first 20, the
  rest counted in `side_requests_unserved_not_listed`); the key is absent when there was none. The
  three copies of `replay-result.schema.json` declare it (experimental).
