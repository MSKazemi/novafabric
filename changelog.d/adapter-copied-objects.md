---
section: Fixed
---

- **A copy of a wrapped object now runs the copy** (works today). `copy.copy`, `copy.deepcopy` or
  pydantic `model_copy()` of an object wrapped by the DSPy, CrewAI, AutoGen, LlamaIndex, Haystack,
  Pydantic AI or smolagents adapter ran the *original* object, so changes made to the copy (for
  example the demos a DSPy optimizer adds) had no effect. The copy now runs itself and stays
  captured. `copy.deepcopy` of a wrapped smolagents agent no longer raises `TypeError`. Running a
  smolagents agent and its copy at the same time is not supported. A class whose own `__deepcopy__` does
  not record the clone in `memo` gets a copy that still runs the original.
