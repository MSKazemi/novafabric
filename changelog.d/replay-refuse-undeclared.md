---
section: Added
---

- **`nova replay --refuse-undeclared` (experimental, opt-in).** In a `mocked` replay, a recorded model reply that asks for a function the capsule holds no result for is refused before it is served, so that function's body does not run. The replay ends `status: aborted` with `error.type: UndeclaredToolRefused` and exits `2`, naming the call. The default is unchanged: such a function still runs live. See [undeclared functions](docs/architecture/replay-modes.md#undeclared-functions-experimental).
