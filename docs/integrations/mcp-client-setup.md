# Connecting an MCP client to the evidence server

**Status: experimental** (new in v0.110.0). This page shows how to point an MCP client at the read-only
[MCP evidence server](mcp-evidence-server.md), what the client can and cannot get from it, and how
to check offline that it tells a sealed capsule from a tampered one. Each client section says
whether it was verified, and how.

The server first ships in v0.110.0: install `novafabric>=0.110.0`. v0.109.0 and earlier releases
do not include it.

The examples below start it with `nova mcp serve --scope DIR` (works today, new in v0.110.0), the CLI
launch entry for the same server. `uvx novafabric mcp serve --scope DIR` launches it from PyPI
(v0.110.0 or later) with no separate install. `python -m novafabric.mcp.evidence_server
--scope DIR` keeps working and is the form the client checks below were run with.

## What was verified, and with what

Checked on 2026-11-28 on Linux with Python 3.12, from a wheel built from `main` and installed into
a clean virtual environment (the version string still reads `0.109.0`):

| Client | Result | What was exercised |
|---|---|---|
| Plain JSON-RPC over a pipe (no SDK) | **verified** | `initialize`, `tools/list`, all three tools the server had then, and a refused `capsule` argument (`../etc`). The [offline walkthrough](#offline-check-a-sealed-and-a-tampered-capsule) repeats part of it. |
| MCP Python SDK 1.30.0 (`stdio_client` + `ClientSession`) | **verified** | Negotiated protocol `2025-11-25`, listed the three tools the server had then, called `list_capsules` and `verify_capsule`. |
| Claude Code 2.1.332 | **verified: connects** | `claude mcp add` registered the server and `claude mcp list` reported `✔ Connected`. Tool calls from inside a Claude Code conversation were **not** exercised. |
| Claude Desktop | **not verified with this client** | Configuration shape below is from the client's own documentation. |
| Cursor | **not verified with this client** | Same. |
| VS Code | **not verified with this client** | Same. |

"Verified" means only what the row says. If you confirm another client, a PR adding a row with the
client version and what you ran is welcome. The fourth and fifth tools, `diff_capsules` and
`get_capsule_lineage`, were added after the 2026-11-28 checks and are not part of them; the
conformance gate in CI covers them, from the source tree and from the built wheel, and the
2026-12-18 table below exercises them from a client.

Checked later, on 2026-12-07, from a source checkout of the change that added `2026-07-28`:

| Client | Result | What was exercised |
|---|---|---|
| MCP Python SDK 2.3.0 (`Client` over stdio) | **verified** | Negotiated `2026-07-28` in `auto` mode and `2025-11-25` in `legacy` mode, listed five tools, called `verify_capsule`, and got a refusal for `../signed`. CI repeats this against the built wheel. |

Checked again on 2026-12-18 on Linux with Python 3.12, from a source checkout of the v0.113.0 tree
(`PYTHONPATH` on `src`, not a built wheel; the installed package metadata still read `0.112.0`, so
the `serverInfo.version` it reported was `0.112.0`), over two freshly captured, sealed capsules, with
no model and no API key involved:

| Client | Result | What was exercised |
|---|---|---|
| Plain JSON-RPC over a pipe, started as `nova mcp serve --scope DIR` | **verified** | `initialize` (protocol `2025-11-25`) and `tools/list`: the five tools `list_capsules`, `get_capsule_summary`, `diff_capsules`, `get_capsule_lineage`, `verify_capsule`. The process exited 0 when stdin closed. |
| MCP Python SDK 1.30.0 (`stdio_client` + `ClientSession`), started as `python -m novafabric.mcp.evidence_server --scope DIR` | **verified** | Negotiated `2025-11-25`, listed the five tools (each `readOnlyHint: true`), called `list_capsules`, `get_capsule_summary`, `verify_capsule` on both capsules, `diff_capsules` on the pair (`created_at`, `duration_ms`, `finished_at` and `run_id` differ) and `get_capsule_lineage` on one (0 edges). This is the script under [Any other stdio client](#any-other-stdio-client). |

The same day, against the released `v0.113.0` wheel (SHA-256 as in the GitHub Release's
`release-manifest.json`), installed offline into a new environment:

| Client | Result | What was exercised |
|---|---|---|
| Plain JSON-RPC over a pipe, `nova mcp serve --scope DIR` | **verified** | `initialize` (`serverInfo.version` `0.113.0`), `tools/list` and calls to all five tools, none an error. |
| MCP Python SDK 1.30.0 (`stdio_client` + `ClientSession`) | **verified** | The script under [Any other stdio client](#any-other-stdio-client), over two sealed capsules. |
| MCP Python SDK 2.3.0 (`Client` over stdio) | **verified** | Negotiated `2026-07-28` in `auto` mode and `2025-11-25` in `legacy` mode, listed five tools, called `verify_capsule`, and got a refusal for `../signed`. |

Claude Code was run later the same day, against the package from PyPI: see
[Claude Code](#claude-code).

## Before you configure any client

You need two absolute paths.

1. **The `nova` executable of the environment where NovaFabric is installed.** MCP clients start
   the server themselves, usually without your shell's `PATH` or activated virtual environment, so
   a bare `nova` (or `python`) often finds nothing, or an install without the server. From the
   environment that has NovaFabric, print the path and check that it can start the server:

   ```bash
   command -v nova
   /abs/path/to/venv/bin/nova mcp serve --help
   ```

   The second command prints `Usage: nova mcp serve [OPTIONS]` and exits 0. With the module form,
   use the interpreter instead (`python -c "import sys; print(sys.executable)"`), and
   `/abs/path/to/venv/bin/python -m novafabric.mcp.evidence_server --help` prints
   `usage: python -m novafabric.mcp.evidence_server [-h] --scope DIR [--call-timeout SECONDS]`
   (the terminal may wrap it; `--call-timeout` needs v0.111.0 or later).

2. **The scope directory**, the directory whose *direct child directories* are capsules.
   `nova capture` writes to `$NOVAFABRIC_HOME/capsules`, which is `~/.novafabric/capsules` unless
   you set `NOVAFABRIC_HOME`, or to the `--output-dir` you pass it. Give the absolute path:
   **a client config file does not expand `~`**, and the server refuses `~/.novafabric/capsules`
   as "not a directory". Repeat `--scope` for more directories (at most 16). The filesystem root
   is refused.

The server name used below, `novafabric-evidence`, is only a label in your client's config. It
matches the `serverInfo.name` the server reports, but any name works.

## Claude Code

Register the server with the `nova mcp serve` launcher:

```bash
claude mcp add novafabric-evidence -- /abs/path/to/venv/bin/nova mcp serve \
  --scope /abs/path/to/capsules
```

**Verified: connects** (Claude Code 2.1.332) with the module form, which starts the same server:

```bash
claude mcp add novafabric-evidence -- /abs/path/to/venv/bin/python \
  -m novafabric.mcp.evidence_server --scope /abs/path/to/capsules
claude mcp list
```

`claude mcp list` starts the server, runs the MCP handshake and prints
`novafabric-evidence: … - ✔ Connected`. That check predates `diff_capsules` and
`get_capsule_lineage` and does not call a tool; the run below does.

**Verified: calls the five tools** (Claude Code 2.1.352, 2026-12-18, Linux, Python 3.12) against
novafabric 0.113.0 installed from PyPI into a clean virtual environment, started with the
`nova mcp serve --scope DIR` launcher. It was one headless run (`claude -p`) that loaded the server
from a `--mcp-config` file with `--strict-mcp-config`, with no built-in tools and only these five
allowed, over three synthetic sealed capsules, one of them edited after sealing. The model called
`list_capsules`, `get_capsule_summary`, `verify_capsule` on each of the three, `diff_capsules` and
`get_capsule_lineage`, and no call returned an error. The two untouched capsules verified
`valid: true`; the edited one `valid: false` with
`evidence file modified after sealing: trace.jsonl`. Unlike the other checks on this page, a model
takes part here, so the tool results went to its provider. Not exercised by this run: a server
registered with `claude mcp add`, an interactive session and its permission prompts, and the
Claude Code plugin's skills, and `verify_bundle` and `replay_support`, which did not exist then.

Two details that matter:

- **The `--` is required.** Everything after it is the server's command line. Without it,
  `claude mcp add` reads the server's options as its own: with the module form it stops with
  `error: unknown option '-m'`, and `--scope` would be taken as Claude Code's own `--scope`.
- **`claude mcp add` has its own `-s, --scope`** (`local`, `user` or `project`): where Claude Code
  stores the entry. It is unrelated to the server's `--scope DIR`. Put Claude Code's options before
  the server name, for example `claude mcp add -s user novafabric-evidence -- …`.

The default `local` scope keeps the entry in `~/.claude.json`, for the current project only.
`-s project` writes a `.mcp.json` in the project directory instead. This is the file Claude Code
wrote:

```json
{
  "mcpServers": {
    "novafabric-evidence": {
      "type": "stdio",
      "command": "/abs/path/to/venv/bin/python",
      "args": ["-m", "novafabric.mcp.evidence_server", "--scope", "/abs/path/to/capsules"],
      "env": {}
    }
  }
}
```

A `.mcp.json` is meant to be committed, and it would publish your interpreter and capsule paths. For
a personal setup, keep the default `local` scope.

Remove the entry with `claude mcp remove novafabric-evidence -s local` (or the scope you added it with).

## Claude Desktop

**Not verified with this client.** Claude Desktop reads local servers from
`claude_desktop_config.json` (`~/Library/Application Support/Claude/` on macOS,
`%APPDATA%\Claude\` on Windows), in the `mcpServers` shape. Its documentation asks for absolute
paths. See [Connect to local MCP servers](https://modelcontextprotocol.io/docs/develop/connect-local-servers).

```json
{
  "mcpServers": {
    "novafabric-evidence": {
      "command": "/abs/path/to/venv/bin/nova",
      "args": ["mcp", "serve", "--scope", "/abs/path/to/capsules"]
    }
  }
}
```

From v0.110.0 (on PyPI), `"command": "uvx"` with `"args": ["novafabric", "mcp",
"serve", "--scope", "/abs/path/to/capsules"]` works without a local install; `uvx` itself must
then be on the client's `PATH` or given by absolute path.

## Cursor

**Not verified with this client.** Cursor reads `.cursor/mcp.json` in a project, or
`~/.cursor/mcp.json` for every project, in the same `mcpServers` shape as the Claude Desktop
example above. Its documentation lists variables such as `${userHome}` that Cursor substitutes in
`args`; the server itself never expands them. See
[Cursor's MCP documentation](https://cursor.com/docs/context/mcp).

## VS Code

**Not verified with this client.** VS Code's MCP configuration format has changed between releases
(the editor-managed `servers` shape and the `mcpServers` shape both appear in its documentation).
Use the shape that the [VS Code MCP configuration reference](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration)
gives for your version, with `"type": "stdio"`, the same `command` and the same `args` as above.

## Any other stdio client

The server speaks the MCP stdio transport: newline-delimited JSON-RPC 2.0 on stdin and stdout. It
prints nothing but protocol messages on stdout, logs to stderr, and exits 0 when the client closes
stdin. A client that can start a command with arguments can use it. It accepts protocol revisions
`2025-11-25`, `2025-06-18` and `2025-03-26` through `initialize`, and from v0.111.0 (not in v0.110.0)
also `2026-07-28`, which has no handshake. See
[Protocol versions](mcp-evidence-server.md#protocol-versions).

This is the client used for the "MCP Python SDK 1.30.0" rows above. The SDK is not a NovaFabric
dependency; install the 1.x line wherever you run the client, with `pip install "mcp>=1.30,<2"`.
SDK 2.x renamed the result attributes (`protocol_version`, `structured_content`), so this script
fails on it. It calls all seven tools; the third argument is an Evidence Bundle file name in the scope:

```python
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(python: str, scope: str, bundle: str) -> None:
    server = StdioServerParameters(
        command=python, args=["-m", "novafabric.mcp.evidence_server", "--scope", scope]
    )
    async with stdio_client(server) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            print("protocol", init.protocolVersion)
            tools = await session.list_tools()
            print("tools", [tool.name for tool in tools.tools])
            listing = await session.call_tool("list_capsules", {})
            names = [entry["capsule"] for entry in listing.structuredContent["capsules"]]
            for name in names:
                summary = await session.call_tool("get_capsule_summary", {"capsule": name})
                verdict = await session.call_tool("verify_capsule", {"capsule": name})
                print(name, summary.structuredContent["fields"]["status"],
                      "valid =", verdict.structuredContent["valid"])
            if len(names) >= 2:
                diff = await session.call_tool(
                    "diff_capsules", {"capsule_a": names[0], "capsule_b": names[1]}
                )
                print("different fields", sorted(diff.structuredContent["fields"]["different"]))
            lineage = await session.call_tool("get_capsule_lineage", {"capsule": names[0]})
            print("lineage edges", lineage.structuredContent["count"])
            checked = await session.call_tool("verify_bundle", {"bundle": bundle})
            print("bundle valid =", checked.structuredContent["valid"],
                  checked.structuredContent["signer_trust"])
            support = await session.call_tool("replay_support", {"capsule": names[0]})
            print("replay", {mode: entry["status"]
                             for mode, entry in support.structuredContent["modes"].items()})


asyncio.run(main(*sys.argv[1:4]))
```

Run it as `python client.py /abs/path/to/venv/bin/python /abs/path/to/capsules run.zip`. On two sealed
capsules and one bundle it printed (2026-12-23, SDK 1.30.0, source checkout; capsule names are new ULIDs on every run):

```text
protocol 2025-11-25
tools ['list_capsules', 'get_capsule_summary', 'diff_capsules', 'get_capsule_lineage', 'verify_capsule', 'verify_bundle']
01MAHSXXS7N9DEJ039310K65HK success valid = True
01MAHSXXS7N9DEJ039310K65HM success valid = True
different fields ['run_id']
lineage edges 0
bundle valid = True unanchored
```

`diff_capsules` takes `capsule_a` and `capsule_b`, not `capsule`: a call with the wrong names comes
back as `isError: true`.

## What the server exposes, and what it never does

**Two tools and one option are new in v0.111.0.** v0.110.0 has three tools: `list_capsules`, `get_capsule_summary` and `verify_capsule`. `diff_capsules`, `get_capsule_lineage` and `--call-timeout` first ship in v0.111.0.

It exposes seven tools (`verify_bundle` and `replay_support` are new after v0.122.0), each annotated `readOnlyHint: true`, `destructiveHint: false`,
`idempotentHint: true` and `openWorldHint: false`:

| Tool | Gives the client |
|---|---|
| `list_capsules` | Capsule directory names under the scope directories, and whether each has a seal (not whether it verifies). |
| `get_capsule_summary` | Allowlisted manifest fields (run id, status, times, exit code, call counts), the names of withheld fields, and the evidence file names. It does not verify the seal. |
| `diff_capsules` | What two capsules' manifests claim, compared: summary fields that are the same, different or on one side only, and evidence files only on one side or with a different digest (by name; no digest value). It does not check either seal. |
| `get_capsule_lineage` | The lineage edges recorded inside one capsule, structural fields only (ids, edge type, direction, endpoint kind, run id, asset reference), and the manifest's parent, replay and session links. Free-form blocks, registry locations, and values not of their field's form (paths, URLs, sentences) are withheld and named. It does not read the registry lineage store and does not verify the seal. |
| `verify_capsule` | An offline seal check of one capsule, with each check's result and the reasons for a failure. |
| `verify_bundle` | An offline check of one Evidence Bundle `.zip` that sits directly in a scope directory, as `nova verify` does it, with who the signer is trusted as. |
| `replay_support` | Per `nova replay` mode, whether it is blocked, unknown or has no known blocker, with reason codes. It executes nothing and does not say a replay would succeed. |

It never:

- returns prompts, responses, tool arguments or tool results, with or without an option;
- returns the command line, working directory, host name, git details, inputs, outputs or
  extension blocks (it names them in `withheld_fields`);
- reads capsules or bundles outside the scope directories (the only other reads are this host's
  NovaSeal log and evidence trust list), follows a symbolic link to one, or accepts a `capsule`
  value that is more than one path segment;
- writes a file, starts a subprocess, opens a database or uses the network;
- offers MCP resources, prompts or sampling.

Every returned string goes through the capture redaction rules and is cut at 512 characters, and
scope paths are shown as `<scope N>`. The full contract, error codes and limits are in the
[server reference](mcp-evidence-server.md).

**Privacy: what you still share.** The client's model reads whatever a tool returns. When that model
is a hosted service, capsule names, run ids, timestamps, exit codes, call counts, evidence file
names and verification results leave your machine with the conversation. Point `--scope` only at
directories whose metadata you are willing to share that way.

## Evidence verification is not MCP traffic recording

NovaFabric has two MCP surfaces that are easy to confuse:

| | `nova mcp-proxy` | This evidence server |
|---|---|---|
| Purpose | Record what an agent does through *another* MCP server | Let a client inspect and verify capsules that already exist |
| Position | Sits between a client and an upstream server, passes traffic through | Is the server; there is no upstream |
| Writes | A capsule of the recorded traffic | Nothing |
| Returns content | Forwards the upstream server's results to the client | Never; metadata and verification results only |

So connecting a client to the evidence server does not record anything about that client's
session, and recording a session with `nova mcp-proxy` does not verify anything. A
`verify_capsule` result of `"valid": true` says the capsule's evidence files are unchanged since
the holder of the signing key sealed them. With a local `nova seal init` key, the identity is
self-asserted (`identity_trust: "self-asserted"`), and the seal does not say who that holder is. For
a check against a pinned CA or timestamp authority, run `nova verify` with `--ca-bundle` and
`--tsa-ca-bundle` yourself.

## Offline check: a sealed and a tampered capsule

This walkthrough needs no model, no API key and no network. It was run as written with
networking disabled (`unshare -rn` on Linux). It uses a throwaway `NOVAFABRIC_HOME`, so your own
capsules and keys are not touched. Run it with the NovaFabric environment active, so that `nova` and
`python` are the ones from that environment.

```bash
export NOVAFABRIC_HOME="$(mktemp -d)"
nova seal init                                   # local, self-asserted signing key
nova capture -- python3 -c "print('hello')"
nova capture -- python3 -c "print('hello again')"

CAPS="$NOVAFABRIC_HOME/capsules"
GOOD=$(ls "$CAPS" | sort | head -n 1)
BAD=$(ls "$CAPS" | sort | tail -n 1)
echo '{"event":"tampered"}' >> "$CAPS/$BAD/trace.jsonl"   # edit after sealing

cat > requests.jsonl <<JSON
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"smoke","version":"0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_capsules","arguments":{}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"verify_capsule","arguments":{"capsule":"$GOOD"}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"verify_capsule","arguments":{"capsule":"$BAD"}}}
JSON
python -m novafabric.mcp.evidence_server --scope "$CAPS" < requests.jsonl > responses.jsonl

python - <<'PY'
import json
for line in open("responses.jsonl"):
    msg = json.loads(line)
    if msg["id"] == 1:
        print("protocol", msg["result"]["protocolVersion"])
        continue
    body = msg["result"]["structuredContent"]
    if "capsules" in body:
        print("capsules", body["count"])
    else:
        print(body["capsule"], "valid =", body["valid"], body["errors"])
PY
```

The output (capsule names are new ULIDs on every run):

```text
protocol 2025-11-25
capsules 2
01M8HHJN44KS7M2BHFY59QEX3D valid = True []
01M8HHJSQGGJDS1F8F4ACKWNGQ valid = False ['evidence file modified after sealing: trace.jsonl']
```

`nova verify "$CAPS/$GOOD"` exits 0 and `nova verify "$CAPS/$BAD"` exits 1 on the same pair. The
tampered capsule's full result keeps `signature_ok: true` (the signed manifest itself is intact)
and reports `capsule_binding_ok: false`: the evidence no longer matches what was signed.

Of the five lines in `requests.jsonl`, one is a notification, which gets no response, so
`responses.jsonl` has four lines.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `claude mcp add` stops with `error: unknown option '-m'` | The `--` before the server command is missing. |
| The client reports the server failed to connect or the connection closed (Claude Code: `✘ Failed to connect`) | The server exited at startup. Run the exact `command` and `args` from your config in a terminal; the reason is on stderr. The two common ones are below. |
| The client gives up while `nova mcp serve` is still starting | `nova mcp serve` starts in about 3 s because it loads the whole `nova` CLI first; `python -m novafabric.mcp.evidence_server` starts in about 0.2 s. Raise the client's connect (startup) timeout, or use the module form. |
| `nova mcp serve` reports there is no `serve` command | The installed release predates it (v0.109.0 and earlier). Install v0.110.0 or later. |
| `No module named 'novafabric'`, or `No module named novafabric.mcp.evidence_server` | The first: the `command` is an interpreter without NovaFabric. The second: it has a release that predates the server (v0.109.0 and earlier). Use the absolute interpreter path from [Before you configure any client](#before-you-configure-any-client), from an install of v0.110.0 or later. |
| `error: scope '…' is not a directory` (exit 2) | The path does not exist, or it starts with `~` or holds a variable the client did not expand. Use an absolute path. |
| `error: scope '/' is the filesystem root` (exit 2) | Name the directory that holds your capsules instead. |
| `list_capsules` returns `count: 0` | The scope is one level too high or too low. It must be the directory whose direct children are capsule directories, such as `~/.novafabric/capsules`, not `~/.novafabric` and not one capsule. |
| A tool returns `isError: true` with `invalid_argument` | `capsule` must be the name exactly as `list_capsules` returns it: one path segment, no `/` or `..`. |
| `ambiguous_capsule` | Two scope directories hold a capsule of that name. Pass `root`, the index of the scope in the order you gave them. |
| `"valid": false` | The seal did not check out, or there is none (`sealed: false`). `errors` says why; `nova verify <capsule-dir>` gives the same verdict with more detail. |
| The client shows no prompts or resources | Expected: the server offers tools only. |

## Related

- [MCP evidence server reference](mcp-evidence-server.md): tool arguments, results, errors, limits.
- [MCP Registry submission checklist](mcp-registry-checklist.md): what must be true before the
  server is listed in a registry.
