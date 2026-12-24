---
section: Fixed
---

- **In-process capture no longer changes what your code sees in four cases (works today).** An
  async-generator `@agent` called with arguments that do not bind now finishes its capsule and removes
  its patches. An exception whose `__str__` raises now propagates as itself from `@agent`. A document
  property that raises no longer turns a successful `record.wrap_retriever` call into an error. A
  captured OpenAI or Anthropic stream passes `isinstance` against the SDK's stream class again.
