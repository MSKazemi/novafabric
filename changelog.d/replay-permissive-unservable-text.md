---
section: Fixed
---

- **`nova replay --permissive` no longer says that a recorded model call it cannot serve "ran
  live" when nothing ran live.** A call on a surface replay intercepts (the OpenAI and Anthropic
  SDK methods) whose response was not recorded is intercepted and gets no recorded response; it
  does not reach the network. The `model_surface_not_servable` divergence and the console line now
  say that such calls were not served from the capsule and how many model calls were counted live
  (`model_calls_live`), and a strict replay's refusal no longer predicts that they would run live.
  Which calls go live is unchanged. The old wording dates from 0.109.0. A replay still exits non-zero with `model_queue_exhausted` and a not-faithful verdict for such a call.
