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
  still replay, counted in `replay_contract.tool_calls_server_unchecked`. Parallel calls of one tool
  with the same arguments on servers that share a name or give none can still get each other's
  results. When their recorded results differ, the replay now says so
  (`replay_contract.tool_calls_answer_uncertain`, check `served_call_identity`) and is not
  `faithful`; `--require-faithful` then exits `4`. This also applies to such calls on one server.
  Calls made one after the other in another order are reported the same way (experimental): the
  capture hook now records which connection of the process a call was made on
  (`extensions["io.novafabric.mcp_session"]`), and a capsule without it is judged as before.
