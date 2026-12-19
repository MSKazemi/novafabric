---
section: Fixed
---

- **A mocked replay no longer sends a Hugging Face client's model lookup to the Hub.** A
  `huggingface_hub` client given an explicit provider first asks `GET https://huggingface.co/api/models/<id>`
  which provider serves the model; capture never recorded that request, so a replay could only let it run
  live. A default `nova replay` of a capsule with Hugging Face model calls now refuses it before any
  connection is opened (the divergence `hub_lookup_unserved`, replay status `failure`); `--permissive`
  still lets it run and reports it. Calls made without an explicit provider ask no such question and
  replay as before. The replay support matrix and the Hugging Face guide now say that this path is tested
  end to end through the real `InferenceClient` and what the replay does not cover (experimental).
