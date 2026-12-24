---
section: Fixed
---
- **`nova lineage consume` starts on a broker that has no lineage stream yet** (experimental). It
  creates the `novafabric-lineage` stream, but gave the client a value it cannot send, so the
  command always ended with a traceback there. It also creates the directories above the KuzuDB
  path: the default, `.nova/kg/lineage.kuzu`, failed in a new working directory.
