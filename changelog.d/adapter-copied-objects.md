---
section: Fixed
---

- **A copy of a wrapped object now runs the copy.** `copy.deepcopy` of an object wrapped by the DSPy,
  CrewAI, AutoGen, LlamaIndex, Haystack or Pydantic AI adapter ran the *original* object, so changes
  made to the copy (for example the demos a DSPy optimizer adds) had no effect. A deep copy now runs
  itself and stays captured. A shallow copy (`copy.copy`, pydantic `model_copy()`) still runs the
  original.
