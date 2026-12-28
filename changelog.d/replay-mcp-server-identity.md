---
section: Fixed
---

- **Mocked replay no longer serves one MCP server's recorded result to another server's tool of the
  same name.** A recorded MCP call now answers only calls on the server it names; before, calls were
  matched on tool name and arguments, so parallel calls to two servers could get each other's results
  and the replay could read `faithful`. What may change for you: a replay whose server now reports
  another name than at capture reports the call as unmatched. Capture records the name the session
  gave; a name that only a call's result carries no longer replaces it, so a capsule recorded earlier
  behind a gateway that sends such names reports those calls as unmatched. Records that name no server
  still replay, counted in `replay_contract.tool_calls_server_unchecked`. Not detected: parallel calls
  with the same arguments on servers that share a name or give none can get each other's results.
