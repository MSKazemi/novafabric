# Local Dashboard (`nova serve`) — User Reference

**Status:** Experimental. Read this entire page before relying on the dashboard for anything that matters.
**Per:** [ADR-0027](./decisions.md), [Non-goals](./architecture.md#what-novafabric-is-not)
**First shipped:** v0.7

The dashboard is an **opt-in local-only HTTP server** (`nova serve --experimental`) that renders an interactive view over the same registry SQLite, lineage SQLite, and capsule directories the CLI reads. The CLI is the canonical interface; the dashboard is a satellite that surfaces the equivalent CLI command for every action.


## Troubleshooting and support handoff (experimental)

If connecting to the dashboard fails, the connection form displays a **Troubleshoot locally** panel. From the Admin and Ops tabs, an unsuccessful `nova doctor` check displays the same help. If the Ops tab cannot get a report, it says the diagnostics are unavailable and shows no pass count; if the daemon status request fails, it shows `Status unknown`, not `Not running`. A successful check does not show failure guidance, and rerunning the check clears its prior results while it is pending.

The panel's first paragraph depends on what the request returned:

| What happened | What the panel says |
|---|---|
| HTTP 401: the token is wrong, or the session expired | The server did not accept this session token. |
| HTTP 403: the server refused the request | The token may lack a permission, or the address is not a localhost one. |
| No answer within the time limit | The server did not answer in time. This is not a failed check. |
| Any other failure | The dashboard is not connected, or (Admin tab) a health check failed or could not complete. |
| Every check is ok, but the report lists an optional extra as not installed | Features that need it are unavailable here; this is not a failed check. The panel lists up to three copy-only install commands, quoted as `nova doctor --check-extras` prints them (for example `pip install 'novafabric[otlp]'`), to run in the Python environment of `nova serve` before restarting it (a `uv tool` or pipx install gets that tool's own command instead) *(works today)*. |

The limit is 30 seconds for the health check the Admin tab's `nova doctor` button and the Ops tab's diagnostics, and 5 minutes for the token check, which reads the run list and can be slow on a large store. A failed check or request always takes precedence over a missing optional extra, and a server that does not report extras is treated as unknown, never as missing. On the Admin tab the panel takes keyboard focus when it appears, and **Escape** returns focus to the `nova doctor` button.

**With the keyboard and a screen reader** *(works today)*: a failed connection is announced and is also the description of the **Session token** field; **Connect** keeps the focus while it waits and after a failure, so Enter tries again. The result of `nova doctor` is announced in one sentence (`Diagnostics finished: 8 of 9 checks ok. Failed: opa_binary.`); when nothing failed, the focus stays on the button. Each **Copy** is announced, also when the same command is copied twice. This is checked through the roles and live regions the browser exposes, not with a screen reader.

The panel offers two **copy-only** commands: `nova doctor --troubleshoot` (offline and read-only: it says what is known, what is not, and the next step) and `nova support-bundle` to write an experimental diagnostics archive to the **local filesystem**. Clicking **Copy** does not run either command, read diagnostic files or upload anything. The second command remains **CLI-only**, not a dashboard action. You must paste and execute it in a terminal yourself. The CLI chooses an output filename in your current directory unless you supply `--output`.

The support bundle uses an allowlisted, redacted file set, but **inspect its contents (including optional logs) before choosing to share it**. The dashboard never shares it automatically. A support bundle is troubleshooting material, not a Run Capsule, Evidence Bundle, verification result, or guarantee that every possible secret has been removed.

This guidance works locally and needs no additional server endpoint, cloud account or telemetry. Connectivity, authentication and failure states are still determined by the existing server and session checks.

### What each support surface reads and does *(checked against the source, 2026-12-18)*

| Surface | When it asks the server | What it holds | What it can do |
|---|---|---|---|
| Connect form (`ConnectPanel.tsx`) | on **Connect**, and at page load with a saved session: `GET /api/health`, then `GET /api/runs` to test the token | the error message and its kind (401, 403, timeout or other) | shows the handoff panel, and offers the sample mode and the capture commands without a connection. It runs no health check |
| Admin tab, **System Diagnostics** (`DoctorPanel.tsx`) | `GET /api/doctor`, only when you press `nova doctor` | that answer, until the next press or until you leave the panel; marked stale, with no green row, from when the server is unreachable until a new press answers | shows the checks and, on a failure or a missing extra, the handoff panel |
| Ops tab (`OpsTab.tsx`) | `GET /api/doctor` and `GET /api/ops/daemon-status` when the tab opens and on **Refresh** | those two answers, while the tab is open; marked stale while the server is unreachable and read again when it is back | the same, and the `nova server flush-jwks-cache` command to copy |
| "Not available here" notices (`lib/capabilities.ts`) | `GET /api/doctor`, shared by every panel that needs it | only the `extras` list, in memory, re-read after 30 seconds when the window regains focus | names the extra to install. It reads no check result |
| Command registry | never for these two commands | nothing | `nova doctor` is listed with the Ops tab as its panel; `nova support-bundle` is **CLI-only** |
| CLI `nova doctor` | does not contact the dashboard server | nothing | runs only what you name: `--troubleshoot` or the `--check-*` flags ([CLI reference](cli-reference.md#nova-doctor---check-extras---check-storage---check-scheduler---check-tokens---check-server---check-cves)) |
| CLI `nova support-bundle` *(experimental)* | does not contact the dashboard server | writes one local `.tar.gz` | allowlisted, redacted files; its `doctor.json` is the storage report of `nova doctor --check-storage`, not the dashboard's list of checks |

No health result is written to browser storage, and there is no shared health-check store: the
two panels that show checks each keep their own copy, and the only shared copy is the list of
extras. **The dashboard's checks are not the CLI's.** `GET /api/doctor` runs its own list
(capsule directory, registry database, lineage store, OPA binary, seal log, knowledge-graph store,
Python version, tenancy posture, an informational GDPR/WORM setting), so a green panel says
nothing about a `nova doctor --check-*` result, and the reverse. The route is a `GET` with the
`read` scope, but it opens the registry and lineage databases and can create them when they do
not exist yet.

## First-run guide and capture-command builder (experimental)

When the connected server reports **zero runs** (`GET /api/stats` returns `run_count: 0`), the Home tab
opens with a **Capture your first run** panel. It is not shown when runs exist, and it is not shown when
the run count is refused or unknown (`run_count: null`): an unknown count is not treated as zero.

The panel builds a `nova capture` command for you to **copy and run in your own terminal**. It is
copy-only: the dashboard never runs the command, adds no server endpoint, and makes only the existing
`GET /api/runs` (to learn the capsule directory) and `GET /api/stats` (for **Check for runs**) requests.
You choose:

| Control | What it emits |
|---|---|
| **Workload** (Python script, Python module, uv-managed project, pytest suite, other) | Fills **Command to capture** with a starting command you can edit. |
| **Command to capture** | Your command, after `--`, with each argument shell-quoted (including one that starts with `=`, which zsh would otherwise expand). |
| **Capture level** (experimental) | `NOVA_CAPTURE_LEVEL=<level>` before `nova capture` for any level other than `standard`. The capture level comes only from that variable (`nova policy capture-level get --help`). Today only `forensic` and `air_gapped` change capture (they keep tool payloads instead of digests; only `forensic` also stores Anthropic `thinking` and other reply blocks); `minimal` behaves like `standard`, and `air_gapped` blocks no network call. The Policy tab's **Capture Level Policy** panel shows the restart command for the level it was made for, and only while that level is selected. |
| **Write the capsule where this server reads** | `--output-dir <dir>`, where `<dir>` is the capsule directory the server reports. Shown only when the server reports one; on by default. |
| **More options** | `--timeout <seconds>` and `--environment <tag>` (development, test, staging, production). |

Every flag the builder emits is checked against the generated `nova capture` entry in the command
registry (`ui/dashboard/src/components/dashboard/commands/generatedCommands.ts`, generated from the CLI).
A flag missing from it is not emitted, and the builder shows an error. The output uses bash/zsh syntax.

The builder writes a single literal command. It refuses, with an explanation, anything bash or zsh
would expand or interpret, because quoting it literally would change what you typed:

- unquoted `;` `|` `&` `<` `>` `(` `)` `$` `*` `?` `[` `{` `!` and backticks (operators, redirects,
  substitutions, globs, brace and history expansion);
- `$`, a backtick or `!` inside double quotes;
- an unquoted `~`, `#` or `=` at the start of a word, and an unquoted `~` right after an unquoted `=` or
  `:` (for example `--config=~/cfg.yaml`);
- a leading environment assignment such as `OPENAI_API_KEY=… python agent.py` (export the variable, or
  put it in front of the copied command);
- line breaks and other control characters.

Inside single quotes all of these are literal text and accepted. A closing `]` or `}` on its own is plain
text. Quote the character if it belongs to an argument, or put the shell logic in a script and capture
the script.

At every capture level, model-call capture stores full prompts and responses in the capsule, except on a
few client paths ([FAQ](faq.md#does-a-lower-capture-level-keep-my-prompts-out-of-the-capsule)), so treat the
capsule directory as sensitive. The panel never includes the session token in a command.

After you run the command, **Check for runs** reads the run count again. When runs are found, the panel
disappears. If none are found, the panel names the directory it looked in. If your capsules are in another directory,
restart with `nova serve --experimental --capsule-dir <dir>`. The panel also lists the next steps, each
with a command to copy: inspect (Runs tab, or `nova replay <run> --mode forensic`, which reads the recording
back and does not run your agent again), compare (Diff tab, or `nova diff <run-a> <run-b>`) and verify
(`nova verify <run>`, which applies only to capsules sealed by a configured NovaSeal). When the server reports
its full capsule directory, the commands name the capsules there; otherwise they take a bare run id. They are
built from the same command registry as the capture command. `RUN_ID`, `RUN_A` and `RUN_B` in them are for you
to replace. A last section says what access each step needs: capturing needs no server and no token, and
`nova serve --new-link --scope read` prints a link for someone who only looks.

**Without a connection (experimental).** The connect form offers the same two routes under the form, for when
no server is running or you have no token. **Explore sample data** opens the sample mode described below, and
leaving it returns to the form with what you typed. **Capture a run** shows the plain `nova capture` command, the
next steps and the access each step needs. Neither sends a request to the API, and neither is given the token or the
server address. Both are files of the dashboard, loaded when you press the button; if they cannot be loaded, the
form stays and says so.

The capture guide itself shows no sample data. Keyboard and screen-reader behaviour: every control has a
visible label, the capture levels form a radio group (arrow keys move between them), copy and re-check
results are announced through polite live regions, focus order follows the visual order, and the panel
uses no animation.

**Sample mode (experimental, #265).** Nothing to capture yet? **Explore sample data** swaps the guide
for three hand-written synthetic runs, so you can see what a run, its model calls and its tool calls look
like before you install an agent. The samples are kept apart from real data:

- A persistent banner (a region named *Sample mode: synthetic data, not your runs*) stays at the top of
  the sample view, and every sample run and every call row carries a **Sample** text tag.
- Sample IDs start with `sample-`, which no real run ID (a ULID) can, and no sample record carries a
  content hash, seal or signature, so there is nothing to verify.
- The samples ship inside the dashboard and load only when you open sample mode. Sample mode sends no
  request, is not counted in the run count or any statistic, never appears in the Runs tab, and has no
  export, evidence-bundle, seal or verify action.
- **Leave sample mode** returns to the guide in one click, with your inputs kept, and moves focus back
  to **Explore sample data**. Switching tab or reloading also ends sample mode; nothing is stored.

On entry, focus moves to the banner heading so a screen reader announces the mode first. The server
cannot serve sample data: sample mode exists only in the dashboard.

---

## Command forms in the Commands tab *(works today)*

The Commands tab has one form for each `nova` command. It writes a command line that you copy and run in
your own terminal. It runs nothing, with one exception: on a server started with `--console-read`, the forms
of sixty-six read commands can also [run on the server](#parity-classification-adr-0200-shipped-v0640)
*(experimental)*, and so can the forms of fourteen
[checks of a file you hold](#checks-of-a-file-you-hold-experimental) *(experimental)*.

- **A missing value blocks Copy.** While a required argument, a required option or the command to capture
  is empty, the preview shows it in its place as `‹name›` (`‹value›` after an option), **Copy** is off and
  a sentence under the preview names what is missing: *Copy is off until you fill in: --suite.* A value of
  only spaces counts as empty.
- **Arguments keep their place.** `nova diff` takes two arguments. If only the second is filled, the form
  asks for the first too, because the second would otherwise be read as the first.
- **A value that starts with `-` stays a value.** `nova` reads such a word as an option unless it follows
  `--`. When an argument starts with `-`, the form writes the options first, then `--`, then all the
  arguments: `nova unregister -- --force` names an asset `--force` and does not switch the option on. The
  value of an option needs no `--`.
  Command lines on the other screens, and those the server writes in its answers and in the audit log,
  follow the same rule and quote every value. A value with a control character is written as `$'…'` with
  an escape for it, which bash and zsh read: a terminal would act on the character itself.
  `nova mcp serve` refuses a scope that starts with `-`, so the form writes `./-name`.
- **A required choice starts on "Choose a value"**, so the form never shows a choice that the command
  does not contain.
- **Options that are on by default** (`capture --daemon`, `aibom generate --include-datasets`,
  `kg build --validate`, `kg build-provenance --validate`) start ticked. Clearing one writes its off flag,
  for example `--no-daemon`.
- **A repeatable option takes one value per line** *(experimental)*. The command repeats the option for
  each line (`--score accuracy=1 --score tone=pass`); blank lines are left out. A required one that holds
  no line blocks Copy. The `--runner-option` fields of `nova capture` are the four Docker fields, not a
  free list.

The form knows what the `nova` parser requires, and a few values the curated forms mark as required. It
does not know rules between options, such as *a capsule directory or `--all`*: there the command itself
says what is missing when you run it.

---

## Dashboard tabs (complete inventory)

The dashboard ships **30 tabs** in **7 balanced workflow groups** (Overview, Runs & Debug, Govern & Promote, Provenance & Trust, Compliance, Platform, Reports & Export). Every tab has a stable two-key navigation shortcut — press `g` then the tab's key (shown on hover or keyboard focus at the end of the sidebar row, after any badge or count and never over it, and in the `?` overlay). **Since v0.98.3 the sidebar groups start collapsed** (each showing its tab count); arriving at a tab opens its group, and that group can still be collapsed afterwards (a marker on the collapsed header shows where the active tab is); manual expand/collapse persists per browser in `novafabric.sidebar-groups`. Below **1024px** the sidebar auto-collapses to the icon rail (v0.97.0); expanding it explicitly wins for the rest of the session. (Source of truth:
`ui/dashboard/src/lib/tabRegistry.ts`, one line per tab.)

**Deep links.** Every tab is addressable as `?tab=<id>`, and the Compliance tab is a hub
whose five panel groups are addressable as `?tab=compliance&sub=<group>`
(`frameworks` · `audits` · `privacy` · `exports` · `assurance`, v0.97.0) — the same groups
the ⌘K palette lists. **Since v0.98.2 all three navigation paths write the URL**: clicking a
sidebar item, a `g`-key sequence, and the command palette all update `?tab=` (and clear a
stale `?sub=` when you leave the hub), so any view you reach by keyboard is shareable and
survives a reload. Tab ids have not changed since before the v0.97.0 regrouping, so existing
links still resolve.

**Live run lookup in the command palette (experimental).** Press Ctrl/⌘+K and
search for a recorded run ID. Selecting a returned **Run** result opens that exact
run's inspector, even when it is outside the currently loaded Runs page. The
URL stores only the run ID and opens the Inspect view by default; selecting a
run does **not** execute replay, verify evidence or fetch secret payloads.
Opening another run this way is a browser-history entry, as it is from the run list,
so **Back** returns to where you were. Results for
assets and incidents currently navigate to their sections and do not claim to
open a specific selected record.

**Every `nova` command in the command palette (experimental).** Press Ctrl/⌘+K and type a command
(`nova seal init`, or only `seal init`), a pasted line with its arguments, or words of the command's
description. Each command says where it lives, in words, and `Enter` goes there:

| Shown | `Enter` opens |
|---|---|
| "On a screen: *view*" | that view |
| "Form: copy the command" | the form of that command in the Commands tab |
| "CLI only", with the recorded reason | the form too: it writes the line to copy |

The palette runs no command. It lists up to 20 commands and says how many it left out ("20 of 30
commands shown. Add a word to narrow the list."). For a plain word, views stand above commands; after
`nova …`, commands stand first. The names, places and reasons come from the same file as the
[Coverage view](#parity-classification-adr-0200-shipped-v0640). The list is loaded when the palette
opens, not with the page. When it cannot be loaded, the palette says so and still finds views and runs.
The open form is in the address (`?tab=commands&cmd=nova+seal+init`), so it can be shared and survives
a reload; the values typed into it are not.

**Runs view state in the URL** *(experimental, since v0.103.0 — ADR-0232 D2)*. The whole Runs
view is in the URL, so a pasted link reproduces exactly what you were looking at:

| Key | Meaning | Example |
|---|---|---|
| `q` | free-text search on run id / command | `q=agent.py` |
| `status` | status chip | `status=error` |
| `sort` | list order | `sort=longest` |
| `since` / `until` | date window (`YYYY-MM-DD`, `until` inclusive); a run with no date is outside any window | `since=2026-09-01` |
| `f` | filter-bar text (below) | `f=status:error%20-model:gpt-4o` |
| `scope` | ADR-0233 scope for `f`: `node` · `root` · `tree` | `scope=tree` |
| `run` | the selected run — opens the inspector even if the run is not in the loaded page | `run=01J…` |
| `view` | inspector view: `inspect` · `trace` · `events` · `integrity` · `lineage` · `secrets` · `forensics` · `children` · `replay-modes` | `view=integrity` |
| `event` | the selected recorded event in the Events view (`<stream>:<record id>`) | `event=model:mc-1` |

Applying a filter, changing scope, status or dates, and opening or closing a run or an event
adds a browser-history entry, so **Back undoes it**. Moving through runs or events with the
keys, or typing a date, adds one entry for the whole move: Back returns to what was chosen
before it, not to every step. Search text, sort and the inspector view replace the entry.
Back and Forward also bring the keyboard focus along: to the row of the run when focus was on
a row, else into the open run (its event list in the Events view). A search box or another
control you are using keeps it. On the Home tab *(experimental)*, each row of *Recent Activity*
has an **Open** button that opens that run by its ID, as a new history entry. Back returns the
focus to the button, or to the *Recent Activity* heading when a refresh no longer lists the run.
A row without a usable run ID has no button, and **View all** still opens the whole list.
Unknown values fall back to the default rather than rendering a state the UI cannot show. Switching to another tab drops these keys,
except that the investigation links below carry the run to the Lineage, Evidence and Diff views
([Shared investigation context](#shared-investigation-context-the-same-run-in-runs-evidence-and-lineage-experimental--issue-255)).
A filter change never closes the open run or moves its selected event. When the filtered list does not hold that
run, a line above the run says that the filter hides it. When only a part of the filtered list is loaded, the line
says that the run may also be further down.
What is deliberately *not* in the URL: the half-finished Compare selection (ADR-0036),
checkboxes, unsubmitted filter text, and the *Replay result* view (it shows a result
produced in your session, so a link to it would open on nothing).

### Starting views *(experimental)*

A starting view puts the tabs of one kind of work first. Choose it under **Appearance → Starting
view**; **Default** is the start and changes nothing.

| Starting view | A bare `/dashboard` address opens | First in the classic sidebar | First of the five areas |
|---|---|---|---|
| **Developer** | Runs | Runs & Debug | Investigate |
| **Evidence** | Evidence | Provenance & Trust, Compliance, Reports & Export | Evidence & Trust |
| **Operations** | Ops | Platform | Operations |

- It changes the order of the sidebar (and of the command palette) and the first screen, nothing
  else. All 30 tabs, `?tab=` links, `g` shortcuts and the palette work as before.
- A link that names a run (`?run=`, `?run_a=`, `?run_b=`, `?run_ids=`) is not a bare address: it
  opens what it opens with no starting view.
- It gives no access. The server decides what may be read, so a run it refuses stays refused.
- Choosing a view does not move you; the first screen applies the next time the console is opened
  without a tab in the address. While a view is chosen, Home is written as `?tab=home`.
- The choice is stored in this browser as one word (`novafabric.starting-view`).

### Five-area navigation *(experimental)*

The sidebar has a second layout that sorts the same 30 tabs into five areas. **The classic layout
with its seven groups stays the default.** Choose the other one under **Appearance → Navigation →
Five areas**; **Classic** there brings the old sidebar back. The layout has not yet been tried with
users, so where a tab sits may change. Tab ids, `?tab=` links and `g` shortcuts are the same in both.

![The console in the five-area layout: the Evidence & Trust area is open with its Verify, Govern and Report parts](assets/console/five-areas-1440-dark.png)

| Area | Tabs |
|---|---|
| **Overview** | Home, Analytics, Cost, Dashboards |
| **Investigate** | Runs, Diff, Eval, Lineage |
| **Evidence & Trust** | *Verify:* Evidence, Seal, Audit · *Govern:* Governance, Risk, Policy, Holds, Compliance · *Report:* Reports, Export |
| **Operations** | Capture, Incidents, Infra, Storage, Ops, Alerts, Admin |
| **Advanced Tools** | Registry, KG, Spine, Schema, Commands |

- The five area names are always shown. The area of the current tab opens by itself, and an area
  you open stays open. A closed area that holds the current tab has a dot.
- **Govern** also has **Promote in Registry**, a link to the Registry tab for the promotion task
  (in the icon rail, the Registry icon among the Govern tabs).
- Of the short tags at the end of a row (`Gov`, `SoD`, `hub`, …) only `exp` is shown here; counts are.
- The top bar names the area (and the part of Evidence & Trust) before the tab, and the command
  palette groups the tabs by area.
- After you move to another tab, the keyboard focus is on its heading, unless the tab itself has
  taken it (for example a form it opened). The classic layout does not move focus this way.
- On a narrow window the sidebar is the icon rail: five area icons, with the tabs of the open
  areas below their area.
- The layout is stored in this browser (`novafabric.layout`), and so is its sidebar width
  (`novafabric.layout-areas.sidebar-collapsed`). It starts from the classic width and does not write
  `novafabric.sidebar-collapsed` or `novafabric.sidebar-groups`.
- It is a view only: it gives and removes no permission.

![The same layout on a phone-width window: the icon rail with the open area's tabs](assets/console/five-areas-390-light.png)

#### Where each old link and shortcut leads

Both layouts read the same address and the same shortcuts, so a bookmark, a shared link and `g` plus
a letter open the same view in either. No tab id was renamed or removed. A test compares this table
with the console's list of views.

| Link | Shortcut | View | Area in the five-area layout | Group in the classic layout |
|---|---|---|---|---|
| `?tab=home` | `g h` | Home | Overview | Overview |
| `?tab=analytics` | `g a` | Analytics | Overview | Overview |
| `?tab=cost` | `g x` | Cost | Overview | Overview |
| `?tab=dashboards` | `g 4` | Dashboards | Overview | Overview |
| `?tab=runs` | `g r` | Runs | Investigate | Runs & Debug |
| `?tab=diff` | `g d` | Diff | Investigate | Runs & Debug |
| `?tab=capture` | `g t` | Capture | Operations | Runs & Debug |
| `?tab=registry` | `g g` | Registry | Advanced Tools | Govern & Promote |
| `?tab=governance` | `g v` | Governance | Evidence & Trust: Govern | Govern & Promote |
| `?tab=eval` | `g e` | Eval | Investigate | Govern & Promote |
| `?tab=risk` | `g k` | Risk | Evidence & Trust: Govern | Govern & Promote |
| `?tab=policy` | `g p` | Policy | Evidence & Trust: Govern | Govern & Promote |
| `?tab=holds` | `g z` | Holds | Evidence & Trust: Govern | Govern & Promote |
| `?tab=lineage` | `g l` | Lineage | Investigate | Provenance & Trust |
| `?tab=kg` | `g n` | KG | Advanced Tools | Provenance & Trust |
| `?tab=evidence` | `g w` | Evidence | Evidence & Trust: Verify | Provenance & Trust |
| `?tab=seal` | `g s` | Seal | Evidence & Trust: Verify | Provenance & Trust |
| `?tab=spine` | `g y` | Spine | Advanced Tools | Provenance & Trust |
| `?tab=audit` | `g u` | Audit | Evidence & Trust: Verify | Provenance & Trust |
| `?tab=compliance` | `g c` | Compliance | Evidence & Trust: Govern | Compliance |
| `?tab=incidents` | `g i` | Incidents | Operations | Compliance |
| `?tab=schema` | `g m` | Schema | Advanced Tools | Compliance |
| `?tab=infra` | `g f` | Infra | Operations | Platform |
| `?tab=storage` | `g b` | Storage | Operations | Platform |
| `?tab=ops` | `g o` | Ops | Operations | Platform |
| `?tab=alerts` | `g j` | Alerts | Operations | Platform |
| `?tab=admin` | `g q` | Admin | Operations | Platform |
| `?tab=commands` | `g 1` | Commands | Advanced Tools | Platform |
| `?tab=reports` | `g 2` | Reports | Evidence & Trust: Report | Reports & Export |
| `?tab=export` | `g 3` | Export | Evidence & Trust: Report | Reports & Export |

#### What travels in the address

The rest of a view's state is in these query parameters. Switching the layout or the starting view
changes none of them. No parameter carries a token: one found in an address is removed from it.

| Parameter | View | Holds |
|---|---|---|
| `tab` | all | the view, as above |
| `run` | Runs, Evidence, Eval | the chosen run's id |
| `event`, `view` | Runs | the chosen event and the view of the run (Events, Integrity and the others) |
| `q`, `status`, `sort`, `since`, `until`, `f`, `scope` | Runs | search text, status, order, date range, filter and filter scope |
| `sub` | Runs, Diff, Compliance | the chosen part of the view |
| `session`, `turn` | Runs, sessions | the chosen session and turn |
| `run_a`, `run_b`, `run_ids` | Diff | the compared runs; ids only |
| `lineage_focus`, `lineage_depth`, `lineage_zoom`, `lineage_view`, `lineage_kind` | Lineage | the graph's focus, depth, level, form and kind filter |
| `records` | Evidence | the kind of a run's records |
| `incident` | Incidents | the chosen incident |
| `asset` | Registry | the chosen asset |
| `run_id` | Risk, Spine, Storage | the run a form is filled with |
| `cmd`, `cmdview`, `cov`, `covfam`, `covq` | Commands | the chosen command, the page's view and the coverage filters |
| `ticket` | sign-in link | a one-time sign-in ticket, removed from the address when the page reads it |

### Where the Runs controls are *(experimental)*

The list column keeps its controls short, so that the runs are on screen: at 1280 x 720 and
1440 x 768 at least five rows show without scrolling.

| Control | Where it is |
|---|---|
| Search box, **Search inside runs** | top of the list column; the button is on the line under the box |
| Filter bar and scope, status chips, sort | under the search box, in that order |
| Date range (**From**, **To**) and saved views | behind **More filters**, beside the sort list |
| **Sessions** (see [Sessions view](#sessions-view-experimental)) | top of the list column, beside the sort list |
| Run aggregates and **Failed runs first** | from 1024 px wide with no run open: in the pane beside the list. Below 1024 px, or with a run open: behind **Failed runs and aggregates**, above the list |

**More filters** starts closed. It opens by itself when a date comes into use (a link with
`since` or `until`, a saved view, Back) and stays as you leave it; this browser remembers
whether you opened or closed it. Closed while a date is on, it leaves the date on screen with
**Clear dates**. **Failed runs and aggregates** starts closed on each visit to the Runs view. Both
buttons work with the keyboard. In the tab order, the pane beside the list comes after the
list. Covered by `tests/e2e/dashboard-runs-room.spec.ts`.

### Sessions view *(experimental)*

**Runs → Sessions** (or "Runs › Sessions" in the command palette) answers one question about a session,
the group of runs of one conversation or batch: what happened, in order, and where did it first go wrong?
Reading needs a server started with `nova serve --experimental --console-read`; on another server the view
says so and sends no read.

- **The list** (`nova session list`): kind, number of turns, id and creation time, newest first. A session
  that cannot be read and a list cut by the server's limit are both said.
- **One session** (`nova session show`): the turns in their recorded order with the recorded status, role
  and duration, the number that failed, total tokens and recorded cost. A total that not every turn recorded
  reads "at least". The first turn recorded as `failure`, `error` or `aborted` is marked **First failure**,
  and **Open first failure** opens its run. Back returns to the same turn.
- **What is not read is not passed.** A turn reads **not read by this server** or **changed since it was
  added** instead of a status, and the view then says that an earlier or a failed turn may be among those.
  "Not read" is not "does not exist": the server looks in its capsule directory and in the session's own
  `capsules/` folder, refuses a linked capsule, and, unlike the command, does not follow a location that the
  session records; another capsule under the same id is then not called a changed one. A total that nothing
  read is **unknown**, not "not recorded". A turn is matched to its capsule by the digest of `capsule.yaml`; no
  seal or signature is checked.
- **Open run** is offered only for a capsule of the server's capsule directory, which is what the run view
  opens. A turn read from the session's own `capsules/` folder (an imported session) says where it is instead.
- A read that gets no answer within 30 s ends with an error and **Retry**.
- **Copy only.** `nova session new`, `add`, `replay` and `reindex` change state, `export` writes a file, and
  `import` and `verify-bundle` need a file you hold. The view lists each as a command with that reason.

The address holds the view: `?tab=runs&sub=sessions&session=<id>&turn=<n>`. Covered by
`tests/unit/sessions-screen.test.tsx` and `tests/e2e/dashboard-sessions.spec.ts`.

### Drift view *(experimental)*

**Diff → Check for drift** (or "Diff › Drift" in the command palette) is for one question: did behaviour
change between runs, and what changed? **The server computes no drift.** The view reads one thing, the
drift alerts the server has recorded, and writes the rest as `nova drift` lines to copy and run on a
machine that holds the capsules.

- **Recorded drift alerts** (`GET /api/alerts/recent`, the newest 200 alerts): the metric, output or
  behaviour drift, the time and how delivery went. An alert holds no size of the change and no run id.
  Only `nova drift detect` records one, when its result is over the threshold **and** an alert endpoint
  (`NOVA_ALERTS_*`) is set where the command runs, in an audit or events log this server reads. **An empty
  list does not mean that nothing drifted**, and the view says so. A server without an endpoint, older
  alerts that were not read, log lines that could not be read, a failed read and a refused one are each said.
- **Two runs:** `nova drift collect --emit fingerprint` and `nova drift fingerprint` measure the change;
  `nova drift collect --emit root-cause` and `nova drift root-cause` list what changed between the inputs of
  the two runs, as a correlation and not a cause. Run A and run B of the comparison fill the two fields.
- **Two periods:** `nova drift collect --emit detect` and `nova drift detect`, for one metric.
- **Low scores:** `nova drift collect --emit silent-failure` and `nova drift silent-failure` list the runs
  that reported success with a score under your threshold.

No threshold has a default. A line can be copied only when every value in it is filled in. The address is
`?tab=diff&sub=drift`. Covered by `tests/unit/drift-screen.test.tsx` and `tests/e2e/dashboard-drift.spec.ts`.

### Filter bar *(experimental — ADR-0232 D1/D3, ADR-0233)*

Under the Runs search box. Type terms, press **Enter** to apply (a line under each of the two
fields says what **Enter** does there):

```text
status:error                      # dimension = value
-model:gpt-4o                     # exclude
status:error asset:"my agent"     # terms are ANDed; quote values with spaces
```

- **It is `nova query --where`, not a second query language.** The server parses with the
  DSL's own parser, so the filterable fields are exactly the DSL's dimensions — `asset`,
  `deployment_environment`, `variant`, `log_level`, `model`, `model_id`, `status`, `tag`.
  Metrics (`cost:>0.5`) and wildcards (`model:gpt-4*`) are **rejected with an explanation**,
  because `nova query` cannot filter by them either. The equivalent `nova query` command is
  shown under the results with a copy button.
- **Suggestions are observed values.** After `model:` the bar lists models actually present
  in the last 30 days (↑/↓ to move, Enter to complete, Escape to close). When more than 100 exist the list
  says it is **partial** rather than implying the value does not exist.
- **Scope** (ADR-0233): `node` lists the matching runs; `root` lists the root run of every
  capsule tree containing a match; `tree` lists every capsule in those trees, siblings
  included.
- **Honest results** (ADR-0234 D2): at most 200 runs are listed; the header says
  "N of M" and *partial list* when there are more, and a tree that is still filling is listed
  as a reason the result may be partial. A capsule that cannot be indexed is left out
  and named in a note, here and on dashboard widgets and the query panel; with `root` or
  `tree` scope the tree is also reported as partial.
- While a filter is applied it owns the list: free-text search and the status chips are
  disabled (use `status:` in the bar). The date window still applies.
- **Saved views are `nova view` files** (ADR-0232 D4, experimental). They are behind
  [**More filters**](#where-the-runs-controls-are-experimental). "Save current as" writes
  an ADR-0130 view that `nova view show` and `nova view run` read, into the same directory
  (`$NOVAFABRIC_VIEWS_DIR` or `./.novafabric/views`), through the same fail-closed parser;
  there is no second store. What is saved: the filter bar's predicates (the status chip
  becomes a `status` predicate), the scope and the date window; sort is an advisory display
  preference. **Free-text search is not saved**, because `nova query` cannot express it, and
  the bar says so. A view saved from the CLI is offered back when the bar can express it, and
  listed disabled with the reason when it cannot (an `IN` or comparison predicate); it is
  never approximated. If the server routes are unavailable the bar falls back to
  browser-local views and says so. The bar lists, saves and removes the same views as
  `nova view list`, `save` and `rm`. `nova view` looks under the directory it is run in, so
  the commands the bar shows carry `--views-dir` with the server's folder, or `<views_dir>`
  where your credential is not told the whole path. The small arrow next to a view's name shows what the
  view stores, as `nova view show <id>` prints it (experimental): id, name, description,
  tags, dates, hash and the stored query, and whether the run list can apply the view, with
  the reason when it cannot. It reads the list the bar already has and sends no request. It
  does not show the display settings, who created the view or its file: for those, and to
  run the view's query, use the CLI: `nova view show <id>`, `nova view run <id>`. A
  browser-local view has no such record. Covered by `tests/unit/saved-view-details.test.tsx`
  and `tests/e2e/dashboard-saved-view-record.spec.ts` (which also checks that every control
  of a view is at least 24 x 24 px).

API (all `read` scope, token required): `GET /api/filter/parse?f=`,
`GET /api/filter/runs?f=&scope=&since=&until=&limit=`, `GET /api/filter/suggest?dimension=&since=`.
Saved views: `GET /api/views` (`read`), `POST /api/views` and `DELETE /api/views/{view_id}`
(`operate`, audited). Below `admin` the text of a view is cleaned of what looks like a secret, an
e-mail address or a whole path ([API reference](api-reference.md#console-read-operations-experimental),
"Sessions and saved views below `admin`"), and a view whose filter was changed by that is listed
but cannot be applied. Its hash then reads `[REDACTED]`. Where the name itself is cleaned, the view is
listed under a stand-in id: it can be deleted, and its details offer no `nova view show` command,
because the CLI knows only the stored id.

### Dashboards view *(experimental — ADR-0235 / ADR-0236)*

Sidebar group **Overview**, key `g` then `4` (deep link `?tab=dashboards`). It lists the
dashboards and widgets under `$NOVAFABRIC_HOME/dashboards` and renders every schema chart type
(`line`, `bar`, `area`, `table`, `stat`). The files are the storage; there is no database of
user dashboards. The same files are managed from the CLI with `nova dashboard
list|validate|apply|show|export` ([CLI reference](cli-reference.md#nova-dashboard)).

- **Nesting limit.** A widget or dashboard document nested more than 512 levels deep is
  refused, the same on every Python version.
- **Refusals are visible.** A file the validator refuses is listed by name with the
  validator's reason, so one bad paste cannot blank the page. A dashboard that references a
  missing or refused widget still shows that panel, says why, and is flagged partial.
- **Absent is not zero** (ADR-0234 D2). An undefined value reads "no value" and charts draw
  it as a gap; a measured `0` stays `0`. A `ratio()` (ADR-0236) is always shown with its
  numerator and denominator, and an undefined one says why (zero denominator, absent operand).
- **Export** each widget or dashboard as its stored JSON, byte for byte, so unknown fields
  survive. Below `admin` the lists, the detail and the widget data are cleaned, and a `read` or
  `audit` token gets no export of a file that the cleaning would change
  ([details](api-reference.md)).
- **Add or edit one document** (paste or upload JSON, or a guided widget form). **Validate**
  is a dry run (`POST /api/dashboards/validate`, `read` scope, writes nothing): the server's
  own verdict, from the same loaders `nova dashboard validate|apply` use, so the UI cannot
  accept what the CLI refuses. An accepted document is previewed as a diff against the stored
  bytes; **Save** (`POST /api/dashboards/apply`, `operate` scope, audited as
  `dashboard_apply`) stores exactly the previewed bytes, atomically. It refuses an id outside
  the path pattern, a symlinked target, a `builtin` document, and a body over 256 KiB (413).
  Saving sends the digest of the file the preview showed, so a file changed meanwhile is a 409
  rather than a silent overwrite.
- **Not built:** deleting from the UI, forking a `builtin` document on first edit, and
  bulk directory installs (use `nova dashboard apply <dir>`).

Read routes (`read` scope): `GET /api/dashboards`, `/api/dashboards/{id}`,
`/api/dashboards/{id}/export`, `/api/dashboard-widgets/{id}/data` (runs only the query stored
in the widget file; the request carries no query text) and `/api/dashboard-widgets/{id}/export`.

### Capsule explorer *(experimental)*

Selecting a run opens the inspector with a **summary strip** — status, start time,
duration, exit code, model/tool call counts (mutating tools called out), the command — and
the run's actions: **Replay dry-run**, **Forensic replay**, **Export evidence** (each through
the usual confirm dialog with its CLI equivalent) and **Copy link**. The view switcher is a
keyboard tablist (←/→, Home/End):

- **Inspect / Trace** — manifest, model and tool calls, waterfall. A tool call whose record does not say
  whether it changes state is marked `mutation not recorded`. The Trace view's
  Waterfall shares the selected event with the Events view; see *Synchronized trace*
  below.
- **Events** — every model call, HTTP attempt and tool call in one list, with where each
  record came from; see *Failure-first run explorer and event inspector* below.
- **Integrity** — runs `nova verify` on demand. The outcomes are kept distinct: *not
  sealed* (nothing to verify — not a failure), *verified*, and *failed* with each failing
  check (signature, RFC 3161 timestamp, Merkle log inclusion) named. Without a
  `novaseal.yaml` on the server the capsule is verified from its own files, as
  `nova verify` does, and the verdict says so ("verified from the capsule alone": no
  local Merkle log, no operator trust anchors). *Sealed but not verifiable here* appears
  only against an older server that returns no checks. The headline reads *Seal
  verified* only when the server's verdict is valid, no component check (signature,
  timestamp, log inclusion) reported a failure, and the per-check list below has no
  failed check; a component the server did not check reads *not checked* with the reason,
  never *ok* or *failed* (no timestamp token, or no inclusion proof and no log to check).
  The Seal tab's capsule check reads *NOT CHECKED* the same way and offers
  `nova verify <capsule_dir>`: the command takes the capsule directory, not the run id.
  A passing check on the Seal tab also says when the signer is self-asserted or only
  this installation's own seal CA.
  A server that returns checks but no verdict gets *No verdict*. The bundled static
  dashboard picks this up after the next dashboard rebuild.
- **Lineage** — the run's spool-lineage edges as neighbours in both directions; click one
  to open it (even if it is not in the loaded list) or **Compare** it with this run.
- **Secrets / Forensics / Children** — unchanged.
- **Replay modes** — the replay workspace, below.

### Failure-first run explorer and event inspector *(experimental — issue #268)*

First slice of the failure-first Run Explorer. Everything here reads what the server
already serves (`GET /api/runs/search`, `GET /api/runs/{id}`); nothing is replayed, verified
or written.

- **Failed runs first.** *Failed runs first* (beside the run list, or behind a button in its
  column: [where](#where-the-runs-controls-are-experimental)) lists the newest runs whose
  status is `failure`, `error` or `aborted`, asked of the server with the list's own search and date
  window, so they show up whatever page of the list is loaded. The counts are the server's
  `total_approx` and read "about N". Runs with status `partial` are not counted
  there. The strip is hidden while a status chip or a filter is applied: the list then already
  is the selection. Pick the **failure** or **error** chip to list them all.
- **Failure reason first.** A run that did not succeed (status `failure`, `error`, `aborted`,
  `partial` or `timeout`, or a non-zero exit code) opens with a *Failure reason* block: its
  recorded status and exit code, the manifest's recorded `error` (or "no error detail
  recorded"), and the **first observed failing event** with **Inspect event**. *First
  observed* is the earliest call by recorded `started_at` whose recorded status is not
  `success`; it is where the evidence first shows a failure, not a root cause. An HTTP
  attempt retried inside an SDK call is not picked.
- **Events view** (`view=events`). One list of the run's model calls, HTTP attempts (the
  wire hook's transport records, ADR-0305) and tool calls, ordered by recorded `started_at`;
  records without a start time are listed last and the view says how many. Each event carries
  a provenance label read from the record:

  | Label | Read from | Means |
  |---|---|---|
  | Recorded | a normal record | Written at capture time; shown as stored |
  | Transport attempt | `extensions["io.novafabric.record_role"] = "transport"` | An HTTP attempt inside an SDK call; not counted as a model call |
  | Recorded in replay | `manifest.replay_of_run_id` | Written while a replay ran, not by the original run |
  | Replay placeholder | `extensions["io.novafabric.replay_placeholder"]` (`live`, `refused`, `unmatched`) | Written by a mocked replay for a call it did not serve; a `live` one has no observed outcome |

  The detail pane marks every field **captured** (verbatim from the record) or **derived**
  (computed by the view: outcome, provenance, masked values, related calls, time offset).
  Missing values read "not recorded". *Request* and *Response* (*Arguments* and *Result* for a
  tool call) say what the record holds, never the content itself: how much is stored; "withheld",
  by the run's content policy or when the trace was ingested, with the counts the record keeps and
  whether it keeps a digest; "not stored" where only a digest was kept or the message was over the
  recording size limit; or "none recorded". A withheld duration, status or error message reads as
  withheld or unknown, not as 0 ms or a failure. *Masked values* lists the rule of every
  `[REDACTED:<rule>]` marker in the record; no marker does not mean the record holds no
  secret. Related calls are joined on the ids the records carry (`agent_call_id`,
  `tool_choice_call_ids`, the logical call id) and open with one click; a join is not a claim
  that one call caused another. ↑/↓ or j/k move through the listed events; if **Failed events
  only** hides the selected event, they go to the nearest failed event after or before it in
  recorded order, and do nothing when there is none. **Show record as stored** shows the raw record (its first
  65,536 characters). The view also lists evidence gaps it can see: capsule files missing on disk,
  untimed records, calls whose content was not all stored, replay calls that ran live.
- **Damaged or altered evidence is said above every view of the run** *(experimental)*. When the
  server could not read some record lines (`unparsed_lines` of `GET /api/runs/{id}`), the run says
  how many and in which file, and wherever a view says that no call failed it adds that a failed
  call may be missing. When the run's seal does not verify (`findings`), an alert says so and links to
  **Integrity**; the records are still shown. An older server sends neither field: nothing is shown
  then, which does not mean the evidence was checked.
- **Call counts that disagree** *(experimental)*. When the manifest's `model_call_count` or
  `tool_call_count` differs from the calls the server read, the run gives both numbers above every
  view. It is a disagreement inside the record, never shown as a failure of the run. Nothing is
  said when the manifest declares no count, or for an older capsule whose count included HTTP
  attempts.
- **Long runs are read in parts** *(experimental)*. The first 1,000 records of each kind are shown
  at once, and the view reads on up to 10,000 by itself. A longer run says how many of its records
  are loaded and has a button for the next 10,000. The view holds no more than 50,000 records of
  each kind; past that it says so and names the run's files. The Trace view stops after the first
  1,000 (see [Long traces](#long-traces)). A link to an event that is not loaded yet reads on, up to 50,000
  records of each kind, until the event is there. Until all are loaded, a view that finds no
  failed call says that one may be missing, and a linked event that is not there may be in the
  part not loaded. If the run changes meanwhile, the view asks you to read it again instead of
  joining parts that do not fit. This uses `limit` and `offset` of `GET /api/runs/{id}`; a server
  without them sends the whole run, as before.
- **On a narrow screen** *(experimental)*. Below 1024 px the Runs view shows one step at a time: the
  list, or the open run with **Back to runs** at its top. Focus moves to the run when you open it
  and to its row when you go back; the browser's Back does the same.
- **Not verified here.** The Events view reads the capsule as stored and does not check the
  seal; its header links to **Integrity**, which runs `nova verify`.
- **Links and keys.** The selected event is in the URL (`event=<stream>:<record id>`), so a
  link opens on the same event; selecting another run clears it. A link to an event the
  capsule does not hold says so and selects nothing. Choosing an event is a history entry;
  a move with the keys below is one entry, however many events it passes. The list is a listbox: `↑`/`↓` (and
  `j`/`k`, unless single-key shortcuts are off) move between events, `Home`/`End` jump to the
  ends, and these keys stay in the list instead of moving the run selection. **Failed events
  only** narrows the list; **Jump to first failure** selects it and announces it to screen
  readers. When more than one event failed, **Previous failure** and **Next failure** step
  through them in recorded order, starting from the selected event, without wrapping around.
  An event with no recorded status is not one of them, and neither is an HTTP attempt inside
  an SDK call. Long runs render 200 rows at a time (**Show 200 more**); a linked event further
  down is rendered without paging by hand. The list never holds more than **1,000 rows at
  once**: past that, **Show more** drops rows at the top and **Show earlier** brings them
  back, and the arrow keys, `Home` and `End` move the window with the selection, so the
  selected row is always in the list after a key press. When **Show more** or **Show
  earlier** reaches the end of the list and disappears, focus moves to the list. A run with more than 1,000 events
  says so under the list and points to the capsule's `model-calls.jsonl` and
  `tool-calls.jsonl`, which hold every record.
- **Synchronized trace** (second slice). The Events view and the Trace view's **Waterfall**
  share one selection, the same `event=` value in the URL, so a link opens either view on
  the same event. Choosing an event is a history entry in both, as described for the view
  state in the URL.
  - In the Events detail, *In the trace* has **Show in trace (Waterfall)**: it opens the Trace
    view with that event's row highlighted and scrolled into view. An HTTP attempt has no
    row (attempts are evidence inside an SDK call, not calls of their own), and a capsule
    without a root trace span draws no calls; the field says which instead of a link.
  - In the Waterfall, each model and tool call name is a button. Choosing one selects the
    same event (the URL changes); the selected row is marked (`aria-current`) and has
    **Open in Events** for its detail. The span the selected event records as its
    `parent_span_id` is marked *parent of selected*: a recorded parent, not a cause.
  - A row is matched to its event by the record the server returned, not by re-deriving an
    id, so records with a repeated or missing id still map to the right event. With no
    selection (`event=` empty) the Waterfall highlights nothing, even though the Events view
    opens on the first observed failure. A link to an event this capsule does not hold
    says so in both views.
  - A duration that was not recorded, or that a content policy withheld, reads "unknown" and
    is left out of the average; spans that cannot be drawn are counted above the bars.
  - The Waterfall now lists a call without a recorded start time last, with no bar and the
    text *start time not recorded*, and counts them above the chart; before, such a call was
    drawn at offset 0, as if it ran first. A call with no recorded status is drawn grey
    (*outcome unknown*), as in the Events view, not red.
  - Screen readers hear the selection once, politely (*Trace: tool call send_email
    selected.*, or why it is not drawn); choosing a call keeps focus on it. **Show in trace**
    moves focus to the selected call's button and **Open in Events** to the event list, with
    the selected event scrolled into view, since the clicked button is gone with the old
    view. Opening either view from a link or the view switcher takes no focus. In a trace of
    up to 200 rows the call buttons are in the Tab order; a longer one is a single Tab stop
    (see [Long traces](#long-traces)).
- **Thread and Swimlane follow the selection; Jump to first failure** (third slice). The
  Trace view's **Thread** and **Swimlane** tabs share the same `event=` selection as the
  Waterfall and the Events view, matched by record in the same way.
  - In the Thread, each call has a **Select** button; the selected call is outlined, marked
    *selected* and has **Open in Events** (screen readers hear it as the current item). In
    the Swimlane, each bar is a button, and the chart is a single Tab stop: the arrow keys
    move between bars (lane by lane, each lane in start order), `Home`/`End` jump to the
    ends, and `Enter` or `Space` selects. The Tab stop sits on the selected bar. Bars are
    opaque and their labels use the page background colour, which contrasts with both bar
    colours in both themes (at least 5.2:1).
  - A new selection is scrolled into view and said once, politely (*Thread: tool call
    send_email selected.*). An HTTP attempt or an event this capsule does not hold is not
    drawn there, and the tab says why. Unlike the Waterfall, these tabs draw calls even
    when the capsule has no root trace span.
  - **Jump to first failure**, at the right of the Trace view's tab bar, selects the run's
    *first observed failure*: the earliest event by recorded `started_at` whose recorded
    `status` is not `success` (the schemas allow `error`, `timeout`, `denied`, and `partial`
    for model calls). A failed HTTP attempt inside an SDK call is not counted; its SDK call
    records its own outcome. This is the same event the Events view's **Jump to first
    failure** selects. The selection then shows in every view, and focus moves to the
    selected call in the open tab, so the screen reader hears it once, from the focused
    button. When no recorded call failed, both views show **No recorded model or tool call
    failed.** instead of a button. It speaks of the calls only, because the run itself may
    still have failed (a non-zero exit, a killed or incomplete capture; the failure banner
    says so). It adds how many failed HTTP attempts and events without a recorded status
    were not counted. A capsule with no calls, or whose files are missing, says that rather
    than "no failures".
  - Thread and Swimlane still colour a call by their own rule (status `success` or `ok`,
    and an MCP result flagged `isError` is drawn red); the spoken outcome and the jump use
    the Events view's rule above.
- **Not in this slice:** the failure reason in the run list rows (the run index has no error
  column yet), server-side failure-first ordering of the whole list, trace spans
  (`trace.jsonl`) as rows of the event list, lineage/graph links scoped to one event, a Playwright journey, and measured
  memory/interaction numbers on a 100K-run fixture (#261).

### Incomplete captures *(experimental — issue #273)*

A capture that stopped part way (its `nova capture` process was killed, or a write failed, for
example with the disk full) leaves a `capsule.yaml` that still carries
`metadata.capture_incomplete`. The server flags such a run with `capture_incomplete: true` on
`GET /api/runs`, `GET /api/runs/search` and `GET /api/runs/{id}`, and `nova validate` and
`nova verify` fail it. The dashboard shows it in the Runs and Home views:

- **Run list.** The row reads **Capture incomplete** in text, in place of the status mark, so a
  run whose manifest recorded `success` never shows a green "success" check. Screen readers hear
  "Capture incomplete (recorded status: success; not a finished capture)".
- **Run detail.** The header shows the same badge next to the run id, the summary's *Status*
  shows it instead of the recorded status, and a *Capture incomplete* block explains what it
  means and gives the CLI check, `nova validate <capsule_dir>`, with this run's directory filled
  in and a copy button.
- **Integrity and Trust Center.** The panel says the capture is incomplete before you verify.
  After a verification, the headline reads *Capture incomplete: this is not a verified capsule*
  instead of *Seal verified*, and the per-check verdict and its copied or downloaded summary
  never read *Every check passed.* A failed verification still reads as failed. The checks
  themselves are shown unchanged: they cover only the files that were written.
- **Home.** A recent-activity row reads *capture incomplete*, not the recorded status. The
  run counts come from `GET /api/stats`, which counts by recorded status only, so an incomplete
  capture whose manifest recorded `success` is in its *recorded success* tile (formerly
  *passed*). The header therefore says *No failed runs* (formerly *All runs passing*) and, when
  any of the recent runs it lists is incomplete, adds *N recent captures incomplete*; older
  incomplete runs are not counted there. A server that sends `incomplete_run_count` on
  `GET /api/stats` gives the count for the whole store instead: the header then reads *N
  captures incomplete*, and the *Debug & Investigate* card adds an *incomplete* tile (never
  fewer than the recent runs it lists as incomplete, since the counts can be up to 30 s
  older than that list). The
  recent-runs wording is used when the field is absent (an older server) or `null` (a large
  store not yet checked in full); an unknown count is never shown as 0.
- **Counts under the Home status bar** *(experimental)*. A count of failed runs, incomplete
  captures or pending evals that is above zero is a button: the first two open Runs, the last
  opens the Registry. Runs opens unfiltered, because it filters by one status at a time and has
  no filter for incomplete captures. **What these counts mean**, under the bar, says what each
  one counts.
- **Filters and failure triage go by recorded status.** The Runs status chips (a `success`
  filter included) and *Failed runs first* select by the manifest's `status`, so an incomplete
  capture that recorded `success` is listed under `success` and not among the failed runs; its
  row still reads *Capture incomplete*.
- The run is detected from the server's `capture_incomplete` field or from
  `metadata.capture_incomplete` in the returned manifest. An older server sends neither, and
  the dashboard then shows the run as before.
- **Not in this slice:** the comparison, Evidence and Lineage views, a status filter for
  incomplete runs, and capsules with no `capsule.yaml` at all (the run list lists only
  directories that hold a `capsule.yaml`).

### Calls a capture could not record *(experimental)*

Some runners and adapters cannot record model or tool calls (a Kubernetes job, say), and the
capsule says so in `metadata.wire_capture` (adapters: `tags.wire_capture`). Its call counts are
then 0, which is not "no call was made".

- The run list row reads **calls not captured** instead of `0m · 0t`; where some calls were
  recorded, the counts stay and the row adds *may be partial*.
- The run summary shows **not captured**, or *N (may be partial)*, with a line naming the
  recorded value, such as `wire_capture: unavailable`.
- The **Run History** report gains a `capture_gaps` column, and **Executive Summary** and
  **Cost Burn** gain `runs_with_capture_gaps`, only when a listed run has such a gap (the
  streamed run-history CSV always has the column).
- A run whose manifest could not be checked reads **calls not checked** or *not checked*, and
  its history cell is `manifest=not-checked`: the manifest is missing, unreadable or too large,
  or it names no gap and lacks `tool_call_count` (empty or cut short), or it names a gap and
  cannot be parsed. A manifest that names no gap is not parsed here, so other damage that
  leaves `tool_call_count` in place is not found; `nova validate` checks the whole file.
- **Analytics**, the **Cost** view and the **Home** cost card say how many runs could not record
  every call, or were not checked. Analytics and Home then mark call totals `≥`; Home and Cost
  mark the spend as a lower bound. The spend chart and the per-day rows of Analytics are not
  marked one by one.
- With ClickHouse (`NOVA_CLICKHOUSE_URL`) or the local DuckDB accumulator, the cost total comes
  from that store, but the count of runs with gaps always comes from the capsules this server
  reads (those whose manifest was written in the period). The two may not describe the same runs.

### Broken seals in the run lists *(experimental)*

The run lists are a cached view; `nova verify` is authoritative. A change that moves no file
timestamp (a memory-mapped write) can go unseen in a list for up to five minutes.

`GET /api/runs`, `GET /api/runs/search` (every `scope`) and `GET /api/filter/runs` check the
seal of each sealed run they return. A run whose seal does not verify has no `sealed` field and
carries `seal_invalid: true`; the run list badges it **seal invalid** and keeps redaction off.
The check is the one the exports apply, with the signer rules of this host's `novaseal.yaml`,
so a `novaseal.yaml` that cannot be used marks every sealed run. Files added after sealing do
not make a seal invalid. Run `nova verify <capsule_dir>` for the details.

Checking a seal reads every evidence file, so a result is kept in memory and reused while the
capsule's files, the signing profile and the local Merkle log are unchanged (by inode, size,
modification and change time), for at most five minutes. Nothing is kept for a file written in
the last two seconds, or when the profile sets `ca_bundle`, `crl_dir` or `tsa_ca_certs` or
logs to Postgres: those runs are checked on every request. The run detail does not carry this
field, and neither do the counts of `GET /api/stats`.

Run history, capsule compare, the executive summary, cost burn, throughput and
`GET /api/analytics/summary` report
broken seals too, with the fields listed per route in the
[API reference](api-reference.md#reads-of-a-capsule-whose-seal-does-not-verify-experimental).
The **Reports** tab, the **Analytics** tab and the Runs aggregate strip show how many runs have
a seal that does not verify and, for sums, how many sealed runs were not checked.
A run that arrives on the live stream is flagged like a listed one, and **Validate distributed
run** says when the parent's seal does not verify. **Sigstore Sign** refuses such a capsule.

**Sigstore Sign** and **Sigstore Bundle Verify** show what the capsule itself showed *(works
today)*: whether its seal was verified, and `capture_incomplete` or `capture_tampered` when the
capture recorded them. A stored bundle for a flagged capsule is shown as a warning, not a pass, and
an unsealed capsule reads "not checked" even when the signature is valid.

### Replay workspace *(experimental)*

The inspector's **Replay modes** view explains, for the selected run, what each
`nova replay` mode would do before anything is replayed. Opening it only reads: it calls
`GET /api/runs/{id}/replayability` (`read` scope) and starts no replay. The view is in the
URL (`view=replay-modes`), so a link opens on the same report.

- **Replayability report** — what a strict `mocked` replay would do with this capsule,
  classified now by the server with the same rules `nova replay` and `nova replay --dry-run`
  apply: *full*, *partial* or *none*; whether it would start or refuse (and the refusal,
  e.g. `ModelSurfaceNotServable`, `CapsuleNotReplayable` with its guard); model and tool
  call counts (recorded, servable, not servable, covered, would run live, not intercepted);
  and each reason with the provider and host where one applies, lines of the call records that
  cannot be read included. For an empty recording it says that nothing was recorded, not that
  every call is served. Below it, the capsule's
  own `replayability.json` — the prediction the capturing version wrote — or *unknown at
  capture* for a capsule written without one. When the report cannot be loaded (a timeout,
  an expired session, or a `200` body of `{"ok": false}`) or the capsule cannot be
  classified, servability is shown as unknown, never guessed, and no mode is startable
  from the dashboard (works today, experimental view). The server
  reads each capsule member up to 16 MiB; a call stream above that is not classified at all
  (a prefix would give wrong counts), and the view says which file and points to
  `nova replay <capsule> --dry-run`.
- **One card per mode** — *Forensic*, *Semantic*, *Exact eligibility*, *Mocked — strict
  (default)*, *Mocked — permissive* and *Intervention* (there is no `live` mode). Each card
  says in words what the mode executes, whether tools run live, whether the network is
  reachable, what it writes, what the report means for this capsule, and gives the exact
  command (the capsule path shell-quoted) with a **Copy** button; the copy is announced to
  screen readers.
- **Live, record, blocked** — each card starts with three statements: what **runs live**,
  what is **served from the record** and what is **blocked** by the command it shows. The
  confirm dialog of *Forensic*, *Dry-run policy check*, *Semantic* and *Exact eligibility*
  repeats them before anything starts, and their results (and any recorded dry run) show
  which applied. A recorded mocked or intervention re-run shows its per-call rows instead.
  The dashboard's dry run is the *forensic* one: it marks every recorded tool call `MOCK`
  and does not preview what a mocked replay would refuse (`nova replay --dry-run` does).
- **Side-effect gate** — the three modes that re-run the workload (both mocked cards and
  intervention) are marked **side-effecting · runs the workload** and are **copy-only**:
  `nova serve` has no endpoint that runs them, and the view says so. Their cards also give
  `nova replay <capsule> --dry-run`, which executes nothing and prints what a strict
  replay would refuse or run live. *Forensic*, *Semantic* and *Exact eligibility* execute
  nothing; when the server lists them in `dashboard_modes`, **Run in dashboard…** opens the
  same confirm dialog as the run's row buttons, and the result opens in the *Replay result*
  view. Their routes need the `admin` scope (`operate` for the dry-run); for a credential
  that lacks it the button is disabled and says which scope it needs and which it holds.
  The toast after such a replay follows its outcome (works today): success only for a
  completed result (`success`; a dry-run that checked every tool call and denied none (one that checked nothing, or could not read every call, is shown as information); a scored semantic replay; an
  eligible exact check), an error for `failure`, `aborted`, a refusal, a `200` body of
  `{"ok": false}` or a semantic replay with no score. The console waits up to 300 s for an
  answer; past that it says the request timed out and that the replay may still be running
  on the server, not that it failed. A 401 or 403 reads "refused by the server (HTTP 401/403)",
  never "failed". A semantic result with no score shows *No score* and the server's reason,
  never 0% or a consistency verdict.
- **Mocked — permissive** follows `nova replay --help`: a supported SDK call with no
  recorded response left gets an empty reply, unsupported model surfaces and other model requests
  with no recorded answer run live. The report's
  *not servable* count covers both cases and does not split them, so the card names both.
- **Reload and Back** — a replay result shown after a run action is held by the open page
  only: a reload, or leaving the page and coming back, does not restore it or start the
  replay again. If the workspace cannot read its report, it says that recorded replays are
  unknown, not that there are none.
- **Recorded replays** — replay results already written for this run, newest first (up to
  10; older ones are counted), from the same read: each `replay_result.yaml` whose
  `replay_of_run_id` is this run, in the top-level directories of
  `$NOVAFABRIC_HOME/replays` (the default of `nova replay`) and of the capsule's parent
  directory (where the dashboard's own replay routes write), and only in a directory
  named after its `replay_id`, as `nova replay` writes it. A result written with
  `--output-dir` elsewhere is not listed. The server examines the 2,000 newest names in
  each of those directories; when there are more, the view says that older replays may
  not be listed instead of saying none was recorded. For each: mode, process status, and the
  **fidelity verdict as the replay recorded it** — `faithful`, `diverged`,
  `failed` or `not_compared` — with every check as recorded (`equal: null` reads *not
  compared*, never *equal*; advisory checks are marked as never deciding the verdict) and
  any excluded paths with their rule. One exception: a result stored as `faithful`
  that does not record every required comparison as made (an earlier build wrote such results)
  is shown as `not_compared`, with the missing checks named. A result with no verdict (forensic, semantic and
  exact replays, or a mocked result older than the verdict) says *no fidelity verdict*;
  it is never shown as faithful. A `faithful` verdict always keeps its label, but is
  shown as a pass only when the result records served calls and nothing not served or
  not observed; otherwise it carries a note saying which: no recorded call was served
  (the verdict covers only the process outcome), the served count is not recorded,
  the result also records calls not served or not observed (each named, with its count),
  the recorded network observation coverage is not `complete` (shown beside the verdict with
  the gaps; replays made now never read `faithful` then), or
  it was written before replay required evidence that the launched process was observed
  (it has no `observation` check).
  Then the counters of what was not served or not observed (calls that ran live, refused
  or unmatched calls, recorded tool calls on surfaces replay does not intercept, `connect`
  attempts on Python sockets, unobserved child processes; when the result says the network
  was not observed, the two network counters are left out, and a count of zero never shows
  that nothing reached the network), and, for a mocked replay, **one row
  per call** from the replay capsule beside the result: *served from capsule*, *ran live*,
  *refused* or *not served (unmatched)*, with the tool or model name, provider, mutation
  class and surface — never a prompt, response or tool argument. A result with a replay
  capsule also shows the `nova diff` command that compares the run with its replay. The
  server reads each result up to 1 MiB and each call stream up to 4 MiB and lists up to
  200 calls; a stream over the bound lists no call and says why. This list is read-only:
  it starts, repeats and deletes nothing. *(Experimental.)*
- **From a replay to its comparison** — a mocked or intervention result has **Compare this
  replay with the recorded run**, a link that opens the Diff tab with both runs filled in
  (`tab=diff&run_a=<run>&run_b=<replay>`, the two IDs and nothing else). It starts no replay,
  opens in a new tab like any link, and Back returns to the same recorded replay. When there
  is no comparison to open, the view says why instead: the replay was refused or failed
  and kept no capsule, it was a dry run or a mode that does not run the command again
  (forensic, semantic, exact), its capsule is damaged or outside the directories this server
  reads, or an older server does not say. A replay that is still running is listed when it
  ends. If the recorded run is deleted later, a saved link says that it is not in the store.
  In the Diff tab, **Copy command** names the replay by its path, because `nova diff` looks
  an ID up among captured runs only. *(Experimental.)*
- **From a served call to its recorded event** — in the per-call table, a call *served
  from capsule* has **Open in Events**, which opens this run's Events view on the recorded
  event it was served from (`view=events&event=<stream>:<record id>`, the shared
  investigation context) as a history entry, so Back returns to the replay workspace with
  the same recorded replay open. Focus moves to the Events view's list, on the linked
  event, or to its *not in this capsule* notice; it is never taken from something you
  focused meanwhile. The link keeps the Runs list filters, so a new tab opens the same
  view. A
  mocked replay capsule holds each served call as the recorded record itself, so its record
  ID is the run's. A call that ran live, was refused or was unmatched is a placeholder whose
  ID the replay minted: it has no link, and a screen reader is told why. If the run holds
  two records with the same ID the link opens the first, and an event the capsule does not
  hold is reported as not found by the Events view. *(Experimental.)*

The dashboard's *Dry-run policy check* action is `nova replay --mode forensic --dry-run`
(tool policy decisions only); the mocked-mode check is the CLI's `--dry-run` on the
default mode. Semantics of every mode: [Replay modes](architecture/replay-modes.md). The
bundled static dashboard picks this view up after the next dashboard rebuild.

### Per-check verification — Trust Center *(experimental)*

After **Verify seal** in a run's **Integrity** view, the panel lists **every check
`nova verify <capsule-dir>` performs**, one row each, in the order its text report prints
them: signature (DSSE ECDSA P-256), timestamp token (RFC 3161), trusted time (TSA trust
anchor), Merkle log inclusion, the sealer's Merkle log, manifest binding, evidence binding
(per-file sha256), log-entry `capsule_id`, signer identity (CA trust anchor), capture
integrity (no workload tampering recorded) and no links or special files. Three more rows follow:
the redaction proof, the recorded inputs (input provenance) and capture completeness. The redaction
row is *Not established* when there is no `redaction-proof.json`, when it was added after sealing,
or when findings were left unredacted, and *Failed* when a sealed proof was modified or removed; it
shows the proof's sha256, the same digest an exported Evidence Bundle of the run carries. A passed
redaction row does not show that no secret remains, and a passed inputs row does not show where an
input came from. A row's accessible name includes its status. Each row shows:

- its **status in words** — the icon beside it is decorative:

  | Status | Meaning |
  |---|---|
  | **Passed** | the server reported that the check ran and passed |
  | **Failed** | the check ran and failed; `nova verify` exits 1 |
  | **Not established** | the check did not run, the server did not report it, or it rests on nothing the verifier trusts: a self-asserted signer (no CA bundle), no timestamp token (the *timestamp token* row: the capsule claims no time), an unanchored timestamp, no sealer log, a seal made before `evidence_digests`, a binding or capture-record check whose signature did not verify (the payload it compares with is not shown to be the signed one), an unsealed capsule |
  | **Not applicable** | the row has nothing to judge — used only for *trusted time* when there is no timestamp token (the token row itself reads not established), and for the sealer's log when inclusion failed before any log was consulted |

  These four are the only row statuses *(works today)*. Other wording you may expect maps onto
  them like this; the dashboard does not show the words in the left column:

  | If you are looking for | The Trust Center shows |
  |---|---|
  | *Verified* | **Passed** on a row. A verified signature does not make the signer row pass |
  | *Invalid* | **Failed** |
  | *Unknown* (the server did not say) | **Not established**, with the reason |
  | *Not configured* (no CA bundle, no TSA trust anchor, no sealer's log) | **Not established**, with the reason naming what is missing |
  | *Partial* | no row is partial: the verdict above the list reads **Partially established** |
  | *Not supported* | no such status. A field an older server does not send reads **Not established**. **Not applicable** is different: there is nothing to judge |

- **how it was checked** and **what it does not show**,
- the **reason**, **what it looked at** (capsule files such as `.seal/manifest.dsse`,
  `.seal/manifest.dsse.tsr`, `.seal/log-entry.json`, the signed `evidence_digests`, the
  anchors on the verifying host), and
- the **`nova verify` command** an auditor runs offline to check it independently, with the
  capsule path shell-quoted and a copy button. Checks that need an anchor point at the flag
  that supplies it (`--ca-bundle`, `--tsa-ca-bundle`, `--seal-config`); replace each `<…>`
  with your own file. `nova verify` needs no server and no network. *(works today)* A test
  runs these displayed commands against a sealed capsule and a tampered copy.
- the **`nova verify --json` keys** that report the check (*In --json output*), so the
  auditor can match the dashboard's row to the CLI's own output — for example
  `identity_trust` and `ca_chain_ok` for the signer identity, `timestamp_trust` and
  `tsa_chain_ok` for trusted time. A test pins every named key against the CLI's output.

The verdict above the list is never stronger than its weakest row: **Every check passed**
only when all rows passed; a capsule that `nova verify` accepts while some rows are not
established reads **Partially established** (and names what `nova verify --strict` would fail
on). So does a capsule holding a file the seal does not cover, which `nova verify` accepts. When
the signature verifies but the signer is not established, the verdict says so in those words, and the Integrity headline adds "not every check is established". A passed check states
what the cryptography established about these files — not that their content is correct,
compliant or certified.

A file the seal does not cover (added after sealing, `not_covered_by_seal`) does not fail
`nova verify`, but the verdict never reads **Every check passed** while there is one. It states
*N files are not covered by the seal* and names them (at most ten); the copied or downloaded
summary does too, and the JSON copy carries the count without the names.

**Copy summary** and **Download summary** (a `nova-verification-<run>.txt` file, built in the
browser — nothing is sent anywhere) give the same plain-text summary for a review ticket:
the verdict, the count per status, every row with its status in words, reason, what it
looked at, its `--json` keys and offline command, and the errors the verifier reported. It is
made to be shared: the commands use `<capsule_dir>` instead of this host's capsule path,
every other absolute or home-relative local path (a config file, a Merkle log, a CA bundle
named in an error) reads `<local path>`, and it is built only from the run id and the
verification result, so it carries no access token and no capture content. A row that did
not run reads *Not established* there too, never *Passed*. The verdict is always the second
line, written before any value taken from the capsule; every such value (run and capsule id,
names, reasons, files, errors) stays on one line with control characters shown as escapes
(`\n`, `\r`, `\u001b`) and is cut after 300 characters, and the capsule id is labelled *as
recorded, not verified*, so a crafted capsule cannot add a line that looks like a verdict.
`file://` URIs and quoted paths with spaces are redacted whole. An unquoted path whose last
part has a space is redacted whole when it reads as a name: capitalised words or numbers
that run to the end of the text, a `:`, a bracket, a quote, a comma or a full stop
(`/home/a/My Documents: unreadable`, `…/run 1`), capitalised words anywhere (in
`C:\Users\a\My Documents expired` only `expired` is kept), or a final file name
(`…/run 1.yaml`). Lower-case words after a path (`/srv/capsules differ`, `… is stale`) stay
in the text. A screen reader announces a
successful copy through a status message.

Each row's command comes from one table of checks that `nova verify` re-checks; a check the
CLI does not re-check would read *No CLI equivalent* rather than borrow a generic command
(today every listed check has one; capture completeness uses `nova validate`, and is not
*Passed* when a line of the record is not valid JSON or the server could not check). When the capture stopped part way, the list also offers
`nova validate <capsule_dir>`, the command that re-checks completeness, with a copy button;
the summary and the JSON export carry it too.

For an Evidence Bundle you exported with `nova export-evidence`, the panel and the summary also
show `nova verify '<bundle>.zip'` with a copy button *(works today)*: replace `<bundle>.zip` with
your bundle file. The per-check `--json` commands are for capsule directories; `nova verify`
refuses `--json` and `--strict` on a `.zip` (exit 2). A test runs every command the panel shows
on a real sealed capsule and on the bundle exported from it.

**Download JSON** (a `nova-verification-<run>.json` file, built in the browser) is a
machine-readable **copy of what the dashboard server reported — not an independent proof**,
and its `notice` field says so; the proof is running the offline commands it lists on your own
copy of the capsule. It carries only check ids, fixed check names, statuses, method and limitation
texts, the redaction proof's digest, their `nova verify --json`
keys, the verdict and counts, the server's `sealed`/`valid`/`configured` booleans, the
`capsule_id` digest *as recorded* (with the status of the check that compares it), the trust
levels and versions (`pae_encoding`, `identity_trust`, `timestamp_trust`, `log_inclusion`,
`sealer_log`, the dashboard build) and the offline commands with `<capsule_dir>`. Every value
taken from the server must look like a digest, a plain token or a time (the manifest binding's
`manifest_file`: a bare file name such as `capsule.yaml`), or it is written as `null`. Reasons, signer subjects, errors, the files a check looked at, local paths, capture content and the
access token are never in it.

The rows come from additive fields on `POST /api/runs/{run_id}/verify` (see
[API reference](api-reference.md)); a server that does not send a field shows that row as
*not established*. Evidence Bundle ZIPs (`nova verify <bundle>.zip`) and the Seal tab panels
are not part of these slices; the only machine-readable output is the **Download JSON** copy
above (**experimental**), a labelled copy of the server's report, not an independent proof. The bundled static dashboard picks this up after the
next dashboard rebuild.

### Evidence cart *(experimental — ADR-0239)*

Collect runs while you investigate, then export them as **one** signed Evidence Bundle.

- **Add**: the **+ cart** button on a run's action row, or tick several runs and press
  **+ cart** in the selection banner. The cart bar appears above the Runs view only once it
  holds something.
- **What the cart holds**: references (`run` + id), each stamped with when it was added and
  the view URL it was added from. Nothing is copied at add time — every reference is read
  **once, at export**, so the bundle reflects one point in time. The cart lives in this
  browser session (`sessionStorage`) and is never stored on the server; closing the session
  or pressing **Disconnect** clears it.
- **Export cart** needs an **`admin`** credential and asks for confirmation. The confirmation
  is a **preview** worked out by the server, which writes nothing for it: the statements that
  will be signed for each capsule and the digest they sign, the id of the signing key (or that
  a **new key will be created and kept**, and at which path), the files left out because the
  seal does not cover them, every file the export creates, and the audit logs it adds to. A
  capsule the export would refuse is named with the reason, and the export is not offered. The
  export policy is not evaluated for a preview, and the preview says so. The dashboard sends
  what was previewed with the export: if a capsule or the signing key is another one by then,
  the export is refused, nothing is written and no key is created. On a server without the
  preview route the confirmation describes the same steps in general words. The server
  resolves every reference, writes the bundle to `~/.novafabric/evidence/cart-<id>-<time>.zip`
  (or `$NOVAFABRIC_EVIDENCE_DIR`), and shows its path, SHA-256 and the command that checks
  it: `nova verify <bundle>`. The bundle carries a `curation.json` (covered by the manifest
  hash) stating it is an **operator-curated subset**, never an exhaustive one, with each
  item's provenance.
- **Unresolvable references stop the export.** A run that no longer exists is listed with
  the reason, and nothing is written. **Export anyway and record the omissions** proceeds and
  records the missing items in `curation.json`; there is no path that silently produces a
  smaller bundle. Cart kinds other than `run`/`capsule` (charts, diffs, lineage queries) have
  no resolver yet and are reported as unresolved (**planned**). A reason from a file-system
  error (a capsule deleted or unreadable at the read point) gives the error type and the
  system's reason only, never the server's file path.
- **Legal holds**: held runs export, and the bundle says so (`contains_held_evidence`, hold
  ids per item). The export never places, releases or changes a hold.
- **Audited, or not exported**: each export appends an `evidence.export` entry to the
  hash-chained audit log (`$NOVAFABRIC_AUDIT_LOG_PATH`, else `$XDG_DATA_HOME/novafabric/audit.jsonl`,
  else `~/.local/share/novafabric/audit.jsonl`) naming the actor, the items and the bundle digest, plus a
  dashboard audit record. If the chained entry cannot be written, the bundle is deleted and
  the export answers **503**.
- **An export that is killed leaves no bundle** *(works today)*. While it runs, the server keeps the
  copy it works on in `.export-staging/` inside the evidence folder, readable only by its own user
  (`0700`), not in the system's temporary folder. The next export, or the next start of
  `nova serve`, removes what a killed one left; a running export holds a lock and is not touched. A
  copy with no lock is removed once it is a day old, and one made on another host is kept: remove
  it by hand when that host is gone. A finished cart bundle that the audit log already names is
  moved into place instead of removed. Leftovers of earlier releases (`cart-*.zip.partial`,
  `.cart-*.tmp`) are not removed. The single-run export and
  `nova export-evidence` work the same way.
- **Bounds**: at most **50 items** and **256 MiB** of capsule content per export, one export
  or preview at a time per server (**429** otherwise). A cart that resolves to a single run is
  exported like any other; one that resolves to no run is refused.

API: `POST /api/evidence/cart/export` (`admin` scope) with
`{items: [{kind, ref, added_at, added_from?, note?}], confirmed: true, accept_unresolved?, expect?}`,
and `POST /api/evidence/cart/preview` (`admin` scope) with the same `items`. `expect` is the value
the preview returned; an export that carries it answers **409** `preview_outdated`, with what
`changed`, instead of signing anything else.

### Lineage explorer: zoom levels, scoped neighbourhoods and a table view *(experimental)*

The **Lineage** tab draws a bounded number of nodes at every level, so a large graph never puts thousands of nodes
in the browser at once. The level, scope, depth and view are kept in the URL (`lineage_zoom`, `lineage_focus`,
`lineage_depth`, `lineage_view`, `lineage_kind`). You can share a scoped view as a link, and the browser **Back**
button undoes a scope change. For example, `?tab=lineage&lineage_focus=run:<run_id>&lineage_depth=2` opens the
two-hop neighbourhood of one run.

| Level | Shows | Bound |
|---|---|---|
| **Overview** | One group per node kind (runs, assets, artifacts) and, between groups, one edge per relationship type with its count | One node per kind |
| **Runs & assets** (default) | Individual runs, assets and artifacts | 60 nodes. **Show 60 more** raises the bound up to 240. Past that, narrow the scope |
| **Calls** | The model and tool calls recorded in the scoped run's capsule: id, model or tool name, status, start time and duration | 50 calls, raised 50 at a time up to 500. Needs a run scope |

- **N more — narrow the scope.** Every level counts the nodes or calls it did not draw, so nothing is dropped
  silently. Nodes are picked deterministically: the scope focus first, then the nearest hops, then the most
  connected nodes.
- **Scope.** Select a run or asset in the graph or table, then choose **Scope to selected node**. The view then shows only
  that node's neighbourhood at depth 1, 2 or 3. A neighbourhood is the node's provenance plus its blast radius
  to that depth, and the edges among those nodes. It is the same set `nova lineage export-graph --ref` exports, so a
  run that only shares an asset with the focus run is not part of it. Clear the scope with **Clear scope**.
- **CLI equivalent.** Every scope shows its commands, ready to copy:
  `nova lineage export-graph --ref <ref> --kind <kind> --depth <n>` (export-graph is experimental), plus
  `nova lineage provenance` and `nova lineage blast-radius` with the same flags. An unscoped view shows the
  whole-graph `nova lineage export-graph`.
- **Source and completeness.** The view says how many edges it loaded and how many the store holds
  (`/api/lineage/edges` reports `total` and `truncated`). When a scope is set, the dashboard also runs the store's
  own provenance and blast-radius queries for that ref, kind and depth, once per scope change (not on each search
  keystroke), and names any node the store returns that the loaded edges do not contain. If that check fails, the error is shown with a **Retry** button.
- **Table view (accessible alternative).** **Table** shows the same nodes and edges as two plain data tables with
  captions and column headers, so a screen reader's table navigation works as usual. Rows are not focusable. Every
  action is a button: in the node table, the reference selects that node (the ancestry breadcrumb follows) and
  **Scope here** scopes to it. **Tab** moves through these buttons row by row; the table holds no more rows than the
  level's node bound. The edge table has no controls. It lists each
  relationship as *source → relationship → target*, with its recorded confidence (`observed`, `inferred` or
  `declared`), the run that recorded it and the time it was recorded. An edge is a recorded association, not a
  claim of cause.
- **Calls are not lineage edges.** The Calls level reads `model-calls.jsonl` and `tool-calls.jsonl` from the run's
  capsule (`GET /api/runs/{run_id}`). It never renders prompts, responses, tool arguments or tool results. Calls
  are a flat list ordered by start time, so this level has a table view only.
  **Open** on a row goes to that call's event in the run's **Events** view, and the browser **Back** button returns
  to the call list. The list says when it does not hold every call of the run.
- **Outline view (keyboard and screen-reader alternative).** At the **Runs & assets** level, **Outline**
  (`lineage_view=outline`) lists the same drawn nodes as a tree. Scoped, the scope focus is the root, open one
  level; unscoped, every drawn node is a root. Opening an item lists its relationships among the drawn edges,
  outgoing first. Each item is read as its kind and id, then the edge that reached it as recorded
  (for example *target of run:r1 → consumed → asset:a@1*), then its hop distance from the scope. A node
  already higher in the same branch is listed but cannot be opened again. The tree has one **Tab** stop.
  **Up**/**Down** move, **Right** opens an item or enters it, **Left** closes it or goes to its parent,
  **Home**/**End** jump, and **Enter** or **Space** selects the node (the breadcrumb follows and the
  toolbar offers **Scope to selected node**). Opening an item also announces how many relationships it has;
  the open/closed and selected states are the tree's own. The toggle beside an item opens it with a pointer
  and has a 24 px target. The
  selection survives a level or view change: back at this level, the outline reopens the branch that leads
  to the selected node, without moving keyboard focus. The outline has no animation. The Overview and
  Calls levels have no outline; they use their table.
- **Path in words.** With a scope and a selected node, a panel explains the path between the two over the
  drawn edges (the same edges the outline opens), one recorded edge per step. It uses the same walk as the hop
  count: every edge followed in its recorded direction (provenance) or every edge walked against it (blast
  radius), whichever is shorter. Only when neither reaches the node does it show the shortest path that mixes
  directions, and it says so, because that length can differ from the hop count. A path is a chain of recorded
  associations, not of causes.
- **Showing N of M nodes.** A line above the Runs & assets level states how many nodes the current view
  shows out of how many are in the loaded edges or the scoped neighbourhood.

Not in the dashboard yet: a link into this view from the Registry, collapsible groups inside
a level, and live cluster topology (the separate `/topology/` view, see
[KG topology vs. Live Topology](#kg-topology-vs-live-topology)).
### Evidence of a run *(experimental)*

The top of the **Evidence** view (Evidence & Trust, `g w`, or "Evidence" in the command palette)
answers one question for one run: can its evidence be handed to a reviewer, and what does it prove?

Type a run ID (or open a link with `run=`) and press **Check this run**. That reads three things, and
nothing is written:

| Row in **Checks** | What is read | Best word it can show |
|---|---|---|
| Seal | the checks of the run's seal, as in [the Trust Center](#per-check-verification--trust-center-experimental) | Passed |
| Completeness | what `nova evidence completeness` reports: capture's own counts | Claimed (never "verified") |
| Evidence bundle | the newest listed bundle of the run, verified by the server | Passed |
| Control bindings | on request only: `nova evidence bind` with the NIST AI RMF profile | a count of links, not a pass |

The answer above the list says what the checks **prove** and what they **do not prove**. A check that did
not run reads **Not run**, and one the server refused or does not offer says so. A read that gets no
answer in 60 seconds fails and can be retried.

A removed seal that the server reports as tampered or unexplained, and counts read from a capsule whose
seal does not verify, read as a failed seal check.

The **Evidence bundle** row does not pass, and does not say the run has none, when a bundle of this run
could be hidden: a listed bundle failed its check, so the list cannot say every run it holds, or the
server's list was cut.

The other `nova evidence` commands are under **Commands that run in a terminal**, each **Copy only**
with its reason: `sample-index`, `export-selection`, `bind-custody`, `attest-replay`, `runai import` and
`k8s-audit import` *(experimental)* sign with a private key on the host, and `verify-sample`,
`check-admissibility`, `runai verify`, `k8s-audit verify` and `k8s-audit bind` *(experimental)* need
a file you hold, which this screen does not upload. On a server started with `--console-read`, the form of
`evidence runai verify` in the Commands tab takes the files and
[runs the check](#checks-of-a-file-you-hold-experimental) *(experimental)*.

### Shared investigation context: the same run in Runs, Evidence and Lineage *(experimental — issue #255)*

An investigation is about one run and, optionally, one recorded event of it. Both live in the URL
as `?run=` and `?event=`, and three views read them: the Run Explorer, its **Integrity** view (the
per-check verification list above, labelled **Evidence (verification)** in these links) and the
**Lineage** view. Moving between them keeps the same run selected, and the same event when one
is selected.

- **From an open run to its evidence.** Below the run's header, **Evidence of this run** opens
  the Evidence view with the run ID filled in ([Evidence of a run](#evidence-of-a-run-experimental),
  `?tab=evidence&run=<id>`). Nothing is checked until you press **Check this run**.
- **From an open run to a comparison.** **Compare with another run** opens the Diff tab with the
  run as run A (`?tab=diff&run_a=<id>`). You choose run B.
- **Back returns to where you were.** Both links add a history entry, so Back returns to the
  run, the view and the event you left. Neither screen shows one event, so their address does
  not carry it.
- **From Runs to Lineage.** Below the run's header, **Lineage graph** opens the Lineage tab scoped
  to that run's node (`?tab=lineage&run=<id>&lineage_focus=run:<id>`), keeping the event.
  Lineage records runs, assets and files, not single events, so the graph is of the whole run;
  when an event is selected the bar says so.
- **From Lineage back.** When the Lineage tab's URL names a run, a bar at the top shows it and
  links back to its **Run** (Inspect), **Events** (only when an event is selected) and
  **Evidence (verification)** views. It also says how many of the *loaded* edges touch that run.
  When none do and older edges were not loaded, it says the store may still hold some.
- **Links are plain links.** Each one is an `<a href>` built from the run ID, the event key and
  the tab only. It never carries the connection token, a prompt or a replay result, and a stray
  `token` key is dropped from it. **Enter** follows a link. **Ctrl/⌘-click** or *Open in new tab*
  opens it in a new tab, which reads the token from this browser's storage. The current view
  is marked as the current page for screen readers. A plain click stays in the app and, like
  a tab switch, replaces the URL instead of adding a history entry, except where this page
  says that Back returns.
- **A run ID in a link is a claim, not a fact.** It names which run to open. Only the server
  decides whether that run exists and whether you may see it. The inspector says which case
  you hit:

  | Case | What you see | Request sent |
  |---|---|---|
  | Malformed ID (control character, `/` or `\`, surrounding spaces, dots only, over 200 characters) | *the run ID in this link is not a valid run ID … so nothing was requested* | none |
  | Unknown ID (HTTP 404) | *no run with this ID is in the store (the link may be stale or the capsule deleted)* | `GET /api/runs/{id}` |
  | Refused (HTTP 401/403) | *the server refused access to this run, so nothing from it is shown* | `GET /api/runs/{id}` |
  | Any other failure | the server's error message | `GET /api/runs/{id}` |

  Each message keeps the server's own text under the line *Could not load run detail*, or *Refused: run detail* when the server refused. In the
  Lineage tab a malformed `?run=` is reported and ignored, and no links are offered.
- **Nothing here verifies anything.** Opening a run, its events or its lineage shows what its
  capsule recorded. Whether its seal checks out appears only after **Verify seal** in Evidence
  (verification).

Read-only: this uses `GET /api/runs/{id}` and `GET /api/lineage/edges`, which the views already
call, and adds no backend route, schema or CLI change. Not in this slice: links from
Registry, Risk, Storage or Spine, which still use their own `run_id` keys. A tab switch still
replaces the URL, as before, so it adds no history entry, and it does not take the run along;
the exceptions are the two links from an open run above and a jump from an alert's triage
panel (below), which Back undoes.

### When the metadata rebuild is offered

*(works today)* The Storage tab shows **Rebuild metadata DB** only when `rebuild_source` in
`GET /api/storage/stats` says `configured: true`. The dialog then names the kind of store that the rebuild
reads. In every other case the tab has no button: it says why, and gives
`nova rebuild-metadata-db --backend <kind>` to copy. Where the store is configured but this server or your
credential does not allow the call, the button is disabled, and the tab says why and gives the same command.

| The server's settings | The tab shows |
|---|---|
| `NOVA_OCS_BACKEND` is `s3`, with `NOVA_S3_BUCKET` | the button |
| `NOVA_OCS_BACKEND` is `minio` or `ceph_rgw`, with `NOVA_S3_BUCKET` and `NOVA_S3_ENDPOINT_URL` | the button |
| `NOVA_OCS_BACKEND` is unset or `local` (the default) | the command: the `local` backend is in memory and holds no chain log |
| one of the three kinds without its settings, `gcs`, `azure_blob`, or an unknown name | the command, and what is missing in general terms |
| the statistics could not be read, or an older server that does not send the field | the command: the server did not say |

`rebuild_source` holds `configured` and the backend kind, never a bucket, URL, path or key; an unknown name is
sent as `null`. It looks at the settings only: it does not connect to the store, so a rebuild that is offered can
still fail. It is also no permission. `POST /api/admin/rebuild-metadata-db` makes its own checks and refuses the
`local` backend whatever the page shows.

### Where the manifest chain comes from

*(works today)* The Storage tab and the Infra **Object Capsule Store** card show the chain that the object
capsule store writes, one row per tenant and run: that chain's newest record. `nova serve` reads it from the
store that `NOVA_OCS_BACKEND` names (`s3`, `minio` or `ceph_rgw`, with the same `NOVA_S3_*` settings as the
rebuild above) and writes nothing there. No chain is kept in a folder on the server's host.

*(works today)* **No `nova` command writes this chain.** `nova capture` does not upload to the object
store. A store has a chain only where your own Python code calls `ObjectCapsuleStore.put_capsule()`
(see the [developer guide](./developer-guide.md)), and both views say so. The chunk statistics are
likewise about files that NovaFabric does not write, so a dash there is usual.

| The server's settings or store | The view shows |
|---|---|
| a readable store with chains | the rows, newest first: 50 on the Storage tab, 20 on the Infra card |
| a readable store with no chain | *No manifest entries yet* |
| no `NOVA_OCS_BACKEND`, `local`, `azure_blob`, `gcs`, or a missing setting | why the chain is not read here, and the command where one exists |
| a store that cannot be listed or read | *Manifest chain unknown* |
| a record that is damaged or that the store refuses, more than 100,000 objects under the chain log, or a read that reaches its time limit (20 s) | the rows that could be read, and a line saying what is left out |
| four chain reads already running (429) | that the read was not made, with a request to try again; the Infra card keeps its statistics and the rows it had |

Anyone with a `read` token sees the tenant, run id, operation and time of every chain under
`_capsule_log/` in that bucket, so deployments that share one bucket see each other's.

The rows are not a verification: the links between the records of a chain are checked by
`nova rebuild-metadata-db`, not here. On the Storage tab the statistics above the chain say which lines are
about the local folder and which about the store that the settings name.

### Admin writes that ask first

In the Admin tab, **Migrate capsule**, **Ingest** (one run or all), **Assign** and **Revoke** open a dialog
before anything is sent. It says what changes, where the result is written, and the `nova` command that does
the same. Cancel or Escape sends nothing, and the keyboard focus goes back to the button.

| Button | Written to | Command |
|---|---|---|
| **Migrate capsule** | the output path; a relative one goes under `$NOVAFABRIC_HOME/exports` | `nova migrate SOURCE --output OUTPUT` |
| **Ingest** | the runs index in the server's registry database | `nova ingest-capsule RUN_ID` or `--all` |
| **Assign**, **Revoke** | the role assignments in the server's registry database | `nova server assign-role USER ROLE`, `nova server revoke-role USER ROLE` |

The role buttons and the role list use the registry the dashboard was started with. When you run
the command by hand for a dashboard started with `--db-path`, add the same `--db-path`; the audit
log record includes it. `GET /api/admin/roles` reports `effective_now: false`, and its `message`
says why, until a scoped membership or service account exists in that registry (works today).

The dialog is a step of this page only. The routes behind these buttons do not ask for `confirmed: true`, so a
direct API call takes effect at once. Issuing and revoking a token ask first as well.

Covered by `tests/unit/admin-writes-confirm.test.tsx` and `tests/e2e/dashboard-admin-writes.spec.ts`.

### Incident status changes are previewed and confirmed *(experimental — issue #276)*
**→ reported** and **→ closed** in the Incidents tab open a dialog before anything is sent. It
names the incident, the change (from the status in the last list read), what it does, that it
cannot be undone, the request the confirm button sends, and the nearest terminal command
(`nova incident export <id> --format aim` also marks an open incident reported, and writes a
report file; no `nova` command closes an incident). Focus starts on **Cancel**, and **Esc**
cancels. The dialog is not a permission check: the server requires the `operate` scope for the
change and audits it, and a refusal is shown with the server's words while the list is read
again. When the server says the credential lacks that scope, the two buttons are disabled and a
note above the list gives the reason. The server also accepts `open → closed` directly, which the dashboard does not offer.
Covered by `tests/unit/incident-transition-confirm.test.tsx`,
`tests/e2e/dashboard-triage.spec.ts` and `tests/live/serve-smoke.spec.ts`.

### What the Incidents list covers *(experimental — issue #276)*
A line above the list names the read it came from (`GET /api/incidents`), when it was read, and the
time range the listed incidents span, by when they occurred, in UTC. The request takes no time
filter, and the line says so. It says "all" only when the server reported that nothing was left out;
a capped list says how many of the total it shows, and with a server that does not report a cap the
line says that is unknown. A failed read with no rows to keep shows the error and no range.

### One incident's record and every reporting deadline, by id *(experimental)*
The Incidents tab shows what `nova incident status <id>` prints. A row's **Triage** button opens
it for a listed incident. The **Incident id** field above the list opens it for any incident,
also one the list does not hold (the list is the newest incidents only); a link with
`?tab=incidents&incident=<id>` does the same. A listed incident needs no request; any other is
read with `GET /api/incidents/{incident_id}`.

The panel's **Record and reporting deadlines** section shows the id, title, classification,
severity, status, the time of occurrence and of awareness (*Not set* when the record has none:
the clock then uses the time of occurrence), the linked runs and the attestation. Under it is
one row per reporting deadline the server computed, not only the nearest one: the obligation
with the basis the server gave under it, when it is due, and its state. The table fits a phone
without scrolling sideways. For an open incident the state is
*Overdue by …* or *Due in …*, measured from the page's clock; for a reported one *Report
filed*; for a closed one *Closed, not marked reported* or, when the record has no history,
*Closed, filing unknown*. The note that deadlines are operational aids, not legal advice
(ADR-0088) is always shown.

An id the server does not know is answered with HTTP 200 and `ok: false`: the tab then says
that no incident was opened for the id and gives the server's message, and opens nothing. A
token the server refuses is named as a refusal. When a newer id is asked for before the first
answers, the older answer is dropped. The section reads only: it sends no write.
Covered by `tests/unit/incident-record.test.tsx` and `tests/e2e/dashboard-incident-record.spec.ts`.

### Alert and incident states *(experimental)*
Both tabs name a state only when the API's answer supports it:

| State | Incidents | Alerts |
|---|---|---|
| **active** | the record's status is `open` or `reported` | never shown: the feed reports no lifecycle state |
| **closed** | the record's status is `closed`. It does not say the problem was resolved: a wrongly opened incident is closed too | never shown |
| **unknown** | a status this dashboard does not know, or none | every current row: whether the condition is active or resolved is not reported, and *delivered* is about the notification |
| **stale** | a refresh failed; the rows of the last good read are kept | a refresh failed, or none has succeeded for longer than the refresh interval allows (paused, background tab) |
| **partial** | the server capped the list, or does not say whether it did | the counts are lower bounds (see below) |

No state reads *resolved*, because neither API reports it. **stale** and **partial** describe the
read, not the record, and can appear together. A refused refresh (HTTP 401 or 403) removes the rows instead
of marking them stale. After a failed or refused Incidents read the sidebar shows no open count, and
an older read that answers late is ignored. In the Incidents deadline column, a closed incident reads *✓ filed* only when
its history records the move to `reported`; otherwise it reads *not marked reported*, or *filing
unknown* when there is no history. The time range and the query behind each list are in the line
above the table. Covered by `tests/unit/alert-incident-states.test.tsx`.

### Alert and incident triage panel *(experimental — issue #276)*
From a row in **Alerts** or **Incidents**, the **Triage** button opens a side panel — read-only
apart from the one alert action described below — (a dialog: focus moves into it, **Esc** closes it and returns focus to the button). It answers
three questions without leaving the page, and for an incident it also shows the record:
- **Which run?** For an incident, the runs its `run_ids` name. Each is loaded with
  `GET /api/runs/{id}` (at most 5; the rest are listed by id) and shows its status, creation
  time and capsule directory, with an **Open run** link to the Runs tab and, when its capsule
  is on disk, an **Open Integrity checks** link to that run's verification view (nothing is
  verified until you press **Verify** there). A run that was refused, not found or not yet
  loaded gets no Integrity link. These are normal links: **Back** returns to the Incidents tab
  and reopens the same incident's panel (`?tab=incidents&incident=<id>`). With two or more
  runs, a link opens the first two in **Diff**. When the server refuses or cannot find a run, the panel shows the HTTP status and
  the server's message and fills nothing in. For a seal alert, the panel shows the **capsule
  that failed** (its directory and seal capsule id) and, separately, the run that capsule's own
  `capsule.yaml` *claims* — badged **not verified** (see below), never loaded as the alert's
  subject. A run id that is not a plain ref (only dots, or containing `/`) is listed but never
  put into a request or a link.
- **What happened?** A timeline in words, built only from fields the record holds: for an
  alert, when it was raised (emitted rows) or delivered (delivery rows — the feed keeps only
  the delivery time), the endpoint, attempts and outcome; for an incident, occurrence,
  awareness, when the record was opened, every status/attestation transition, and the next
  Art. 73 deadline while it is open (an operational aid, not legal advice).
- **Record and reporting deadlines** (incidents only). The full record and every Art. 73
  deadline with its basis, as `nova incident status <id>` prints them. See
  [One incident's record and every reporting deadline, by id](#one-incidents-record-and-every-reporting-deadline-by-id-experimental).
- **What next?** Copyable CLI commands, each with what it does and whether it writes
  anything. For a seal alert: `nova verify <failed-capsule-dir> --json` — the capsule that
  failed, never the claimed run — and `nova audit-log export --since <time>`. For an incident:
  `nova incident status <id>`, `nova verify <capsule-dir> --json` and
  `nova export-evidence <capsule-dir> --output <run>-evidence.zip --key ~/.novafabric/keys/signing_key.pem` per linked run,
  `nova diff <run-a> <run-b> --json` (two linked runs) and
  `nova incident export <id> --format aim`. That export is the one that changes the record: if
  the incident is open, it also moves it to `reported`, which cannot be undone. A run's capsule directory is filled in once the run
  loads; until then — or for a seal alert raised before the failed directory was recorded — a
  visible `<capsule-dir-of-…>` placeholder stands in. **Nothing is
  executed from the panel** — it issues no POST unless you submit the incident form below, and every command and flag is checked against
  the generated CLI catalog by a unit test.
**No guessing.** When a record links no run, the panel says so: *"No run linked — the alert
source did not record a run id"* (or, for an incident, that it was opened without run ids).
Today only `ops.seal.verify_failed` records anything run-related: the directory that failed
(`capsule_dir`), the first evidence file that no longer matches the seal (`first_divergence`,
file granularity), and `claimed_run_id` — the run id **named by the failed capsule's own
`capsule.yaml`, which the failed seal does not vouch for**. A tampered capsule can name an
innocent run, so the panel labels it *not verified — verify independently*, does not load it,
and points every command at the failed capsule instead. A seal alert's subject
`capsule:<id>` is the seal's capsule id, a digest of the signed payload, and is never turned
into a run id. Alerts raised before this change carry none of these fields. Quota, rate-limit, policy, drift and backup alerts are
about a system condition, not one run. An incident links runs only when it is opened with
`nova incident open … --run-id <run>`, or with the dashboard form's **Linked run id** field
(in **Incidents** → **Open incident**, or **Open incident from this alert**, below).
**Verification status** is what the record says: a seal alert is shown as a *recorded* failure
with its time; everything else reads **not checked here** — the panel never runs a check.
API: `GET /api/alerts/recent` rows carry four additive, nullable fields: `capsule_dir`,
`claimed_run_id` (not verified, as above), `first_divergence`
(`{path, reason, stream, divergent_files}`) and `failed_run` (`{state, run_id}`); see
[Monitoring](ops/monitoring.md) (§ “Dashboard read endpoint”).
**Exact or lower-bound counts** *(experimental)*. The **recent alerts**, **critical** and **delivery failures** tiles show a plain number only when the bounded read is provably complete (`truncated: false`, no `unreadable_lines`, and a `total` below the 100 requested); otherwise they read *at least N* (critical and failures say *of the N shown*) and a note names why — never a truncated count as the total.

**Source and time range of the tiles** *(experimental)*. A line under the tiles names the request behind them (`GET /api/alerts/recent?limit=100`) and the range the rows cover, computed from the rows themselves in UTC: *Shows all N alerts the server holds, from … to …* when the read is provably complete (same proof as the counts), otherwise *Shows the N alerts returned … Alerts outside this range may exist and are not listed.* An empty feed reads *the server read all of its alert logs and found none* only with that proof; without it the line says *not a confirmed zero*. A row whose timestamp cannot be read is left out of the range and counted in the line. This is a read-only description of the current page; a range filter is **planned**, not built. Covered by `tests/unit/triage-alert-window.test.tsx`.

**Limits of the other operations views** *(experimental)*. Their figures have no per-metric drill-down, and each view says so next to them:

| View | What a figure is | What cannot be opened |
|---|---|---|
| Ops and Admin diagnostics | `GET /api/doctor` rows; on Ops, also whether the daemon socket accepts a connection now | nothing behind a row's detail text; no daemon history |
| Storage, WORM setup check | the bucket's default Object Lock retention at the moment the button is pressed | no object is read back; no history |
| Storage and Infra, object store | chunk count and total size of chunk files in the local store folder (NovaFabric does not write them, so a dash is usual; never a count of an S3 bucket's contents) | no per-chunk list. The WORM score, chain head and put p99 are not collected, so neither view has a tile for them (`GET /api/storage/stats` still returns the three keys as `null`). The manifest chain below lists only the newest record of the newest chains |
| Storage and Infra, collector | the summary an external writer put in the health file | the events behind spool lag, signing p99 and events/sec |
| Home, System Health marks | a key folder exists, an `opa` program is on the server's `PATH`, a signing profile loads | nothing is signed or evaluated, so a green mark is not a working part |
| Analytics tiles | sums over the runs index for the chosen days; *failed* is every recorded status other than success; *worst daily p95* is the highest per-day value | the tiles open nothing; the charts and table below show each day. A run with no recorded duration is left out of the percentiles |

The Infra **Backups** card lists the backup sets its count covers, and says when that list is partial. Covered by `tests/unit/metric-limits.test.tsx`.

**With no alert endpoint configured** *(experimental)*. The built-in alert sources record nothing unless a `NOVA_ALERTS_*` endpoint is configured in the process that raises the alert, so an empty feed is not an all-clear. When the server reports `alerting_configured: false`, the tab says so, a zero tile reads *unknown*, a non-zero tile reads *at least N*, and the source line says *not a confirmed zero*. The server can only report its own setting: set the endpoint for the server and for the commands that should raise alerts (for example `nova verify`). The **Alert Digest** report says the same: its JSON carries a `notes` list, and the Reports tab and the HTML/PDF export show it (CSV does not; `tests/serve/test_alert_digest_alerting_off.py`, `tests/unit/report-notes.test.tsx`). Covered by `tests/unit/triage-alert-unconfigured.test.tsx` and `tests/live/serve-smoke.spec.ts`.

**The journey on a real server** *(experimental)*. A jump from an alert's triage panel to a run view is a browser history entry: **Back** returns to Alerts, **Forward** opens the view again, and focus moves to the main region. `tests/live/alert-triage-journey.spec.ts` drives this by keyboard only against a real `nova serve`, at 1280 px and 390 px wide: a changed sealed capsule fails `nova verify`, and from that alert the operator opens the run, its Events view and its Integrity checks, runs the verification, and comes back each time.

**What this alert points to** *(experimental, second slice)*. For an alert, the panel lists
these references, each either a link to another view of this dashboard or a sentence naming
what is missing:
- **Capsule that failed** (seal alerts that record the failed directory) — *Open the failed
  capsule* and *Open the failed capsule's Integrity checks*. The server says which of its runs
  that directory is, by its place in the capsule store and never by its `capsule.yaml`, so the
  link opens the directory that failed, as it is now. When the manifest names a different run,
  the panel says so. There is no link, and the reason is given, when the capsule was moved or
  deleted, is outside this server's store, is or contains a link, or the store cannot be read, or
  when the server is too old to answer. The panel names no cause: the alert records only that
  the check failed. Covered by `tests/unit/triage-failed-capsule.test.tsx`.
- **Run** — *Open in the Run Explorer*, only when the alert carries `claimed_run_id`; badged
  **not verified**, for the reason above.
- **Recorded event** — the same run's **Events** view with nothing selected. No alert names a
  recorded event of a run (the seal check compares whole files), so the panel says so. The
  alert's own id is its delivery record in the audit log (delivery rows) or its
  `ops.*` event in the local events log (emitted rows), not an event of a run.
- **Evidence (verification)** — the same run's **Integrity** checks. They check the capsule the
  store holds for that run id, which may not be the directory that failed, and nothing is
  verified until **Verify** is pressed there. The alert carries no evidence bundle id.
- **Alert rule** — never a link: alerts carry no rule id; each `ops.*` type is raised by a
  built-in source.

With neither a run id nor a failed directory (every quota, rate-limit, policy, drift and backup
alert, and seal alerts raised before the fields existed) no link is built. Each link is checked against the
server's `/api/version` capability list (`runs`): when the server does not serve the view,
the link is replaced by why and how to enable it. While that answer is pending or unknown,
the link is shown and the server answers.
**Open incident from this alert** *(experimental)*. An alert's panel ends with one action:
**Open incident from this alert…** opens the same form as **Incidents** → **Open incident** in
a dialog (focus moves to its first field; **Esc** cancels and returns focus to the button).
The title is prefilled with the alert type, and when the alert carries `claimed_run_id` the
**Linked run id** field is prefilled with it, badged **not verified** with the same caveat as
above — clear the field unless you have checked that run. Nothing changes until you press
**Open incident**; the server then writes the incident (`POST /api/incidents`, the same record
as `nova incident open`) and a dashboard audit record. The action needs the `operate` scope:
the panel reads `open_access` from `GET /api/incidents` and, for a credential without it,
shows the button disabled with the scope it needs and the scope it holds. When the server does
not serve incidents (its `/api/version` capability list lacks `incidents`), the action is
replaced by the shared "not available here" state with `nova incident open` as the CLI
equivalent. When either answer is unknown (an older server), the button is offered and the
server's own answer is shown if it refuses.
**Not provided: acknowledge, silence, assign or resolve on an alert.** Alerts here are derived from
the audit log and `ops.*` events and have no state of their own in NovaFabric. In particular there
is **no resolved state**: a row says that an alert was raised or delivered, never that its condition
has ended, and an alert missing from the feed is not a resolved one. Silencing,
acknowledgement, escalation and assignment belong in your alert receiver (Alertmanager,
PagerDuty, …), which gets the alert through the `NOVA_ALERTS_*` delivery.
Not in this slice — **future design** (tracked in issue #276, not implemented): tenant-scoped
alert feeds in server mode, linking an alert to the exact event inside a run, and adding run
ids to an existing incident.

### Search inside runs *(experimental — ADR-0204)*
A **Search inside runs** button sits under the search box of the Runs list. It opens a panel that searches the text
that runs stored, as `nova search <text>` does: model calls, tool calls, the trace and the
run record, as stored. The search box of the list itself still matches run ids and commands
only. The panel reads `GET /api/runs/search?scope=content`; it sends nothing before you
choose **Search**, and it sends no write.

- **The form.** The text, and optionally a status, a first and a last day, and the most runs
  to return (20, at most 200). All words must match, and a word that ends in `*` matches the
  start of a word. Under the form is the `nova search …` line of the same search, to copy.
- **The results.** For each run: its id (a link that opens the run; the panel closes), its time
  and status, and its matches. A match names the stream, the record and the line, and shows a
  piece of the text with the matched words marked. That piece is shown as text and is never
  read as markup. Opening the panel again shows the same results without a new request.
- **What the results do not cover.** When more runs match than the limit, the panel says so:
  there is no next page, so raise the limit or narrow the search. A run with more matches than
  the eight returned says so. When runs within the filters are only partly in the index, a
  note gives their count and the first ids, and an empty result reads *No match in the
  indexed text*, not *No run matches*. A run whose seal does not verify is badged
  *seal invalid*.
- **Failures.** A query the server refuses, a server whose SQLite has no full-text index
  (HTTP 501), a token the server refuses and a failed request each have their own message.
  None of them is shown as no match. A new search cancels the one on its way, and a late
  answer is dropped.
- **Limits.** The panel cannot restrict the search to one stream (`--stream`) and does not
  rebuild the index (`--reindex`): both stay in the CLI. The searched text is not put in the
  address bar. A remote `nova server` has no content search yet (**planned**, no target
  version).

Covered by `tests/unit/run-content-search.test.tsx` and `tests/e2e/dashboard-run-search.spec.ts`.

### Honest aggregates and the Runs aggregate strip *(experimental — ADR-0234)*

Every run aggregate the dashboard serves now carries an `aggregate` verdict. When the number
cannot be computed faithfully, the endpoint **refuses** — it says why and what would make it
computable — instead of returning a zero or a partial total.

| Endpoint | Refuses when | What the response holds then |
|---|---|---|
| `GET /api/analytics/summary` | no runs index while capsules exist (`source_unavailable`); the index holds fewer runs than the capsules on disk (`truncated_source`); the caller passes a filter-bar text `f`, a status other than `all`, or a search `q` it cannot apply (`unpushable_filter`) | `totals: null`, no buckets |
| `GET /api/stats` | the runs index is behind the disk, or there is no index and the store is over 2,000 capsules (`truncated_source`) | `run_count`, `failed_run_count`, `passed_run_count`: `null` (asset counts unaffected) |
| `GET /api/cost/report` | the store did not answer (`source_unavailable`); **every** call in the window is unpriced (`absent_contributor`); a run's `model-calls.jsonl` cannot be read and no other call has a cost (`absent_contributor`; with other costs the total is a stated lower bound with `unreadable_runs`); the only calls are stored under `default` or `(unknown)` and `NOVA_COLLECTOR_TENANT` names another tenant (`absent_contributor`); reading the capsules, more than 2,000 were written in the window (`truncated_source`) | `totals: null`, or `cost_usd: null` with the exact token counts kept |
| `GET /api/reports/{cost-burn,throughput,executive-summary}` and their `/export` artifacts | the runs index is behind the disk, or there is no index and the store is over 2,000 capsules (`truncated_source`) | JSON: no rows; CSV and HTML/PDF export: **409** with the verdict, so no downloaded file carries the numbers without the refusal |
| `GET /api/runs/cost-summary` | (unchanged — the first consumer of the rule) | |

- **A measured zero stays zero.** An empty window over a complete index is a computable `0`;
  there is no refusal for "the number is small".
- **Partly unpriced cost is a stated lower bound**: computable, with `unpriced_models`,
  `unpriced_calls` and `cost_is_lower_bound: true` in the verdict's notes.
- **Small samples are flagged, not refused.** Each analytics bucket carries
  `duration_samples`; buckets whose p95 rests on fewer than 20 runs are listed in
  `notes.small_sample_buckets`.
- **A success rate over zero runs is `null`** (undefined) in the executive summary, not `0.0`.
- With no runs index and more than 2,000 capsules, the Runs tab says **Partial list** with the
  number read and the number on disk, shows the failed-run totals as `at least N`, and the sidebar
  shows no run count. See [reads with no runs index](api-reference.md#reads-with-no-runs-index).
- The ClickHouse branch of `/api/cost/report` does not read pricing coverage
  (`pricing_coverage_checked: false` in the notes); `/api/runs/cost-summary` does.

**The Runs aggregate strip** ([where it is](#where-the-runs-controls-are-experimental)) shows one
bar per day over the current date
window, with a runs / failed / p95 toggle and the window's totals. It sends the Runs view
state to the server, so with a filter, status chip or search applied the strip shows the
refusal — *the run aggregate can only be narrowed by date…* — and its toggles are disabled
with that reason as their tooltip, rather than charting a different set of runs than the
list. Analytics, Home and Reports render refusals the same way. Clicking or dragging across
bars to filter (ADR-0234 D1 navigation) is **planned**.

| Tab | Group | Since | What it does |
|---|---|---|---|
| Home | Overview | v0.8 | Journey cards, status bar, resume session |
| Analytics | Overview | v0.62.0 | Time-bucketed run analytics from the runs index: volume + failure stacked bars, duration p50/p95 lines, stat tiles, 7/30/90-day ranges, chart/table toggle (`/api/analytics/summary`) |
| Alerts | Platform | v0.63.0 | Operational alerts feed (quota/rate-limit/policy/drift/seal/backup) + delivery outcomes from the audit log; severity badges, stat tiles, live refresh (`/api/alerts/recent`, ADR-0192); per-row **Triage** panel (experimental, see [triage panel](#alert-and-incident-triage-panel-experimental--issue-276)) |
| Runs | Runs & Debug | v0.7 | Run list, search/filter, **Search inside runs** (the stored text, experimental), inspect capsule, validate, replay, verify; capsule tree, run lineage edges, secret scan (v0.46.0); **v0.64.0:** per-run **Forensics** timeline view (`/api/runs/{id}/forensics-timeline`, P5) + saved filter presets (E2); **v0.103.0 (experimental):** filter bar (`/api/filter/*`, ADR-0232/0233), full view state in the URL, capsule explorer with summary strip + **Integrity** and **Lineage** views — see [Runs view state](#dashboard-tabs-complete-inventory) |
| Diff | Runs & Debug | v0.7 | N-run comparison (2–5), word-level diff, mutation badges; **experimental:** aligned A/B comparison with the first divergent step and the selected pair's fields side by side (see [Aligned comparison](#aligned-comparison-and-first-divergence-experimental)) |
| Registry | Govern & Promote | v0.7 | Asset lifecycle: eval, promote, rollback, register, suggest-register, unregister |
| Governance | Govern & Promote | v0.16.0 | Classify (EU AI Act/NIST/OMB), audit (6 profiles), export-examiner, policy sign. The audit, examiner, Annex IV and OWASP assurance panels name the run each result is for and show it only while the run field names that run. **Experimental:** human-oversight records of one run (`hitl thread show`, `hitl override list`, `hitl rationale show`), read-only; signatures, context receipts and delegation hops are checked only by the CLI |
| Eval | Govern & Promote | v0.55.0 | Eval suites (`eval list`), run a suite (`eval run`), regression compare (`eval compare`). **Experimental:** the scores of one run, eval cards and score definitions (see [Eval screen](#eval-screen-experimental)); submit an externally computed score to a run (`score submit`, operate scope) |
| Risk | Govern & Promote | v0.55.0 | OWASP LLM assurance (`assure`), secret scan, failure attribution (`diagnose`), risk-tier classify, MCP scan. Each result card names its run and shows only while the Run ID field names that run; a failed vocabulary read says so |
| Lineage | Provenance & Trust | v0.7 | Provenance / blast-radius / replay-chain DAG, interactive query, OpenLineage/PROV export |
| KG | Provenance & Trust | v0.17.0 | Capsule knowledge graph: query, audit, entity queue, alias mgmt, ingest |
| Dashboards | Overview | v0.103.0 (experimental) | Portable ADR-0235 dashboards and widgets from `$NOVAFABRIC_HOME/dashboards`, `ratio()` (ADR-0236), validate-and-save editor; `g 4` (see [Dashboards view](#dashboards-view-experimental--adr-0235--adr-0236)) |
| Cost | Overview | v0.17.0 | Cost report, pricing, burn analysis (ClickHouse-backed); **v0.64.0:** cost-analytics tools trio — attribution / fairness / usage-breakdown (`/api/cost/{attribute,fairness,usage-breakdown}`, P6) |
| Schema | Compliance | v0.17.0 | Schema registry (JSON Schema + proto3) |
| Evidence | Provenance & Trust | v0.9 | Bundle list, server-side verification (the `nova verify <bundle>.zip` verifier + TSR + Merkle), download. **Experimental:** [evidence of one run](#evidence-of-a-run-experimental) (what its seal, completeness account and bundle prove and do not). **Experimental:** the records a run stored about itself, by run id: media provenance (`provenance show`, `provenance output`, `provenance watermark show`) and frontier safety (`safety control show`, `safety tripwire list`, `safety signal list`) and embodied-agent records (`embodied odd show`, `embodied sim2real show`, `embodied teleop list`, `embodied timing show`) and declared lab records (`science lab show`, `science instrument show`) and conversation records about people (`consent show`, `hitl context show`, `hitl handoff list`) and the model checkpoint chain, trust path and liability-attribution chain (`model chain show`, `trust-path show`, `insurance liability show`), read-only and not checked again |
| Audit | Provenance & Trust | v0.7 | Dashboard mutation audit log, action-type filter |
| Holds | Govern & Promote | v0.11 | Place/release legal holds, sidebar badge count |
| Policy | Govern & Promote | v0.11 | Interactive OPA/Rego check, ALLOW/DENY badge (`NOT EVALUATED`, treated as a denial, when nothing was evaluated), explain trace. **Policy Explain** searches the dashboard's audit log, not the hash-chained log `nova policy explain` reads by default. It reports a missing audit log as an error, and says "No entries found" only when the whole log was searched; a search that stopped early says older entries were not searched |
| Seal | Provenance & Trust | v0.13.0 | NovaSeal verify, Sigstore sign/verify, linked-envelope proposals, bypass; **v0.98.0:** trust-surface views — **Trust Radar** SVG glyph (ADR-0173) and **Redaction X-Ray** heat overlay + coverage meter (ADR-0174), reading `/api/runs/{run_id}/{trust-radar,redaction-xray}`. An unverifiable guarantee renders `n/a` (hollow tick, excluded from the claim polygon), never `fail`; the X-Ray shows paths and states only — never a field value |
| Spine | Provenance & Trust | v0.56.0 | Accountability Spine: per-run energy receipts + conservation check (ADR-0093), append-only ledger verify (ADR-0094), structured safety case (ADR-0095) — read-only (`/api/runs/{id}/{energy,ledger,safety-case}`). Each card names the run it was loaded for and is hidden while the Run ID field names another run; the first 20 energy receipts are listed and the card says how many more there are |
| Compliance | Compliance | v0.15.2 | GDPR RoPA, AI-SBOM, NIST RMF, CRA coverage, erasure, audit bundle/verify (8+ panels). The C2PA, RoPA, tool-permission and NIS2 panels name the run each result is for and show it only while the run field names that run |
| Incidents | Compliance | v0.55.0 | EU AI Act Art. 73 incident records with a live reporting-deadline clock; open/list/transition (previewed and confirmed)/export (AIM, NIS2); per-row **Triage** panel (experimental); the full record and every reporting deadline of one incident, by id (experimental). A failed incident-store read is shown as an error, never as "No incidents recorded"; a list capped by the server says how many incidents exist |
| Capture | Runs & Debug | v0.7 | Capture matrix (4 runners + distributed + MCP/API proxies), adapters, recent capsules (a failed read of them is shown as a failure, not hidden) |
| Infra | Platform | v0.12.6 | Phase 0–6 component status cards (NovaSeal, Collector, OCS, MetaDB, Lineage, …); **v0.64.0:** **Backups** card (`/api/infra/backups`, P7 — read-only manifest listing) + **Maintenance** card of idempotent confirm-gated safe mutations (reindex-runs / topology re-seed / KG rebuild, P8-P10). **Storage Operations** names the bucket and endpoint an Object Lock result is for, and the run an inspection is for; each result shows only while its fields still hold those values |
| Storage | Platform | v0.55.0 | WORM object-store stats/validate/inspect, manifest chain, collector status, **experimental:** [retention preview](#retention-preview-experimental) (`retention status`, `plan`, `explain`; removes nothing), the `nova db upgrade` command to copy (the dashboard API does not run schema migrations), gated rebuild-metadata-db (**limited**: the button sends no source, target or prefix; it uses the backend in the server's `NOVA_OCS_BACKEND`, and is offered only when the server can open that store ([details](#when-the-metadata-rebuild-is-offered)); it writes `$NOVAFABRIC_HOME/exports/nova-metadata-rebuild.db`, shows that path, leaves the live database as it is, and every confirmed attempt is audit-logged as `rebuild_metadata_db`), system-card export (confirmed first: it signs with `$NOVAFABRIC_HOME/keys/ed25519.pem`, created if missing, and the server keeps no card file; after signing, the tab offers the signed card and the public key for download and shows the `nova verify-envelope` command that checks them; every attempt is audit-logged as `export_system_card`). A passing check of the two downloads does not show who holds the key: compare against the id from [`nova export-system-card --show-key-id`](./cli-reference.md#nova-export-system-card-capsule_dir) with `nova verify-envelope --expected-key-id` |
| Ops | Platform | v0.55.0 | Installation diagnostics (`doctor`), warm-daemon liveness (read-only). No JWKS flush: `nova serve` checks no OIDC tokens, so the tab gives the `nova server flush-jwks-cache` command |
| Admin | Platform | v0.7 | Token management, role management (API v0.14.3; UI partial), new-run-id, capsule migration. Schema upgrade and JWKS flush are commands to copy, not buttons. Migrating a capsule, indexing runs, and assigning or revoking a role ask first ([details](#admin-writes-that-ask-first)). A failed reload keeps the tab (and an open issue-token dialog) under a *Stale: could not refresh tokens and roles* notice; only a failed first load replaces the tab. In the experimental five-area layout the panels are grouped under **Access** (session, tokens, API keys, roles, JWKS cache), **Diagnostics** (new run ID, `nova doctor`) and **Maintenance** (indexing capsules, database operations), with a link to each at the top |
| Commands | Platform | v0.8 | 13 hand-curated command builders at launch; **v0.60.0:** now mirrors the **complete** CLI (every `nova` command, 398 today — the `// Commands:` header of `generatedCommands.ts`) via an auto-generated registry — see the CLI-parity row below |
| Reports | Reports & Export | v0.17.0+ | 9 report templates (see below) |
| Export | Reports & Export | v0.64.0 | Export Center hub (E1) — the server-catalog-driven registry export panel (`/api/compliance/export/kinds`) plus a jump-link directory to the evidence / lineage / reports / compliance export surfaces |

**Reports tab — 9 templates:** run-history, eval-regression, capsule-compare, cost-burn,
throughput, evidence-inventory, policy-audit, seal-verification, release-comparison.

**Compliance tab panels:** GDPR Art.30 RoPA, AI-SBOM (CycloneDX ML-BOM), NIST AI RMF, AI-SBOM
coverage/CRA deadline, GDPR erasure request/status (real DEK destruction since
ADR-0210, **experimental** — PII is unreadable afterwards only in capsules captured with `--pii-subject` (ADR-0314), `confirmed: true` required), audit coverage/bundle/verify, C2PA,
RO-Crate, EU AI Act Art.12.

**Governance tab panels:** risk classification, audit-profile coverage, examiner export, policy
signing, regulatory vocabularies + manual classification + eval suites/run (v0.46.0).

**v0.46.0 parity additions (12 panels across 7 tabs):** eval suites list + eval run
(Governance), policy inventory + policy sign (Policy), regulatory vocabularies + manual
classification (Governance), generate AI-SBOM (Compliance), reindex capsules (Admin),
distributed capsule tree + run lineage edges + secret scan with `--fail-on` gate (Runs),
lineage-store deployment profile (Infra).

**v0.55.0 coverage additions:** 5 new tabs (Eval, Risk, Storage, Incidents, Ops) plus
**Seal → Ratchet** (`seal ratchet init/rotate/status`) and **Evidence → Assertions**
(`evidence completeness/bind`) panels, surfacing ~30 previously CLI-only commands. Destructive /
process-control actions (DB rebuild, ratchet rotate) are confirmation-gated and daemon control is
read-only over HTTP ("safe mutations only"). New cross-cutting UX: app-wide toast notifications, a
unified action/confirm pattern, a virtualized data table, per-tab help, deep-linkable tabs
(`?tab=`), and global entity search (runs/assets/incidents) in the ⌘K palette.

> The dashboard server declares **217 REST route handlers** (counted 2026-10-23 as
> `@app.*` / `@router.*` `get/post/put/delete/patch` decorators under
> `src/novafabric/serve/`, excluding WebSocket routes; 3 of them are the TV-5 router
> that only `nova serve --tv5`/`--topology` mounts). The runtime OpenAPI document lists
> 210 operations (216 with `--topology`), because a few routes are excluded from the
> schema — the full machine list is in [`api-reference.md`](api-reference.md) (and
> `GET /api/openapi.json` at runtime).

---

### Eval screen *(experimental)*

The **Eval** tab (`g e`, or "Eval" in the command palette) answers one question about a run: how good is
it, by which scorer, and can you trust the score? Reading needs a server started with
`nova serve --experimental --console-read`; on another server the screen says so once and sends no read,
while running a suite, comparing and submitting a score work as before.

- **Scores** (`nova eval score list`). Pick a run or type its id, then **Show scores**. The run is kept in
  the address (`?tab=eval&run=<id>`). The table shows criterion, value, source, evaluator, the digest of
  the eval card and whether that card's signature was checked. The values are what the run records; the
  console does not check them. A score that a later record corrects or withdraws says so under its
  criterion and in the Record column, and a source that came from another tool reads *claimed by another tool*.
- **Can these scores be trusted?** The console makes one check, a card signature against a public key you
  give. Rater agreement, benchmark contamination, the suite chain, the dataset version and the gate are
  listed as **not checked here**, each with its command. A warning of the server about the scores, such
  as a run whose seal does not verify, is repeated here. With a warning or a cut list the card line is
  never marked as passed.
- **Eval cards** (`eval card show`, `eval card verify`). Give a card as `id@version`. **Without a public
  key no signature is checked**, and the screen says that. With a PEM Ed25519 public key, the result says
  whether the signature matches that key, which does not say who holds it, and the scores that name the
  same card digest show the same result. The result shows the fingerprint of the key; editing the key
  removes the result and the marks. The browser sends nothing but one PEM Ed25519 public key: a private
  key, a JWK or any other text is not sent. The signer the card names is shown as a claim.
- **Score definitions** (`eval score config list`, `show`, `get`). The newest version of each, all
  versions of one, or one by name, `name@version` or digest.
- **Copy only.** Every other `nova eval` command is listed with the reason it does not run here (it writes
  a file or a record, needs a file you hold, or has no read on the server) and a link to its form in the
  Commands tab. `eval agent` runs from the Registry tab.

## Install + run

```bash
# 1. Install the optional [serve] extra (FastAPI + uvicorn, both Tier-A licenses)
pip install 'novafabric[serve]'

# 2. Start the server (--experimental is mandatory)
nova serve --experimental

# 3. Open the link the panel prints (it carries a single-use ticket, not the token).
# Or open /dashboard and paste the token into the connect form.
```

Notable flags:

| Flag | Default | Purpose |
|---|---|---|
| `--experimental` | (required) | Acknowledges the experimental gate. |
| `--port` | `4321` | TCP port. |
| `--host` | `127.0.0.1` | Bind address. Refuses non-localhost without the hidden `--insecure` flag. |
| `--capsule-dir` | `$NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules` | Where to look for capsules — the directory `nova capture` writes to. |
| `--db-path` | `$NOVAFABRIC_DB_PATH`, else `$NOVAFABRIC_HOME/registry.db` | Registry/lineage SQLite path; the startup panel prints the resolved path. |
| `--no-browser` | off | Don't auto-open a browser tab. |
| `--topology` | off | Enable the live topology dashboard (`/topology/`). |
| `--tv5` | off | Enable the experimental 3D topology view (implied by `--topology`). |
| `--console-read` | off | Mount the console's [read operations](api-reference.md#console-read-operations-experimental), `POST /api/console/read/*` (**experimental**). The Commands tab then offers **Run on the server** in the form of each of these commands. |
| `--topology-louvain-resolution` | `1.0` (or `NOVA_TOPOLOGY_LOUVAIN_RESOLUTION`) | Louvain clustering resolution. Lower values merge into fewer/larger clusters; higher values split further. |
| `--tls-cert` / `--tls-key` | off (or `NOVA_TLS_CERT_PATH` / `NOVA_TLS_KEY_PATH`) | Serve HTTPS directly (ADR-0241, first-party TLS). Both are required together; the key file must be mode 600. |

Stop with `Ctrl+C`. The session token is **not** rotated per start: it persists in
`$NOVAFABRIC_HOME/.serve-token` (or is pinned with `NOVAFABRIC_SERVE_TOKEN`) so the same
token is accepted after a restart. Browser sessions are not kept, from a link or from a pasted token: paste the token
again, or open a new link (`nova serve --new-link`). Delete the file to rotate it (`serve/auth.py`).

**After an upgrade or a rollback.** Restart `nova serve`, sign in again and reload any page that was
left open: it still runs the previous build and may ask for a file that is no longer installed.
`nova serve` sends the HTML pages with `Cache-Control: no-cache`, so the browser asks for them again
and you do not need to clear its cache. Interface settings stay in the browser; saved views are `nova view` files on the server
(in the browser only where the server cannot keep them)
(see **What the browser forgets** under [Security model](#security-model)).

**Compressed dashboard files (experimental).** `nova serve` sends the dashboard's own `.js` and `.css`
files gzip-compressed to a browser that accepts it; on the built files this is under a third of the
size. A request for a range of a file is answered from the file as it is. Nothing else is compressed,
and no `/api` answer: compressed beside text that somebody else wrote, a captured secret shows through
in the length of the answer. Leave compression off for `/api` in a proxy in front of the server.

### Topology view modes

The topology dashboard (`/topology/`) offers a **view-mode switcher** over five
complementary lenses on the same data — pick the right one for the task:

| Mode | What it shows | Best for |
|---|---|---|
| **Cluster** (default) | 2D force layout of cluster super-nodes, sized by agent count; click a cluster to expand its agents | Structure overview + drill-in |
| **Call-graph** | 2D layered (dagre) layout following the directed run → model → tool flow | Reading call direction/hierarchy |
| **Treemap** | Rectangles with area proportional to agent count | Spotting the biggest clusters at a glance |
| **Table** | Sortable, searchable exact list of clusters | Precise lookup; the anti-hairball |
| **3D (experimental)** | Three.js orbit view (TV-5); labels appear on hover/selection, drawn with a font bundled in the viewer (JetBrains Mono, Latin subset; a label with characters outside it is not drawn, and nothing is fetched from the internet). The header names the window on the canvas; a snapshot that fails to load is reported with the window still shown | Spatial exploration (not default) |

Graph modes provide on-screen **+ / − / Fit** zoom controls. Labels are
decluttered — only large, hovered, or selected nodes are labeled — so the
full-graph view stays legible at scale. Clusters whose only member is a single
agent (e.g. runs with no captured model calls) are collapsed into one "misc"
super-node rather than scattered as visual noise.

**The 3D code is loaded on demand** *(works today)*. Opening the page does not download Three.js: the browser fetches it when you open the 3D
view for the first time. Until it is there the view says that it is loading. If it cannot be
fetched, the view gives the reason and a **Retry** button, and the other views stay usable. If
Retry does not help, reload the page: after an upgrade of the server, a page opened before it
asks for a file that is no longer there.

**Without WebGL** *(works today)*. The Cluster, Call-graph and 3D views draw with WebGL.
A browser that gives the page no WebGL context does not draw them. This happens when
WebGL is turned off, the machine has no usable GPU driver, or the driver is
blocklisted. The page then opens on the **Table** view with a plain notice saying the
graph views need WebGL. The Table and Treemap views list the clusters as usual; a cluster
cannot be opened from them, because there is no graph to open it in, but the Table view
still lists its agents and links (below). The three WebGL
views are disabled, and each says why in its title. The page checks this once when
it opens. If the graph renderer fails to start even though a context was available,
the page falls back the same way rather than going blank. With WebGL, nothing changes.

**Agents and links as tables** *(works today)*. In the **Table** view, **list agents and
links** on a cluster's row shows what the graph only draws, as tables: the cluster's agents
with their type and state, the links between them, and the number of links to and from each
other cluster. It needs no WebGL, moves focus to the list's heading, and leaves the graph
views as they were. **Close the list** returns focus to the row's button.

A list is what was there when it was read. It does not change under the reader, so a screen
reader hears one sentence per list and nothing for the live changes after it; **List again**
reads it anew. When the request could not be sent or the connection drops before the answer,
the list says so, and after the clusters were grouped again it is marked as read before. A
table draws at most 500 rows and says how many there are. Links between single agents of
different clusters are not listed, only their number per pair of clusters.

**When a load fails or the data may be old** *(works today)*. The viewer keeps the last good data on screen and says what is wrong:

- **Nothing loaded yet:** the message gives the reason, for example `HTTP 500`, and a
  **Retry** button. The other views stay usable.
- **A reload failed:** the graph, table or treemap stays, marked as "from the last
  successful load", with **Retry**. The Table view also has a **Refresh** button.
- **Only the clusters loaded:** the graph shows them and says that the links between
  clusters are missing, with **Retry**.
- **3D view:** a failed window list or snapshot can be retried. A closed live connection
  is stated in words, because a newer window then does not show itself.

- **The server could not lay out or group the graph:** the viewer says so. After a failed
  layout the clusters stand on a plain spiral, and their places mean nothing; after a failed
  grouping the clusters are those of the last grouping that worked.

The viewer reads the clusters again by itself when the server regroups them and when a
dropped topology stream reconnects. Such a reload closes clusters that you had expanded.
This also happens while the Treemap, Table or 3D view is open: the hidden graph is not drawn then, and
it shows the newest data when you go back to it.

**Where the clusters stand** *(works today)*. The server lays out the clusters, not every node,
so a graph of any size needs no extra package. The same graph always gets the same places, and no two
clusters share one. Up to 400 clusters, linked clusters pull each other closer; above that they
stand on a spiral, linked clusters one after the other. The members of a cluster that you expand
stay in its own area.

**On a server without `--topology`** *(works today)*. `nova serve` mounts the topology
routes only with `--topology`. Started without it, it still serves the `/topology/`
page, but every topology route answers HTTP 404. The page then says live topology is
not enabled on this server and gives the command to enable it on the server host:
`nova serve --experimental --topology`. The dashboard's **Topology** button already
explains this before opening anything when the server's `/api/version` says
`topology` is not served. The page covers the other ways in: a bookmark, a typed URL,
or a server whose capability list could not be read.

**Token handling** *(issue #278; works today in the topology viewer and the dashboard
bundled with `nova serve`, since v0.110.0)*. When the viewer is served on the same origin as
the dashboard (the bundled case: `nova serve` serves both), the **Topology** button
opens `/topology/` with no token in the URL, and the viewer reads the dashboard's
stored connection (`localStorage`, `novafabric.serve-token` / `novafabric.serve-base`).
It uses that token only when the stored server URL is the viewer's own origin, so a
token saved for another server is never sent to this one. What is stored is a cookie
session's page key; a token the dashboard holds in memory only is handed over by the
message described next. When the dashboard is
connected to a server on another origin (which that server allows only with
[development CORS](api-reference.md#cross-origin-dashboards-development-cors) on), the button opens the same `/topology/` URL,
also with no token in it *(since v0.115.0)*. The viewer keeps a link to the dashboard
tab and asks it for the token, and the dashboard answers with `postMessage`: only to a
tab it opened, and only while that tab shows the connected server's origin. The viewer
takes the answer only from the window that opened it and only from a dashboard origin:
`localhost` or `127.0.0.1` on port 4321 or 4322 (the origins `nova serve` can accept a
cross-origin dashboard from), or its own. Another page that opens `/topology/` cannot
give it a token. A page you serve on one of those two ports is trusted as a dashboard.
What the dashboard answers with is not its own token: it asks the server for a
read-only credential that ends after 15 minutes, or when the session that asked for it signs out (`POST /api/topology/credential`, *experimental*,
since v0.121.0) and passes that on, so a viewer on another origin can
read the topology but change nothing, and what it holds stops working by itself. A server without
that route gives the dashboard nothing to pass on, and the viewer says its token is missing; update
the server. The credential received this way is held in memory only, never in browser storage, so a
reload asks the dashboard again, which is also how the viewer gets a new one once 15 minutes have
passed: keep the dashboard tab open. If it is closed, reloaded
or connected to another server, the viewer says to open Topology from the dashboard
again. A viewer served by a server older than this does not ask; the dashboard says so
after 15 seconds, and Topology is opened from that server's own dashboard instead. A
`/topology/?ticket=…` link (the one `nova serve` prints) is exchanged for the
[session cookie](api-reference.md#browser-sessions-the-dashboard-link-and-its-cookie), and the
viewer holds no token. A `/topology/?token=…` link does not sign in: `token` and `access_token`
are only removed from the address bar. The
order is: a ticket in the URL, then the answer of an opening dashboard, then the tab's
`sessionStorage` copy of its cookie session, then the dashboard's same-origin connection. When the
server answers `401` (for example after `nova serve` restarted with a new token), the
viewer removes the tab's copy, stops its streams, says the token was refused, and does
not offer that token again on the page: connect the dashboard again and reopen the view.
Every HTTP request the viewer
makes (`/topology/clusters`, `/topology/cluster-edges`, `/topology/cluster-list`,
`/api/tv5/windows`, `/api/tv5/snapshot/{id}`) sends `Authorization: Bearer <token>`
with no token in the URL. A browser cannot set a header on the WebSocket
`/topology/stream`, the TV-5 WebSocket `/api/tv5/ws` or the `EventSource` metrics stream
`/metrics/stream`, so the viewer asks for a single-use
[stream ticket](api-reference.md#live-streams-tickets-and-token-re-checks) before each
connection and puts that in the URL.

**The risk of the kept link.** The dashboard cannot open that tab with `noopener`, because
the hand-over needs the link. A cross-origin viewer therefore holds `window.opener`: it
cannot read the dashboard's page or storage, but the page the connected server sends could
navigate the dashboard tab to another address, for example one that imitates the
dashboard's connect screen and asks for a token. A same-origin viewer that needs the
hand-over (a token held in memory only) is not isolated from the dashboard at all. Where the
viewer reads the stored connection itself, the tab is opened with `noopener`.

Connect the dashboard only to a server you trust to serve the topology view.

---

## Capability matrix: dashboard vs CLI

The dashboard exposes the **majority** of the read-side and many of the write-side capabilities of the CLI, but a number of operations are intentionally CLI-only. Every dashboard action surfaces its equivalent `nova` command in the confirm dialog.

> **Reading the "Runs tab → row *X* button" entries below.** Since **v0.98.2** the
> per-row action buttons are **revealed, not always visible**: they render for the
> **selected** row and on **hover or keyboard focus** of any row. (Ten always-visible
> buttons per row wrapped onto four lines and left only three runs on screen.) The
> actions are unchanged and never more than one interaction away — click or tab to the
> row, then click the action.

### Read operations (Layer A — fully covered)

| Capability | CLI | Dashboard | Notes |
|---|---|---|---|
| List capsules under `.novafabric/runs/` | `nova` *(no direct command — discovers them)* | ✅ Runs tab | Search by run_id or command, filter by status, sort by time/duration, opt-in 5s auto-refresh. **v0.12.9 (DU-1):** status filter pill-bar (All / running / success / failure / partial / error / aborted) above the table. **v0.12.9 (DU-2):** hover-reveal copy icon on each run ID cell. |
| Inspect a single capsule | *(no direct CLI equivalent; `nova validate <capsule-dir>` checks it)* | ✅ Runs tab → click row | File-tree + YAML pane + expandable JSONL rows + in-browser Ajv validate. |
| Validate a capsule against its schema | `nova validate <capsule>` | ✅ Capsule view → "Validate" button | Same `run-capsule.schema.json` compiled in-browser via Ajv. |
| List registered assets | `nova list [--type] [--status]` | ✅ Registry tab | A status filter and a name/type/version search narrow the loaded rows in the browser; they do not pass `type`/`status` to `/api/assets`. |
| Get a single asset | `nova inspect <name@version>` | ✅ Registry tab → click row | Eval results for the selected asset are lazy-fetched. `GET /api/assets/{name}/{version}` resolves a reference as the command does and refuses an unknown version with the same message. |
| Lineage queries | `nova lineage provenance / blast-radius / replay-chain` | ✅ Lineage tab | DAG render via React Flow + dagre, bounded per zoom level with a scoped-neighbourhood view and a table alternative (see [Lineage explorer](#lineage-explorer-zoom-levels-scoped-neighbourhoods-and-a-table-view-experimental), experimental). Click (or double-click) a node to see incoming/outgoing edges. **v0.12.6:** interactive QueryPanel — type a ref, pick mode (provenance / blast-radius / replay-chain), hit Run; results appear as a sortable table; CLI equivalent preview updates live. **v0.12.7:** ref input autocompletes `name@version` (provenance/blast-radius) or `run_id` (replay-chain) from loaded data. **v0.12.9 (DU-3):** when a node is selected, a breadcrumb row above the graph shows the full ancestry chain (root → … → parent → **selected**); each ancestor is clickable. **v0.13.4:** `zoomOnDoubleClick` disabled; double-clicking a node selects it (identical to single-click) instead of triggering zoom-to-fit. When a reload fails (a new **Show** limit, **refresh**, or the global refresh), the last edges stay on screen under a "Reload failed … may not match the current settings" warning. |
| Cluster-scale infrastructure status | *(no single command — consult each Phase 0–6 component separately)* | ✅ Infra tab (v0.12.6) | 10 component cards: NovaSeal, Collector, Object Store, Metadata DB, Lineage at Scale, Parent/Child Capsule, Server Mode, Eval Suites, Policy Gates, Run Capsule — each with a dashboard-coverage badge (`dashboard UI` / `partial UI` / `CLI only`) and the relevant CLI commands. The static cards do not report whether a component is running. |
| CLI command reference with live preview | *(all `nova` sub-commands)* | ✅ Commands tab | **v0.8:** 13 command builders for core capture, registry, and replay. **v0.12.6:** expanded to 35 hand-curated builders across 4 journey tracks. **v0.60.0:** now mirrors the **complete** CLI — every `nova` command (398 today) has a fillable form. Hand-curated builders still provide richer copy for the most-used commands; the rest are auto-generated from the live Typer app (`ui/dashboard/scripts/gen-command-registry.py` → `generatedCommands.ts`), so the tab stays in sync as commands are added/removed (guarded by `tests/serve/test_command_registry_coverage.py`). Fields, choices, defaults and flags come from the CLI's own parameter metadata. Each builder renders a live command preview with a copy button; a filter box and per-group counts navigate the full surface. Copy-only (Layer C, ADR-0027) — the dashboard never executes commands. |
| Structural diff | `nova diff <run-a> <run-b>` | ✅ Diff tab | **Experimental:** aligned A/B comparison with the first divergent step and a copy-the-CLI button ([details](#aligned-comparison-and-first-divergence-experimental)). Aligned with `diff-report.schema.json`; renders environment / model_calls / tool_calls / outputs sections. **v0.9 additions:** 'Compare against…' in CapsuleInspector, word-level diff for model responses, mutation badge on tool call pairs. **v0.12 addition (C-4):** Multi-select checkboxes in RunsTab — check any 2 rows, click "Compare selected ⊕", jumps directly to Diff tab with both IDs pre-filled and diff auto-triggered; no copy-paste. See [ADR-0036](./decisions.md). **v0.12.7:** both run A and run B inputs autocomplete from the loaded runs list. **v0.12.9 (DU-4):** navigating away and back restores the previous two-run comparison. **Changed in v0.114.0:** only the two run ids are kept in `sessionStorage`, and the comparison is asked from the server again ([details](#aligned-comparison-and-first-divergence-experimental)). **v0.13.3 (C-5):** Checkbox cap lifted 2→5; selecting 3–5 runs triggers N-run mode — first run is the baseline, N-1 parallel diffs fire via `runMultiDiff`, results shown as stacked collapsible `MultiDiffCard` panels with change-count badges. URL format migrated from `?run_a=&run_b=` to `?run_ids=a,b,c` (old params still parsed for backward compat). |
| Read evidence bundle | *(no read-only command — open the ZIP)* | ✅ Evidence tab (v0.9) | Lists all bundles from the evidence directory (`$NOVAFABRIC_EVIDENCE_DIR`, else `$NOVAFABRIC_HOME/evidence/`), shows DSSE statement, ZIP download; the Verify button shows the server verifier's verdict (below). See [ADR-0037](./decisions.md). |
| Verify evidence bundle cryptographic integrity | `nova verify <bundle>.zip` (`--public-key` to pin the signer) | ✅ Evidence tab → Verify button (v0.11) | `POST /api/evidence/{id}/verify` — the same verifier as `nova verify <bundle>.zip` (digests, `manifest_hash`, every DSSE signature, signed subjects) + RFC 3161 TSR + NovaSeal Merkle log inclusion. Inline `valid`/`invalid`, `content`, `signer`, `sig`, `tsr`, `log` badges. `signer unanchored` (neutral) when the server has no evidence trust list; `log –` when NovaSeal is not configured locally. The local log check opens configured logs read-only and never creates a Merkle log. |
| Validate a capsule's schema and file structure | `nova validate <capsule>` | ✅ Runs tab → Validate button (v0.11) | `POST /api/runs/{id}/validate` — checks required files, YAML parse, JSONL presence. Green `✓ valid` or red expandable error list. |
| View secret scan results | `nova scan-secrets <capsule>` | ✅ Runs tab → **Secrets** button on card (quick-access, v0.11) or → Secrets tab in detail panel | `GET /api/runs/{id}/redaction-proof` — shows scanner+packs, targets (hash before/after), per-finding severity badges. Includes re-scan trigger. |
| Report generation | `nova report [--format markdown\|json\|html\|pdf]` | ◐ Reports tab | The Reports tab has its own registry-driven builders with CSV/JSON download plus **self-contained HTML and PDF artifacts with embedded charts** (`GET /api/reports/{id}/export`, ADR-0201; PDF needs the optional WeasyPrint extra — the UI surfaces the 501 install hint). The CLI's *asset-inventory* report (`nova report`) additionally supports `--format html|pdf` with the same chart engine. |
| Forensics timeline | `nova forensics timeline <capsule>` | ✅ Runs tab → **Forensics** view (v0.64.0, P5) | `GET /api/runs/{id}/forensics-timeline` reconstructs a deterministic timeline from the run's own sealed capsule via the same `merge_timeline` core. Honest scope: run-lifecycle + model/tool-call events only; missing timestamps and the absent lineage collector are shown as *gaps*, never fabricated. |
| Cost attribution / fairness / usage-breakdown | `nova cost attribute` / `fairness` / `usage-breakdown` | ✅ Cost tab → tools panel (v0.64.0, P6) | Three pure POST endpoints (`/api/cost/{attribute,fairness,usage-breakdown}`) wrapping the same cores the CLI calls, given a document instead of a file path. Descriptive only — no cost verdict. |
| Backup-set status | `nova backup verify` *(listing has no direct command)* | ✅ Infra tab → **Backups** card (v0.64.0, P7) | `GET /api/infra/backups` lists `NOVA_BACKUP_DIR` archives from their `manifest.json` (manifest-claimed, **not** hash-verified — that stays `nova backup verify`). Degrades to `{detected:false}` when unconfigured. |
| Lineage time-travel queries | `nova lineage time-travel <ref> --asof <ts>` | ✅ Lineage tab → query panel, **Time-Travel** mode | `GET /api/lineage/time-travel/{ref}?at=`; the panel reports when the backend does not support it. |
| Lineage OpenLineage emission | `nova lineage emit-openlineage` | ✅ Lineage tab → **Export OpenLineage Events** | `GET /api/lineage/{run_id}/emit-openlineage` builds the events and returns them as JSON; the panel says how many lineage lines could not be read. Sending to an HTTP endpoint stays CLI-only. |

### Write operations (Layer B — confirm-gated, audit-logged)

| Capability | CLI | Dashboard | Notes |
|---|---|---|---|
| Register an asset | `nova register <spec.yaml>` | ✅ Registry tab → "+ Register asset" | Paste YAML into the dialog; spec validated by the same `validate_spec` the CLI uses. |
| Run eval suites | `nova eval agent <name@version>` | ✅ Registry tab → row "EVAL" button | Runs the same `run_evals` entry point as the CLI. **v0.9 addition:** Eval history sparkline per asset (last 10 results, green/red bars) and full eval history panel in the eval dialog. See [ADR-0038](./decisions.md). |
| Promote an asset | `nova promote direct <name@version> --to <status> [--force]` | ✅ Registry tab → row "PROMOTE →" button | Eval gate enforced for agents (use `--force` only with intent). Force is visually marked as destructive. **v0.12.9:** invalid target buttons disabled client-side, and the row button itself for an archived asset, which nothing follows; inline error banner shown on server rejection; eval-gate copy conditional on `asset_type === 'agent'`. **v0.13.0 (D-5):** `nova promote` is now a sub-group (`direct` / `propose` / `approve`). The dashboard Promote button maps to `direct`. For maker-checker SoD flow, use `nova promote propose` + `nova promote approve` from the CLI. **ADR-0312:** `nova promote direct --to production` is refused without an explicit `promote_direct` policy allow, and so is the dashboard Promote button: both HTTP promote endpoints call the same gate and answer 403; `force` does not bypass it. |
| Bulk-promote multiple assets | *(run `nova promote` for each)* | ✅ Registry tab → checkbox column + floating action bar (v0.12.9) | Select one or more assets, click "Promote N" in the floating bar; each is promoted to its next valid status in sequence. A production or archived asset in the selection is left as it was and counted in the message: archiving is final, and is done one asset at a time. Select-all master checkbox in header. Floating bar appears only when ≥ 1 asset is checked. |
| Forensic replay | `nova replay <capsule> --mode forensic` | ✅ Runs tab → row "REPLAY" button | Read-only inspection, no subprocess, safe. |
| Semantic replay analysis | `nova replay <capsule> --mode semantic` | ✅ Runs tab → row "SEMANTIC" button (v0.11) | Compute pairwise text similarity across model call responses. Returns `similarity_score` (0–100%) and a gauge. Read-only, no subprocess. |
| Exact replay eligibility | `nova replay <capsule> --mode exact` | ✅ Runs tab → row "EXACT" button (v0.11) | Check the preconditions for a byte-exact re-run: a command to re-run, `env.lock` mode `deterministic`, a `seed` on every model call, no tool-schema drift, every line of the two call streams readable, and no sign that calls are missing (a capture gap in `capsule.yaml`, or a lost call or unreadable `capture-health.json`). Nothing is re-run, and passing does not promise the same output: a model provider may answer differently even with a seed. Returns `exact_eligible` (bool) + blocker list. |
| Re-scan & redact | `nova redact <capsule>` | ✅ Runs tab → row "REDACT" button | Re-runs `SecretScannerV0` and overwrites `redaction-proof.json`. Disabled for a sealed run; a run whose seal was removed on purpose carries an `unsealed` badge. **Limitation:** strategy overrides and unsafe-skip marking (`--strategy-override`, `--mark-unsafe-skip`, `--rationale`) are CLI-only. |
| Maintenance recompute (safe) | *(runs index: `nova ingest-capsule --all`; knowledge graph: `nova kg ingest --all`; no command re-seeds a running console's topology)* | ✅ Infra tab → **Maintenance** card (v0.64.0, P8-P10) | Three idempotent, lossless, confirm-gated actions: reindex runs cache (`POST /api/admin/reindex-runs` — full INSERT-OR-REPLACE rebuild, an APIRouter module per the ADR-0183 route freeze), re-seed topology (`/api/topology/seed`), rebuild KG (`/api/kg/ingest-all`). None deletes user data. **v0.98.0:** reindex accepts optional `"prune": true` (default false) to drop index rows whose capsule directory no longer exists — dangling entries the additive rebuild cannot clear, which otherwise list in the Runs tab and 404 on every drill-in. Capsules are never touched; only the derived index row is removed. |
| Compare two asset spec versions | `nova diff <name@v1> <name@v2>` | ✅ Registry tab → "Compare…" (v0.11) | `GET /api/assets/{name}/diff?from_version=&to_version=` — flattened field diff; green `+`, red `−`, yellow `~` table rows. Available on assets with ≥ 2 registered versions. |
| Export signed evidence | `nova export-evidence <capsule> --output <zip> --key <pem>` | ✅ Runs tab → row "EXPORT ↗" button | Signs with the default evidence key, `$NOVAFABRIC_HOME/keys/signing_key.pem` — the key `nova init` writes (a pre-existing `keys/local-key.pem` from an earlier version is used when `signing_key.pem` is absent); auto-generated there if missing (audit-logged). The confirmation states this before anything is signed, and that a bundle of the same name is replaced. Output defaults to `~/.novafabric/evidence/<run_id>.zip`. **Limitation:** custom output paths and `--allow-unsafe-skips` are wired in the API but not surfaced as form controls in the UI yet. |
| Place / release a legal hold | `nova hold create <registry> --reason … [--duration-days N]` / `nova hold release <hold-id>` | ✅ Holds tab (v0.11) | `POST /api/holds` + `POST /api/holds/{id}/release`. Active holds grouped by registry; inline release button; place-hold form with optional duration. **v0.12.7:** registry name input autocompletes from the list of registries shown on-screen. |
| List active legal holds | `nova hold list <registry>` | ✅ Holds tab (v0.11) | `GET /api/holds` — lists every registry in the hold store shared with `nova hold` (`$NOVAFABRIC_HOME/registries/`, plus holds still at the pre-unification `<capsule-dir>/../registries/` and `./.novafabric/registries/`); A location that cannot be read or has gone away is listed as an active `__corrupt__:<registry>` hold; sidebar badge shows the number of active registry holds. A hold placed here blocks `nova retention` and `nova capsule delete` too. A [retention binding with `legal_hold: true`](cli-reference.md#binding-legal-hold) also keeps what it matches: the tab lists those bindings apart, with no release control, and says when a retention policy could not be read (experimental). It says "No active holds" only when neither kind exists and every policy was read, and the sidebar shows no zero otherwise. When a reload fails, the last list stays on screen under a "Stale: could not refresh legal holds" warning that says it may not be current. |
| Interactive policy check | *(no direct CLI equivalent — there is no `nova policy check`; the CLI surface is `nova policy test` for the Rego suite and `nova policy explain <decision-id>` for a past decision. Corrected 2026-08-01.)* | ✅ Policy tab (v0.11) | `POST /api/policy/check` — evaluates a `PolicyInput` (action, subject, resource) via the OPA engine and returns a `PolicyDecision`; large ALLOW/DENY badge + reason + metadata; yellow warning when OPA is not installed. **v0.12.7:** resource ref autocompletes `name@version` when kind = asset, or `run_id` when kind = capsule/replay; loads at mount from `GET /api/assets` and `GET /api/runs`. **v0.12.9 (DU-9):** Rego source textarea with 300 ms debounced client-side syntax check (missing `package`, unbalanced braces); advisory warning banner, does not block submission. **v0.13.2 (DC-5 Explain):** "explain" checkbox triggers `POST /api/policy/check` with `explain: true`; backend runs a second OPA subprocess with `--explain full --format pretty`; `trace_text` returned in `PolicyDecision`; decision result shows "show trace ↓" toggle that reveals a `max-h-64` scrollable monospace trace panel. **Scope:** checking the packaged policies needs `read`; submitting your own Rego source needs `admin` (403 otherwise), and every evaluation runs in a sandboxed `opa` (no server environment, no `opa.runtime`/`http.send`/`net.lookup_ip_addr`). |
| Export GDPR Art.30 RoPA entry | `nova export-ropa <capsule> --output ropa.json` | ✅ Compliance tab → **GDPR Art.30 RoPA Export** (v0.37.0) | `POST /api/compliance/export/ropa` — optional `controller_name` / `controller_contact`; completeness badge + missing-fields list + JSON document display. |
| Export AI-SBOM (CycloneDX 1.7) | `nova export-aibom <capsule> [--output aibom.json]` | ✅ Compliance tab → **AI-SBOM Export** (v0.37.0) | `POST /api/compliance/export/aibom` — component list (type/name/version/description), `serial_number`, `bom_format`. CycloneDX ML-BOM 1.7 (ECMA-424 2nd Edition) since v0.39.0. The result (or error) names its run and shows only while the Run ID field names that run; the HIPAA proof and RO-Crate panels behave the same way. |
| Export NIST AI RMF report | `nova export-nist-rmf <capsule> --output report.json` | ✅ Compliance tab → **NIST AI RMF Report** (v0.37.0) | `POST /api/compliance/export/nist-rmf` — GOVERN/MAP/MEASURE/MANAGE score bars (`not scored` when a function has no score; MANAGE has one only when the run recorded `production`, `staging` or `development` as its deployment environment), the MG-2.2 redaction record count (in no score), risk-level badge, missing-evidence list. The report names its run and shows only while the Run ID field names that run. |
| Check AIBOM coverage (CRA) | `nova aibom status [--capsules-dir <dir>]` | ✅ Compliance tab → **AI-SBOM Coverage Status** (v0.37.0) | `GET /api/aibom/status` — auto-loads on mount; total, covered, missing, sealed and invalid capsule counts (a sealed capsule without an AIBOM is not "missing"), coverage progress bar, the date CRA SBOM duties apply (2027-12-11). An `aibom.json` that is empty, corrupt or fails `nova aibom validate` does not count as covered. One check runs at a time and has 10 seconds; over that the panel shows the error and `nova aibom status` prints the counts. |
| Execute GDPR Art.17 erasure | `nova pii erase <subject_id>` | ✅ Compliance tab → **GDPR Erasure Request** (**experimental**, ADR-0210) | `POST /api/compliance/erasure/request` — **real DEK destruction** (experimental — makes PII unreadable only in capsules captured with `--pii-subject`, ADR-0314; replaced the v0.18.0 no-op stub): persists the request in `$NOVAFABRIC_HOME/erasure.db`, then destroys the subject's AES-256-GCM DEK through the same `DEKStore.erase_subject` code path as the CLI. Safe-mutations gated — body must carry `confirmed: true` (400 otherwise, nothing mutated). Terminal states `COMPLETED` (receipt + `receipt_sha256`), `DEFERRED` (Art.17(3)(b) retention window, [counted from the newest capsule of the key](cli-reference.md#pii-erase-window), or an age that cannot be established; `earliest_erasure_at`), `HELD` (an active legal hold kept the DEK, GDPR Art.17(3)(e) → 409 `legal_hold_active`), `FAILED` (error receipt; unknown subject → `subject_not_found`). Duplicate request while one is PENDING re-attaches to it (idempotency + crash recovery). Both audit surfaces record the action hash-only (`subject_sha256`, never the raw subject). Gated only on crypto-shredding's own prerequisite (the DEK store loads; 409 `crypto_shred_unavailable` otherwise) — `NOVA_CAP003_ENABLED`, which governs the separate dual-object split, does not gate it. `GET /api/compliance/erasure/status` lists the persisted queue. The `/v0` server-mode mirror is **planned** (ADR-0210 D7), not implemented. |
| Mocked replay (re-execute agent code, cache hits) | `nova replay <capsule> --mode mocked` | ❌ — | Mocked replay spawns the agent subprocess. That straddles Layer B/C; in v0.7 it is **CLI-only** until the sandbox model lands per ADR-0027. The Runs inspector's **Replay modes** view shows its contract, this capsule's replayability report and the exact command to copy — it does not start it (experimental). |
| Scan secrets | `nova scan-secrets <capsule>` | ✅ Risk tab → **Scan secrets**; Runs tab → **Secret Scan** panel | `GET /api/runs/{run_id}/scan-secrets` (optional `fail_on`) — the findings in the capsule's `redaction-proof.json`, the same file the CLI reads. |

### Capture and orchestration (Layer C — deferred)

| Capability | CLI | Dashboard | Notes |
|---|---|---|---|
| Capture a command | `nova capture <command>` | ❌ Deferred to v0.9 | Per ADR-0027 §1 Layer C, launching arbitrary subprocesses from a browser endpoint requires a sandboxed exec model, per-action audit log entries with full command text, and a confirmation flow that shows the command verbatim. None of those primitives are committed yet. **Layer C may not ship at all** if the security review concludes the risk outweighs the value. The Capture tab in the dashboard documents this and lists the four CLI alternatives (`nova capture`, `--runner docker`, `nova mcp-proxy`, `nova api-proxy`). |
| MCP proxy | `nova mcp-proxy <upstream>` | ❌ — | Long-running stdio bridge; CLI-only. |
| LLM API proxy | `nova api-proxy --upstream-url <url>` | ❌ — | Long-running HTTP server; CLI-only. |
| Capture with custom runner | `nova capture --runner {docker,kubernetes,slurm} ...` | ❌ — | Same Layer C reasoning. |

### Operational / advanced (CLI-only by design)

These are intentionally not in the dashboard because the CLI is the right surface for them:

| Capability | CLI | Why not in the dashboard |
|---|---|---|
| Schema validation of arbitrary files | `nova validate <spec.yaml>` (asset specs) | Use the dashboard's Register dialog for assets; pipe through `nova validate` for batch jobs. |
| Asset diff between two versions | `nova diff <name@v1> <name@v2>` | ✅ Registry tab → Compare (v0.11) — moved to the [Write operations](#write-operations-layer-b--confirm-gated-audit-logged) table above. |
| Streaming real-time output during a long-running job | (the capture command itself) | Dashboards aren't the right surface for tailing a single subprocess; use `nova capture` directly. |
| CI / non-interactive scripted runs | All commands | Dashboards require a browser; CI uses the CLI. |
| Cluster runners (Docker / K8s / Slurm) | `nova capture --runner ...` | Driven from the orchestration host, not from a browser tab. |

---

## Feature availability: "not available here" states *(experimental)*

Some dashboard features need an optional extra on the machine that runs `nova serve`. When the
server reports that extra missing, the feature shows one consistent state **before** you try it,
instead of an error after the click or an empty panel. The state is written out in words (colour is
never the only signal) and is exposed to screen readers as a note named
"*&lt;feature&gt;*: not available here". It always says:

- **Not available here:** the feature's name;
- **Why:** which extra is missing on this server, and which packages of it are absent;
- **How to enable:** the exact command, for example `pip install 'novafabric[sigstore]'`, then restart `nova serve`;
- **CLI equivalent:** the `nova` command that does the same thing, when one exists. It needs the same extra.

**Where the dashboard learns this.** `GET /api/doctor` (token required) returns an `extras` list — the
same rows `nova doctor --check-extras` prints: `name`, `installed`, `requires`, `missing` and `install`.
The dashboard reads it once and reuses it; when the window regains focus and the copy is older than 30 seconds it reads it again, so a `nova serve` restarted with the extra installed is picked up without reloading the page. Extras that the server does not report — an older
server without the field, a source checkout with no package metadata, or a failed call — count as
**unknown**: the feature behaves exactly as before and the server's own answer stays authoritative.
Unknown is never shown as "missing".

| Where | Needs | Unavailable state | CLI equivalent |
|---|---|---|---|
| Seal tab → Sigstore keyless sign | `sigstore` extra | Banner; **Sign with Sigstore** disabled | `nova seal sign <capsule_dir>/capsule.yaml --backend sigstore --capsule-id <id>` (the file `nova capture` writes; the server route signs the first of `manifest.json`, `capsule.json`, `capsule.yaml` it finds, and `nova verify --backend sigstore` checks that file). Signing from the dashboard also needs an ambient OIDC credential on the server; without one it is refused and this command is the way to sign |
| Seal tab → Sigstore bundle verify | `sigstore` extra | Banner; **Verify Sigstore Bundle** disabled | `nova verify --backend sigstore --capsule-id <id> <capsule_dir>` (the dashboard uses the cached Sigstore trust root and fetches one only if there is none; running this as the server's user refreshes it) |
| KG tab: store panels (status, topology, agent query, init, ingest, query, audit) | `kuzu` from the `scale-kg` extra | One banner replaces those panels, which would each fail. A missing `cachetools` alone does not trigger it. **KG Alias Management** and the **entity review queue** are SQLite and stay visible | `nova kg status` |
| Capture tab → Framework Adapters | the framework each adapter wraps | Each row says **framework installed** / **framework not installed** / **install state not reported**, plus the server-supplied install command | — |

Every adapter module ships with NovaFabric; the framework it wraps is yours to install. `GET /api/adapters`
reports `extra` (a real NovaFabric extra, or `null` when there is none), `package`, `framework_installed`
(read from installed package metadata, nothing is imported) and `install`. Four adapters have an extra
(`openai-agents`, `google-adk`, `bedrock-agentcore`, `a2a`); the rest install the framework directly, for
example `pip install langgraph`. Before this, the Capture tab printed `novafabric[<extra>]` around
framework names, which suggested nine extras that do not exist.

Not yet covered by this state (they still report a missing extra after the call): Reports PDF export
(`compliance` extra) and the Policy tab's OPA check, which keeps its own "OPA not installed" warning.

### Views the server does not mount *(experimental — issue #283, second slice)*

The same state also covers a view whose **route** is not on the server, not only a missing extra. The
dashboard decides this from one place: the `capabilities` list in `GET /api/version` (see
[Version diagnostics](#version-diagnostics-and-about-this-console-experimental--issues-263-283-first-slice)),
which the server reads off the routes it actually mounted. The dashboard starts that read as soon as
it is connected, and every gated view shares it (one request, one bounded retry chain). A gated view
whose capability is absent is replaced by the "not available here" state before it calls anything, so
it never meets a 404 it cannot explain. If a gated view opens before the first answer arrives (a
restored tab or a deep link), it shows "Checking what this server serves…" and makes no call until
the answer arrives, for at most 3 seconds; after that it renders as before.

- **A flag-dependent capability left off** (`topology` without `--topology`) is configuration: the
  state says the server was started without the flag and gives the full command, for example
  `nova serve --experimental --topology`.
- **Any other absent capability** means this server release does not mount the route: the state names
  the server's release, the missing capability, and the release this dashboard comes from (which
  serves it), and gives the upgrade command for the server host
  (`pip install --upgrade 'novafabric>=<this dashboard's release>'`), then restart `nova serve`.
- **A name the server could not know yet** is not treated as missing: each gated capability records the
  API contract (`MAJOR.MINOR`) in which its name appeared, and a server speaking an older contract
  gets **unknown** for it.
- **No answer to rely on** — the server predates `/api/version` (404), the call failed, or the body
  could not be read — is **unknown**: every view behaves exactly as before and calls its own route, so
  an older server loses nothing it could serve. Optional extras keep their own source,
  `GET /api/doctor` (above).

| View | Capability | When absent | CLI equivalent |
|---|---|---|---|
| Header **Topology** button and the palette's **Open Live Topology** | `topology` | Opens a small non-modal dialog under the button with the state, and opens nothing (the page would load and then fail on every call). The button's accessible name says it is not available; focus moves to the dialog, which is named and described by the explanation; **Dismiss** or Escape returns focus to the button | — |
| Infra tab → Maintenance → **Re-seed topology** | `topology` | Button disabled, state shown under it (also disabled while the first read is outstanding) | — |
| KG tab: store panels | `knowledge_graph` | One state replaces the store panels; alias management and the review queue stay | `nova kg status` |
| Registry tab | `registry` | The tab shows the state | `nova list` |
| Lineage tab | `lineage` | The tab shows the state | `nova lineage export-graph` |
| Holds tab | `holds` | The tab shows the state | `nova hold list REGISTRY` (REGISTRY is the registry name) |
| Incidents tab | `incidents` | The tab shows the state | `nova incident list` |
| Dashboards tab | `dashboards` | The tab shows the state | `nova dashboard list` |
| Analytics, Evidence, Reports and Alerts tabs | `analytics`, `evidence`, `reports`, `alerts` | The tab shows the state | — (no single command does the same job) |
| Runs aggregate strip | `analytics` | The state replaces the strip; the run list is unaffected | — |
| Home tab evidence counts | `evidence` | The counts show "—" and the state under the cards says why | — |

A CLI equivalent is listed only where one really does the same job, and each is checked against the
CLI's own command tree (a unit test resolves every command and flag against the generated command
registry, which a server-side test keeps in sync with `nova --help`).

**Actions, not only views** *(experimental — issue #283, third slice)*: **Export evidence** (Runs row and
run summary, capability `evidence`), **Export cart** (`evidence_cart`) and saving or deleting a server
saved view (`saved_views`) are disabled when the capability is absent, with the reason and the CLI
equivalent (`nova export-evidence CAPSULE_DIR --output BUNDLE_ZIP --key KEY_PEM`, one bundle per capsule;
`nova view save NAME`; `KEY_PEM` is your signing key, which `nova init` writes to
`~/.novafabric/keys/signing_key.pem`) — saved views fall back to browser-local views. A 401/403 from an export reads
"refused by the server", never "not found", and leaves the button enabled: the server decides each
request.

**Run actions and in-run panels** *(experimental — issue #283, fourth slice)*:

| Control | Capability | When absent | CLI equivalent |
|---|---|---|---|
| **replay**, **dry-run**, **semantic**, **exact** (Runs row; the run summary's **Forensic replay** and **Replay dry-run**) | `runs` | Disabled, with the reason and the CLI equivalent in the title (and under the run summary's buttons) | `nova replay CAPSULE_DIR --mode forensic` (`--dry-run`, `--mode semantic`, `--mode exact`) |
| **redact** (Runs row; the secret scan's **Run redact now** and **Re-scan & rewrite proof**) | `runs` | Disabled, with the reason and the CLI equivalent | `nova redact CAPSULE_DIR` |
| **delete** (Runs row) | `runs` | Disabled, with the reason and the CLI equivalent | `nova capsule delete CAPSULE_ID --registry REGISTRY` |
| Run **Forensics** view | `forensics_timeline` | The view shows the state and makes no call | — |
| Run **Replay** workspace | `replay_workspace` | The view shows the state and makes no call | — |
| Seal tab: **Trust Radar**, **Redaction X-Ray** | `trust_surfaces` | The panel shows the state | `nova trust-radar --capsule CAPSULE_DIR`, `nova redaction-xray --capsule CAPSULE_DIR` |
| Infra tab: **Backup** card | `backup_status` | The card shows the state and is not polled | — |
| Analytics tab: **Query** panel | `query` | The panel shows the state | `nova query --query-file QUERY_FILE` |

`/api/version` has no capability name of its own for the replay, redact and delete routes. `nova serve`
registers them unconditionally, next to `GET /api/runs`, so the dashboard gates them on `runs`: a
server that lists `runs` serves them. If one of these actions still fails, the message says which
kind of failure it is. A 401/403 reads "refused by the server" and a 404/501 reads "not available on
this server". Each message includes the CLI equivalent to run on the server host. Any other error is
reported as a failure in the server's own words. The forensics timeline, replay workspace, query panel
and secret scan report a refusal the same way.

**Other actions that change something** *(experimental)*. From API contract `1.9` the server names
these too. A server that leaves a name out gets the control disabled, with the reason. A server on an
older contract is not judged: the control stays enabled and the server answers.

| Control | Capability | CLI equivalent |
|---|---|---|
| Admin tab: **issue token** | `admin_tokens` | — |
| Seal tab: **Create SoD bypass** | `seal_bypass` | `nova seal bypass CAPSULE_ID --reason REASON --key KEY_PEM --cert CERT_PEM` |
| Compliance tab: GDPR **Erase now**, **Erase DEK** | `erasure` | **Erase DEK**: `nova pii erase SUBJECT_ID`; **Erase now**: — |
| Registry tab: **Register**, **promote** | `registry_write` | `nova register SPEC_FILE`, `nova promote direct ASSET_REF --to STATUS` |
| Policy tab: capture level **Set**, **run policy check**, **Run tests**, **Sign & Store** | `policy_actions` | `nova policy capture-level set --level LEVEL`, `nova policy test`, `nova policy sign --key KEY_PEM --cert CERT_PEM`; the check has none |
| Cost analysis **Compute** | `cost_analysis` | `nova cost attribute DOCUMENT` (or `fairness`, `usage-breakdown`) |

The capability gates above are about what the server mounts, not what the connected token may do.

**Controls that follow the credential's scope** *(experimental — issue #276)*. `GET /api/version`
also lists the writes the connected credential does not hold the scope for
([`access`](api-reference.md#the-access-block-of-get-apiversion)). A control whose request is on that
list is disabled, and a note says which scope it needs and which one the credential holds. This is a
convenience: the server authorizes each request whatever the dashboard shows. When the server does
not send the list (an older server) or the last answer is **stale**, the control stays enabled and
the server answers. Disconnecting forgets the list, so the next credential is asked about afresh.

| Tab | Controls | Scope |
|---|---|---|
| Incidents | **Open incident**, **→ reported**, **→ closed** | `operate` |
| Holds | Place a hold; release a hold | `operate`; `admin` |
| Infra → Maintenance | **Re-seed topology**, **Rebuild knowledge graph**; **Reindex runs cache** | `operate`; `admin` |
| Seal | SoD bypass, Sigstore sign, key ratchet init and rotate | `admin` |
| Evidence | Bind evidence | `operate` |
| Evidence cart | **Export cart** (and its preview) | `admin` |
| Dashboards | The editor's **Save**; **Validate** needs only `read` | `operate` |
| Storage | Metadata database rebuild, system-card signing | `admin` |
| Eval | Run a suite, submit a score | `operate` |
| Governance, Compliance | Manual classification, AIBOM generation; GDPR erasure (both buttons) | `operate`; `admin` |
| KG | Ingest, ingest all, alias, entity review; schema init | `operate`; `admin` |
| Lineage | Import | `operate` |
| Registry | Register, eval, promote, approve, rollback; delete | `operate`; `admin` |
| Policy | **Sign & Store** | `admin` |
| Runs | Export evidence, replay dry-run; forensic, semantic and exact replay, redact, delete | `operate`; `admin` |

Not covered: saved views. They send the request and show the server's refusal. The Admin tab cannot be read without `admin`, so its controls have no separate note.
`tests/serve/test_dashboard_write_gates.py` fails when a control sends a write that is neither gated
nor listed there with a reason.

**Stale** *(experimental)*. After a readable answer, the dashboard reads `/api/version` again when
the page is shown again or the browser comes back online, at most once every 30 seconds and never on
a timer. A readable re-read replaces the answer. A failed one keeps it and marks it **stale**: the
server may have stopped, restarted or changed. While stale, every gated control is enabled and every
gated view mounts. A control in that state says it could not re-check the server. The server decides
each request. A refusal still reads as a refusal.

**Reads you did not ask for** *(experimental)*. The sidebar's Holds and Incidents counts, the asset
suggestions in Policy and Holds, the asset names in Lineage and the command palette's asset and
incident results check the capability list first. A server that leaves the capability out is not
called: the count or the suggestions are absent, and the palette does not say the search failed.

**A request the server has no route for** *(experimental)*. When the server answers a bare *Not Found*
or *Method Not Allowed*, the dashboard says that the server has no route for the request and that the
two releases may differ. An answer that names what is missing (a run, an asset) is shown as it is.

The command palette (**Ctrl/Cmd+K**) shows a view's CLI equivalent beside it when the table above
lists one, and typing that command (for example `nova list`) finds the view, below the command itself.
The sidebar does not mark unavailable tabs yet.

## Version diagnostics and "About this console" *(experimental — issues #263, #283, first slice)*

The dashboard and the `nova serve` it talks to normally come from the same `novafabric` release: the
wheel ships the dashboard it serves. They can still differ — a dashboard tab left open across a server
upgrade, a cached copy of the page, or a development dashboard (`npm run dev`) pointed at an installed
server (one started with [development CORS](api-reference.md#cross-origin-dashboards-development-cors) on). When they differ, the dashboard now says so instead of failing view by view.

**Where the dashboard learns this.** `GET /api/version` (token required, `read` scope) returns the
server's `novafabric` `version`, its `build_sha` and `build_sha_source` (`stamp` for the commit a release wheel or image was stamped with, `git` for a source checkout's commit, which is not a release build, `unknown` for an installed wheel without a stamp), the
dashboard API contract it speaks (`api_contract`, `MAJOR.MINOR`), and the `capabilities` it serves.
The capability list is read off the routes the running server has mounted, so a capability that needs a
`nova serve` flag (`topology` needs `--topology`; `topology_live` needs `--tv5` or `--topology`;
the `console_read_*` names need `--console-read`) is
listed only when the server was started with it. `flag_dependent` names those capabilities. An
optional `identity` block names the Run Capsule schema version and the topology wire protocols
([API reference](api-reference.md#the-identity-block-of-get-apiversion)); the dashboard does not read
it yet (the topology viewer reads its `topology_protocols`). The
dashboard compares the response with the contract and capabilities it was built for (the contract is
also recorded as `info.x-nova-api-contract` in `api/openapi-dashboard.yaml`).

**The notice** *(works today)*. When the two differ, a notice appears above the current view. It is a
labelled complementary region, not a live region: a screen reader hears one summary sentence once,
through a separate polite announcement, and the notice's details and **Dismiss** button are never
re-announced. It never disables anything; the server still answers every action. When the server
cannot be read, the dashboard tries again after 5 s, 30 s and 2 min, then stops until the page is
reloaded. After a readable answer it reads again when the page is shown again (see **Stale** above).
It says, in words:

- **What differs:** for example "the server (novafabric 0.108.0, API contract 1.0) does not serve: Replay workspace";
- **What still works:** for example "Everything else works. That view will say it is not available here, or show an error from the server.";
- **What to do:** for example "Upgrade novafabric on the server host to 0.109.0 or later, then restart nova serve."

| Situation | Shown as |
|---|---|
| Same contract, every capability this dashboard uses is served | nothing (compatible) |
| A capability this dashboard uses is not served, or the server's contract MINOR is lower | server is older: names the missing views; upgrade the server. A feature whose name is newer than the server's contract is not called missing: the notice says that the server is too old to report it, the control stays, and the server answers it *(experimental, v0.124.0)* |
| The server serves capabilities this dashboard does not know, or its MINOR is higher | server is newer: this dashboard is older, so some views may fail and newer features are not shown; use the dashboard that ships with the server |
| Different contract MAJOR | different major API contract: views may fail; use the dashboard `nova serve` serves, or the same release on both sides |
| `GET /api/version` returns 404 | the server predates version reporting: upgrade it; `nova --version` on that host prints the installed release |
| The call fails for any other reason, or the body cannot be read | nothing: no guess is shown |

A capability that is off because of a `nova serve` flag is configuration, not a version difference: it
does not raise the notice. **Dismiss** hides the notice for this browser session (until the server's
version or contract changes).

**A page left open while the server is upgraded** *(experimental, v0.124.0)*. A view's code is loaded
when the view is first opened, and the new release no longer holds the files of the old page. Such a
view says "A file of this dashboard could not be loaded" and offers **Reload page**, which loads the
dashboard the server has now. The address keeps the view.

**Two releases together** *(experimental)*. A repeatable check, not part of CI, runs this dashboard on a
0.122.0 server, and the 0.122.0 dashboard on this server
([developer guide](developer-guide.md#two-releases-together)). The topology viewer with a server of
another release is **NOT_RUN**.

**About this console** *(works today)*. Press **?** (or the sidebar's **Keyboard shortcuts** button):
the overlay ends with an "About this console" section listing the dashboard's release (the
`pyproject.toml` version it was built from, not the internal npm package version) and API contract,
the server's release, contract and build SHA, the compatibility verdict, the capabilities served, any
flag-dependent capability that is not enabled with the flag that enables it, and the CLI fallback
(`nova --version` on the server host).

Each value on that panel has one source. The dashboard's values are fixed when the bundle is built; the
server's are read from `GET /api/version` of the server you are connected to.

| About field | Source | CLI or API equivalent |
|---|---|---|
| Dashboard: release | `version` in `pyproject.toml` at build time; "unknown" when the build could not read it | none: it is the release the bundle was built from, not the one installed on the server |
| Dashboard: API contract | `DASHBOARD_API_CONTRACT` compiled into the bundle; a test keeps it equal to the server's in the same source tree | `info.x-nova-api-contract` in `api/openapi-dashboard.yaml` |
| Dashboard: frontend build digest | sha256 over the build inputs, computed at build time (below) | none |
| Server: release | `version`, from the installed package's metadata | `nova --version` on the server host |
| Server: API contract | `api_contract` | `GET /api/version`; no `nova` command prints it |
| Server: build | `build_sha`; left out when the build records none, and for a source checkout's commit (`build_sha_source` is `git`), which is not a release build | `nova --version` on the server host, which says which of the two it is |
| Compatibility | the dashboard's comparison of the contract and capabilities above | none |
| Served here, Not served, Not reported, Not enabled | `capabilities` and `flag_dependent`, read off the server's mounted routes, compared with the names this bundle knows | `GET /api/version` |
| Evidence: Evidence Bundle format version (not shown in the panel) | `schema_version` in the bundle's `manifest.json`, `0.1.0` for the bundles this release writes; the server does not report it | `unzip -p <bundle>.zip manifest.json` |

The panel shows no Run Capsule schema version, Evidence Bundle format version, topology protocol or other
artifact version. Those that the server reports are in the `identity` block of `GET /api/version`
([API reference](api-reference.md#the-identity-block-of-get-apiversion)). The `0.1.0` in
`ui/dashboard/package.json` is the version of a private, unpublished npm package and is shown nowhere.

The evidence layer is versioned apart from all of these: an Evidence Bundle's `manifest.json` also lists
the schemas packed in the bundle with their versions, which the console does not show either.

The dashboard line also shows the **frontend build digest** *(experimental)*. It shows the first 12
hex digits; hovering shows the full value. The digest is a sha256 over the inputs the bundle was built
from: `src/`, `public/`, `astro.config.mjs`, `scripts/ajv-standalone.mjs`, `package.json`,
`package-lock.json` and `tsconfig.json` under `ui/dashboard/`. Each file is hashed in path order, framed by
its path and length, with Windows line endings read as `\n`
(`ui/dashboard/scripts/frontend-digest.mjs`). The digest tells two builds of the same release apart, for
example a locally rebuilt bundle or a cached copy. It is a digest of the inputs, not of the emitted
files, so it cannot prove which bytes the browser loaded. It contains no credential. A build that
could not compute it shows "frontend build digest not recorded".

**The files a wheel ships** *(works today in CI)*. The build writes
`novafabric/serve/static-manifest.json`, the path, size and sha256 of every dashboard and topology
file. CI installs the built wheel and fails when its files are not exactly those. The server does not
read the manifest and does not report it, so this says nothing about the files a browser loaded.
The dashboard is released only inside the `novafabric` wheel; there is no separate frontend release.
Renaming the private npm package `novafabric-showcase` was considered and is not done: it is never
published, so its name reaches no user.

### Compatibility matrix *(experimental)*

What the dashboard does for each pairing, and the test that pins the row. These tests exercise the
comparison logic and the server's answers. One browser check runs real builds of two releases, this
checkout and 0.122.0, in both directions; it is run by hand, not in CI
([Two releases together](developer-guide.md#two-releases-together)). None of these rows is a promise
about a pairing across releases.
The supported deployment is the bundled one: the dashboard and the server come from the same wheel.

| Pairing | What the dashboard does | Pinned by |
|---|---|---|
| Same wheel (contract and capabilities equal) | Compatible, no notice | `diagnoseContract` "a matching server is compatible and gets no notice" |
| This dashboard, older server (fewer capabilities, or a lower contract minor) | Names what differs and what still works; a view whose capability is absent shows "not available here" and makes no call. A server from before contract 1.9 has no console read operation, so none is asked of it | "a missing capability makes the server older and names it", "a lower minor contract is older even with every capability", "a server from before contract 1.9 has no console read, whatever it can name" |
| Older dashboard, newer server (a higher minor, or a capability this build does not know) | Says the server is newer; nothing is blocked | "a higher minor contract or an unknown capability is newer" |
| Different contract major | Says it is incompatible; nothing is blocked | "a different major contract is incompatible" |
| Server without `GET /api/version` (404) | Unreported: an upgrade hint, every view behaves as before and calls its own route | "a server without /api/version is unreported, and noticed" |
| `/api/version` unreadable, denied, failed or malformed | Says nothing, retries a bounded number of times, a 404 is final | "a failed read or a malformed body says nothing", "a failed read is retried with a bounded backoff" |
| A flag-dependent capability left off (`topology` without `--topology`) | Configuration, not a version difference: names the flag | "a flag left off is configuration, not a version difference" |
| Topology viewer | Ships in the same wheel and is served by the same server; since this change *(experimental)* it reads `GET /api/version` once and shows a notice when the contract MAJOR differs, or the server's `identity.topology_protocols` lacks the stream protocol or a data format the viewer decodes. It blocks nothing, and says nothing about an answer it cannot read. A viewer opened on another origin receives a read-only credential from the server (`POST /api/topology/credential`, since v0.121.0); a server without that route gives it nothing and the viewer says its token is missing | `server-compat.test.tsx`, `test_topology_viewer_version_pins.py`, `test_topology_viewer_credential.py`, `topology-launcher-url.test.ts` |
| A browser holding an old page after an upgrade | The server answers every HTML page with `Cache-Control: no-cache` (since v0.121.0), so the browser asks again before using it; the hashed files under `/_astro/` and `/topology/assets/` are left to the browser, and a new build names them differently | `test_static_html_is_revalidated.py` |

**NOT_RUN:** the topology viewer of one release against a running server of another. Its notice is
checked with constructed `/api/version` answers only (`server-compat.test.tsx`), and the two-release
browser check (`mixed-version.spec.ts`) does not open the viewer. A live topology stream from a server
that speaks another protocol version has not been run.

**Not supported and not tested:** the dashboard served from one release against a server of another
(a standalone UI with a remote backend), and any N/N-1 promise between releases. When the contract
version changes is set out in the
[API reference](api-reference.md#dashboard-api-contract-version).

---

## What the dashboard does that the CLI cannot

A short list, for completeness — the dashboard is not strictly a subset:

- **Live filtered runs view.** Search across `run_id` and command, filter by status, sort by time or duration. The CLI prints a single shell-friendly stream; the dashboard makes 200+ capsules navigable.
- **Interactive lineage DAG.** React Flow + dagre layout, three highlight modes (provenance / blast-radius / replay-chain) without re-querying, plus overview → runs & assets → calls zoom levels and a scoped neighbourhood view (experimental). CLI returns lineage as JSON; the dashboard visualises the graph.
- **In-browser schema validation.** The Validate button compiles `run-capsule.schema.json` via Ajv in the browser and reports timing. Useful as a sanity check before sharing a capsule.
- **In-browser ed25519 verification — showcase page only.** The static `/showcase/evidence` demo checks a bundled fixture with `SubtleCrypto.verify('Ed25519', …)` and has a tamper toggle that flips a byte. The live Evidence tab no longer verifies in the browser: a single DSSE signature check there ignored every member digest, so its Verify button shows the server verifier's verdict instead.
- **Server-side bundle verification (v0.11).** `POST /api/evidence/{id}/verify` runs the same verifier as `nova verify <bundle>.zip` (artifact digests, `manifest_hash`, every attestation's DSSE signature, signed subjects recomputed from the bundle's content), plus the RFC 3161 TSR and NovaSeal Merkle log inclusion, and returns structured per-check results with `signer_trust`. To pin the signer offline, run `nova verify <bundle>.zip --public-key <pem>`.
- **Single-pane audit log.** Dashboard actions that change something, and exports, append to `~/.novafabric/dashboard-audit.jsonl` ([what is recorded](#what-is-recorded)); the Audit tab shows recent entries newest-first with the equivalent CLI command. The CLI does not have an equivalent unified audit log for its own invocations (each command logs its own outputs). **v0.12.9 (DU-6):** action-type filter dropdown — derived dynamically from loaded entries — narrows the list to a single action type (promote / eval / rollback / approve / register / …).
- **Context-aware autocomplete on all ref inputs (v0.12.7).** Every text input that accepts a database reference — lineage query ref, diff run A/B, holds registry name, policy resource ref — shows a live-filtered dropdown populated from data already on the page. Focus the field to browse the top eight items; type to filter. ↑/↓ highlight a suggestion, Enter takes it, Escape closes the list, and focus stays in the field. A screen reader hears how many suggestions match. The CLI has shell-level completion (Tab) but no live database-backed suggestions.
- **Staleness indicator on Home tab resume cards (v0.12.9, DU-7).** Resume cards older than 24 hours show an amber border and a "Last updated X — may be stale" tooltip. Useful for detecting runs that started but never completed.
- **Copy a capsule path from the Capture tab.** The "Recent capsules" panel lists the 5 most recent runs; when `capsule_path` is present, **Copy path** puts that directory's path on the clipboard. The path is on the server's machine, and the dashboard does not open it (a page cannot open a `file://` link).

---

## Security model

- **Localhost only** by default. `--host 0.0.0.0` is rejected without `--insecure`. With `--insecure`, serve over TLS: either first-party (`--tls-cert` / `--tls-key`, or `NOVA_TLS_CERT_PATH` / `NOVA_TLS_KEY_PATH`; ADR-0241) or behind a TLS-terminating reverse proxy. If the proxy runs on the same host and does not add a forwarding header, set the [diff caps](api-reference.md#long-runs-paging-and-the-comparison-limits) explicitly (`--max-diff-calls` / `--max-diff-bytes`, or `NOVA_SERVE_MAX_DIFF_CALLS` / `NOVA_SERVE_MAX_DIFF_BYTES`), because the server then treats requests as local.
- **Token authentication.** A cryptographically random URL-safe token (`secrets.token_urlsafe(32)`) is generated at start-up and written to `$NOVAFABRIC_HOME/.serve-token` (mode 0600); the start-up panel prints the resolved path. It is **not** rotated on every restart — an existing token file is reused so a restart does not invalidate a token pasted into the connect form, and the token therefore survives on disk after the server exits until something deletes it. The token must be passed on every protected `/api/*` request. On plain HTTP routes it goes in an `Authorization: Bearer …` header; since v0.111.0, `?token=…` is refused there. Since v0.117.0 the event streams (`/api/runs/stream`, `/metrics/stream`) and the WebSockets (`/topology/stream`, `/api/tv5/ws`) refuse it too: they take the header, or a single-use [stream ticket](api-reference.md#live-streams-tickets-and-token-re-checks). (Bearer support was added in v0.97.0; this paragraph previously stated that Bearer headers were rejected, which has not been accurate since.)
- **Browser security headers** *(works today)*. Every response carries `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer` — the last so that nothing in a page URL (a link ticket, or a `?token=` someone types) leaks to a linked site through the `Referer` header. Every response also carries a `Content-Security-Policy` with `object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'`. Capsule-derived text (run labels, commands) is rendered as text, never as markup. An unhandled server error (500) carries the same headers, and its body is only `Internal Server Error` *(experimental, v0.124.0)*.
- **What a browser keeps** *(experimental, v0.124.0)*. An answer to a request that carries a token or a session, and names no cache policy of its own, is sent with `Cache-Control: private, no-store`. The polled reads that a browser may keep name the credential headers in `Vary`, so an answer cached for one token or session is not reused for another. **Disconnect** also asks the browser to empty its cache for this server (`Clear-Site-Data: "cache"`), so those kept reads go with the session *(experimental)*. Browsers honour that header over HTTPS and on `127.0.0.1` or `localhost`. Firefox honours it from version 138. A browser may hold that one answer back while it empties a large cache; the dashboard does not wait for it to show the connect form. A sign-in in the same page does wait for it, for five seconds at most, because the same answer removes the session cookie. Another tab, or a page loaded after **Disconnect**, does not wait: if the answer arrives after it signed in, it has to sign in once more. The same holds past the five seconds. A session that runs out, `nova serve --end-sessions`, and a connection that holds its token in memory (a server on another origin) send no such answer. A refused sign-out (403) does not carry the header.
- **Script and connection policy** *(works today, issue #278)*. Every response except `/api/docs` also carries `default-src 'self'`, `script-src 'self' 'sha256-…'`, `worker-src 'self'`, `connect-src`, `style-src 'self' 'unsafe-inline'`, `img-src 'self' data: blob:` and `font-src 'self' data:`. The `sha256-…` entries are the hashes of the inline scripts in the dashboard HTML being served (Astro's island loader, the theme bootstrap, the `/` redirect). `nova serve` computes them from those files when it starts, so a rebuilt bundle takes effect on the next restart. There is no `'unsafe-inline'` for scripts: an injected `<script>`, an inline event handler (`onclick=…`), a `javascript:` URL or a script from another origin does not run. There is no `'unsafe-eval'` either: the run inspector still validates a capsule in the browser against the JSON Schema, with validators that Ajv compiles when the dashboard is built. Workers load only from the serving origin: the topology view's layout worker comes from `/topology/assets/`, and its 3D text renderer typesets on the main thread. `connect-src` allows the page's own origin and any port on `127.0.0.1` and `localhost` over `http`, `https`, `ws` and `wss`: the connect screen accepts a server URL other than the page's own, and every `nova serve` answers only a loopback `Host`, so that is the whole set the dashboard can reach; the browser refuses a connection to any other host. Styles may be inline (Astro inlines small stylesheets; styles cannot run script), images may be `data:`/`blob:` (the chart PNG export), and fonts are the bundled ones. `/api/docs` is a page without script that links to the OpenAPI document (it replaces the Swagger UI page, which loaded its script from a CDN); it is served with `default-src 'none'; script-src 'none'` and the base directives.
- **The dashboard link holds no token** *(experimental)*. `nova serve` prints and opens links with a single-use `?ticket=` that expires after 10 minutes. The dashboard removes it from the address bar and exchanges it for an HttpOnly, SameSite=Strict session cookie whose session the server ends after 30 minutes without a request and after 8 hours in any case, and stores no token in the browser, only the page key that the cookie needs beside it. A link that carries the token itself (`?token=`) no longer signs in. Reloads and further tabs use the session; **Disconnect** ends it, with the live streams it has open; revoking an issued token or restarting the server ends it too, and `nova serve --end-sessions` ends every session without a restart. `nova serve --new-link --scope read` (or `operate`) makes a link with less than admin rights. A link works once: `nova serve --new-link` prints another for the running server, or paste the token into the connect form. A token you paste into the connect form is not stored either: the form exchanges it for the same cookie session and keeps only the page key, and a token an earlier version had stored is removed when the dashboard starts. Where there can be no cookie session (the form points at a server on another origin, or that server does not open one) the token is held in the page's memory, so a reload asks for it again. Details: [Browser sessions](api-reference.md#browser-sessions-the-dashboard-link-and-its-cookie).
- **What the browser forgets** *(experimental)*. **Disconnect** removes what you worked on from the browser: the Home tab's resume list, the evidence cart and the last compared pair. Other tabs on the same server go back to the connect form and forget the same. A `nova serve` link that carries another token than the sign-in still live in this browser (for example a link with less than admin rights opened over an admin sign-in) forgets the same three and loads the other tabs again *(experimental)*. A session that merely ran out keeps those three on purpose, so that you can go on after signing in again. They hold names and ids only (the resume list also the program name of a run, never its arguments), but the next person at the same browser can read them: on a shared computer, use **Disconnect**. Every view ends an expired session the same way: when the server no longer accepts the sign-in, the dashboard goes back to the connect form. The values suggested by the compliance forms (data-subject, incident and deployment ids) stay in the page's memory: they are never stored, and are gone on a reload or when the sign-in ends. Values that an earlier version stored are removed when the dashboard starts. Interface settings and saved views are kept, and so is the page address, which can name a run.
- **Share links carry no token** *(in the bundled `nova serve` dashboard since v0.110.0, issue #278)*. The dashboard already removes `?token=` and `?ticket=` from the address bar when it starts. It now does that even if saving the token fails, and also removes `access_token`, these names in capitals, and any of them given as a parameter of the fragment (`#token=`). The run summary's **Copy link** and the evidence cart's `added_from` (which is written into the exported bundle) also remove `token` and `access_token` from the query and the fragment themselves.
- **Token in a header, not in request URLs** *(in the bundled `nova serve` dashboard since v0.110.0, issue #278)*. Every API request the dashboard makes with `fetch()` sends the token as `Authorization: Bearer …`, or relies on the session cookie, so the token is not part of those request URLs. The `/api/runs/stream` event stream (`EventSource`) cannot set a header, so each connection carries a single-use [stream ticket](api-reference.md#live-streams-tickets-and-token-re-checks). The **Topology** button sends none either, on any origin: the viewer reads the dashboard's stored connection, or asks the dashboard tab for the token and keeps it in memory only (since v0.115.0; see the topology viewer's token handling above). The evidence bundle **Download** buttons send neither: each click mints a single-use ticket with the header (`POST /api/evidence/{bundle_id}/download-ticket`) and then navigates to the download with `?ticket=` (see [Evidence bundles](#download-button)). Since v0.111.0 the server refuses `?token=` on plain HTTP routes, and since v0.117.0 on the live streams too ([API reference](api-reference.md#token-is-refused-on-plain-http-routes)). `ui/dashboard/tests/unit/token-never-in-fetch-url.test.ts` fails if dashboard code puts a token into a URL.
- **No token in server logs** *(works today, issue #278)*. `nova serve` runs uvicorn with the access log off and at `warning` level, so no request line is logged. As a second layer, a filter on uvicorn's loggers replaces the value of any `…token=` parameter, and of the evidence-download `ticket=`, with `[REDACTED]`, in case those loggers are ever turned up. Parameters named like a secret, a password, an API key or the session page key are redacted the same way, and so is one whose name is percent-encoded or that is encoded inside another value (experimental, since v0.124.0). The start-up panel prints links with a single-use ticket only when stdout is a terminal; where stdout is collected (a container or a systemd journal) it prints neither a ticket nor the token. Read the token from `$NOVAFABRIC_HOME/.serve-token`.
- **Partial erasure is shown** *(experimental).* When a capsule delete, **GDPR Erasure Request**
  or **DEK Crypto-Shredding** succeeds while a configured store may still hold data, the response
  carries `not_erased` and the dashboard shows "Erasure is incomplete" with the store names until
  you leave the view or dismiss it. A key destruction removes nothing from those stores. The
  erasure status view shows the same notice when the server sends `not_erased`. A capsule delete
  that left bytes on the server's disk (`residue`) is shown the same way. Store names:
  [what is not erased](cli-reference.md#nova-capsule-delete-capsule-id).
- **What could not be read is not shown as erased** *(experimental).* When an erasure leaves keys whose subject
  cannot be read (`unreadable_keys`), both erasure panels say *Erasure may be incomplete*, how many keys stay,
  and that text encrypted with them may still be readable (only runs captured with `--pii-subject` encrypt text
  per subject). They say the same when the text of the destroyed key may still be in the files of the key store
  (`key_text_may_remain`), and what clears it; the list of requests says it beside the request.
  **Check Erasure Status** lists each request in words
  instead of JSON, without the receipt, which names the subject. A request in the state `UNKNOWN` reads *This
  record cannot be read. The request may be in any state*, and a notice gives the number of such requests
  (`unreadable`), also those that are not in the list. What to do:
  [an erasure request that cannot be read](ops/backup-restore.md#an-erasure-request-that-cannot-be-read),
  [a key that cannot be read](ops/backup-restore.md#a-key-that-cannot-be-read). Covered by
  `tests/unit/erasure-unreadable.test.tsx`.
- **Partial totals and comparisons are marked** *(experimental).* A cost total that may leave
  runs out, or that has unpriced calls, is shown with `≥` or a "may be partial" note. An eval
  pair the server cannot compare shows "not judged" instead of a per-metric verdict.
- **Scope-based authorization** *(experimental, v0.102.0, ADR-0228).* Authentication alone used to grant every endpoint: one token, and `DELETE /api/runs/{run_id}`, `POST /api/compliance/pii/erase` and `POST /api/admin/roles` were all reachable with it. Each route now carries one of four scopes and a credential is checked against it:

  | Scope | Covers | ADR-0027 layer |
  |---|---|---|
  | `read` | every read-only endpoint — runs, lineage, evidence, compliance reads, reports, exports, `/metrics`, and the Policy tab's check against the **packaged** policies | Layer A |
  | `operate` | bounded, reversible mutations — register, promote, score, placing a hold, incident, ingest | Layer B |
  | `admin` | irreversible or privilege-affecting — capsule/run deletion, releasing a legal hold, PII erase, seal bypass, signing, key ratchet, role and token management, and the `forensic` / `semantic` / `exact` replay routes (`POST /api/runs/{run_id}/replay/{mode}`; none of them re-executes the workload — `exact` only checks eligibility — but they are classified `admin`, while `replay/dry-run` is `operate`) | Layer C |
  | `audit` | everything `read` covers **plus** the audit trail and recorded policy decisions (including `GET /api/policy/explain` and the `/export` of the audit reports) — and **never** `operate` or `admin`, at any level | orthogonal |

  `admin` ⊇ `operate` ⊇ `read`, and `admin` also reaches `audit` (the same super-role rule `nova server`'s RBAC already applies). `audit` sits **outside** the chain on purpose: the persona must see more evidence than an ordinary reader — including who did what — while being structurally incapable of changing anything.

  **Nothing changes on a laptop.** The `.serve-token` holds `admin`, and so does any token issued before this landed, so a single-user `nova serve` behaves exactly as it did. Authorization only bites once you deliberately mint a narrower credential:

  ```bash
  curl -X POST "http://127.0.0.1:4321/api/admin/tokens" \
       -H "Authorization: Bearer $(cat "${NOVAFABRIC_HOME:-$HOME/.novafabric}/.serve-token")" \
       -H 'content-type: application/json' \
       -d '{"label": "auditor-laptop", "confirmed": true, "scope": "audit"}'
  ```

  The response carries the token **once** and reports the scope it minted; `GET /api/admin/tokens` lists the scope of every issued credential. Omit `scope` and you get `admin`, i.e. the previous behaviour. The scope must be exactly `read`, `operate`, `admin` or `audit`: a typo such as `admn` or `Admin` is refused with 422 and nothing is stored. If a stored record's `scope` is ever not one of those (for example after a hand edit of `tokens.jsonl`), that token holds **no** scope and is refused with 403 everywhere except the public probes. It is listed as `none`. It never falls back to `admin`. Only a record with no `scope` field at all, which predates scopes, reads as `admin`.

  **An export is never weaker than the report it exports.** `GET /api/reports/{report_id}/export` takes the scope of the report itself: a `read` token that is refused `dashboard-audit` is refused its HTML/PDF export too.

  **Waiving the redaction check needs `operate`.** The RO-Crate, Audit Bundle and BagIt exports are `read`, but a request body that sets `allow_unsafe_skips` is refused with 403 to `read` and `audit` tokens (see [the redaction gate](cli-reference.md#redaction-gate-of-the-capsule-exports)). The dashboard never sends the field: when the check refuses an export, these panels and the run row's evidence export show the server's reason and the CLI command that exports anyway.

  **Your own Rego needs `admin`.** The Policy tab's Rego textarea (`policy_source`) and a custom `bundle_path` for the Rego test suite are refused with 403 to `read`, `operate` and `audit` tokens; they can still check and test the packaged policies. Whatever the scope, `opa` runs sandboxed: no server environment (so no `NOVAFABRIC_SERVE_TOKEN`), and no `opa.runtime`, `http.send` or `net.lookup_ip_addr`. A policy that calls one of them is a DENY whose reason names the undefined function.

  **A route with no classification is denied to everyone**, including the server token and a caller that sends no credential. That is deliberate: a forgotten classification then breaks a feature loudly instead of disclosing evidence quietly. A CI guard fails on the first unclassified route, so you should never meet this in a release.

  **Not yet:** roles assigned through `POST /api/admin/roles` are *not* read back as scopes — that surface is now `admin`-gated, which is what closes the cross-mode escalation, but per-request consultation of `role_assignments` arrives with tenant scoping (ADR-0229).

  The two WebSockets (`/api/tv5/ws`, `/topology/stream`) are not in the scope table, which lists HTTP routes. Each checks for itself before it accepts a connection: the host, the `Origin` a browser sends, and a token that holds `read` or more (the server token, or an issued one), sent in the header or through a [stream ticket](api-reference.md#live-streams-tickets-and-token-re-checks).

- **Tenancy posture** *(experimental, ADR-0229).* Authorization says what a credential may do; tenancy says whose data it may see. The stores behind the `nova serve` and `nova server` routes do not share a tenancy model:

  | Store | Class | Why |
  |---|---|---|
  | metadata store · evidence fabric · cost store · object capsule store | **aware** | each carries a real tenant discriminator — RLS + `begin_tenant_context()`, a `tenant` column, a `tenant_id` column, and the `capsules/<tenant>/…` object key respectively |
  | TSA nonce store · collector health file | **agnostic** | neither holds anything of a caller: a random number and a time, and process figures of the whole deployment |
  | capsule directory · object store files read by the storage routes · runs index · knowledge graph · lineage store · audit log · events log · dashboard audit log · issued tokens · asset registry · asset labels · protected labels · annotation queues · score configs · eval cards · price catalog · sessions · incidents · legal holds · erasure queue · redaction subject index · tool permission index · entity review queue · entity aliases · saved views · dashboards · topology store · scores · evidence bundle folder · promotion proposals and approvals · Sigstore bundles · API keys · promotion policies · role assignments · content search index · query row cache · backup sets · ratchet state · seal log · KG ingest tracker · recorded replays · experiments · WORM locks · retention policy files · OTLP resend index · subject keys · replay jobs · 3D topology snapshots · exports folder · OTLP log files · S3 capsule store · organizations and workspaces · SCIM users and groups · offline token records and revocations · webhooks · usage ledger · server capsule store · delete tombstones · upload spool · erasure receipt files · run delete from the local metadata store · cost summary by run · KuzuDB, PostgreSQL and JanusGraph lineage · event spool · bypass notification file · evidence export records, replay progress, device sign-in codes and webhook deliveries held by a server process · signing key · content digest key | **unsafe** | no route can scope them by tenant, so they cannot answer "show me only tenant X" |

  Because stores are unsafe — including the runs index behind `/api/runs` — **multi-tenant mode is refused rather than served**. Setting `NOVAFABRIC_SERVE_TENANCY=multi` makes `nova serve` exit before binding a socket, naming every blocking store and why (a direct `create_app()` call raises the same message):

  ```
  NOVAFABRIC_SERVE_TENANCY=multi was requested, but 74 store(s) behind the serve
  and server routes cannot answer a tenant-scoped question:
    - annotation_queues: no tenant field, so
      /api/console/read/annotate-queue-list would span every tenant
    - api_key_store: keys carry a workspace, which nova serve does not filter on,
      so /api/admin/api-keys and the key inventory report would list every
      tenant's keys
    - asset_labels: no tenant field, so the label operations of /api/console/read
      would span every tenant
    - asset_registry: no tenant field, so /api/assets would span every tenant
    - audit_log: no tenant field, so the alert rows of /api/alerts/recent and the
      alert digest would span every tenant
    …
    - knowledge_graph: KuzuDB has no RLS analogue and the graph schema carries no
      tenant property; a tenancy model for it needs its own ADR (ADR-0229 OQ-2)
    - lineage_store: the SQLite lineage schema carries no tenant column, …
    - runs_cache: the runs index has no tenant column, so /api/runs and every list
      built on it would return rows from every tenant (ADR-0229 OQ-1)
  ```

  This is deliberately blunter than ADR-0229 D2's per-endpoint 503: refusing only the KG and lineage panels would keep serving `/api/runs` unscoped, and an operator watching some panels refuse would reasonably conclude the rest were scoped. **`nova server` is not a multi-tenant alternative today**: it is the multi-user REST API, but its capsule store is shared and an upload registers no tenant rows in the metadata store ([server admin guide §4](ops/server-admin-guide.md#4-tenancy-and-isolation)). For more than one tenant, run a separate deployment, with its own capsule directory and databases, for each.

  `GET /api/doctor` reports the posture of every store under the `tenancy_posture` check. Single-tenant is a correct posture, so the check reports `ok`; read the `blocking` list, not the flag.

- **Server-side paths are confined** *(works today)*. Several actions take a server-side path in the request body: the evidence export's output and signing key, capsule migration's source and output, policy signing's key, cert and DB, the KG and lineage `capsule_path`, the policy-test bundle, and the metadata rebuild target. Each path is resolved (`~` expanded, symlinks followed) and must land inside an allowlisted root. **Writes** go only to `$NOVAFABRIC_HOME/exports`, `$NOVAFABRIC_HOME/evidence` or `$NOVAFABRIC_EVIDENCE_DIR`; in the evidence folder, the evidence export accepts only the file name `<run_id>.zip` (409, [API reference](api-reference.md#paths-in-requests)). **Reads** may also use `$NOVAFABRIC_HOME` and the server's capsule directory. A `..` segment or a path outside the roots gets 403. Reads never reach the server's own secrets: the token stores, `.env`, `dek.db`, the ratchet state, `config.yaml`, the audit logs, or (for a source path) key material and `*.pem`/`*.key` files; a directory containing one, such as `$NOVAFABRIC_HOME` itself, is refused too (403). A relative path is taken from `$NOVAFABRIC_HOME` (reads) or `$NOVAFABRIC_HOME/exports` (writes). To use another directory, for example a mounted volume, list it in `NOVAFABRIC_SERVE_PATH_ROOTS` (absolute paths, separated by `:` on Linux and macOS) before starting `nova serve`. The former denylist and its `NOVAFABRIC_SERVE_ALLOW_ANY_PATH` opt-out are gone; `nova serve` warns if that variable is still set.
- **Dashboard promotion follows the CLI gate** *(works today, ADR-0312)*. The Registry tab's Promote button is a single-actor `nova promote direct`, and it is gated the same way: `production` is refused (403) unless an OPA policy explicitly allows the `promote_direct` action, and **force** does not bypass that. Use `nova promote propose` + `nova promote approve` to reach production.
- **DNS-rebinding defence.** The `Host` header must be `127.0.0.1`, `localhost`, `[::1]`, or a host you listed with `--allowed-host` / `NOVAFABRIC_SERVE_ALLOWED_HOSTS` ([Allowed hosts](cli-reference.md#allowed-hosts), **experimental**). Other hosts, and requests with two `Host` headers, return 403 even with a valid token.
- **No cross-origin access by default** *(experimental)*. The dashboard is served by the server it talks to, so no CORS headers are sent. [Development CORS](api-reference.md#cross-origin-dashboards-development-cors) (`NOVAFABRIC_SERVE_DEV_CORS=1`) allows the four loopback development origins (ports 4321 and 4322) and no other. Defence in depth — the token is the authoritative gate.
- **Constant-time token compare.** `_consteq` compares bytes equally regardless of where the mismatch is.
- **Server-side state is plain files, shared with the CLI.** Stopping the server leaves behind what it persisted: under `$NOVAFABRIC_HOME`, the serve token (`.serve-token`), issued tokens (`tokens.jsonl`), the dashboard audit log (`dashboard-audit.jsonl`), the GDPR erasure queue (`erasure.db`) and dashboards (`dashboards/`, as `nova dashboard`); saved views in `$NOVAFABRIC_VIEWS_DIR`, else `./.novafabric/views` under the server's working directory (as `nova view`); and any artifacts the user created (evidence bundles, exports). Registry and lineage live in the same `registry.db` the CLI uses; the dashboard keeps no database of its own beyond `erasure.db`.

---

## Audit log

`nova serve` appends JSONL records to `~/.novafabric/dashboard-audit.jsonl` (override with `NOVAFABRIC_DASHBOARD_AUDIT_FILE`). [What is recorded](#what-is-recorded) lists the calls that write one. Each record has:

- `audit_id` — UUID
- `ts` — ISO 8601 timestamp
- `action` — e.g. `register_asset`, `eval_asset`, `promote_asset`, `forensic_replay`, `redact`, `export_evidence`
- `args` — the action-specific arguments (no secrets — the YAML body of `register_asset` is recorded only as a length, not the content)
- `cli_equivalent` — the `nova …` command a human could re-run; empty when there is none, as for issuing or revoking a dashboard token. Since v0.124.0 each value in it is quoted for a shell. Records written by v0.122.0 and earlier releases are not rewritten and keep their line as it was. Records that `nova server` writes here can hold a `METHOD /path` line instead; from v0.127.0 a word of it that a shell would act on, such as one with a value from the request, is quoted the same way, and older records keep their line
- `actor_token_fp` — the acting subject. On action records it is a fingerprint of the credential: for the server token, 12 hex characters of a domain-separated SHA-256 (stable, and never a prefix of the token); for an issued token, the start of its listed fingerprint. On `authz.denied` records it is `local` for the server token, the issued token's fingerprint, or `anonymous`; on `session.refused` records it is `anonymous`. Never the token itself, nor any part of it. Records written before this fix carried the token's first 8 characters; rotate the serve token if those records left the machine
- `result` — `ok`, `error`, or `denied`
- `error` — present only on failures

An authorization failure is itself an audited event: a **403** appends an `authz.denied` record with top-level `required_scope`, `held_scope` and `resource` (ADR-0231 D4 — a SIEM rule that has to reach into a free-form payload to find them breaks the next time that payload changes). A **401** appends nothing — a 401 is usually a stale browser tab, and recording the credential that produced it would put the bearer token back in a log that v0.98.0 took it out of. The exception is a [refused sign-in](#what-is-recorded), recorded without anything that was presented.

Records also carry, since ADR-0231:

- `actor` — `{"identity_source": "shared-token" | "credential" | "federated", "id"?: …}`. **The log states how well it knows the actor rather than implying it knows.** With the shared `.serve-token` every record carries the same fingerprint, so `identity_source` is `shared-token` and `id` is **absent** — not null. An ADR-0228 issued token is `credential`.
- `resource`, `prior`, `current` — before-and-after state for the mutation, captured **at the mutation site**. A re-read afterwards would race concurrent writers and record a transition that never happened. Supplied today by `assign_role` and `revoke_role`; the remaining handlers are deferred and enumerated in ADR-0231.
- `redaction` — `{applied, ruleset, findings}`, proof that captured state passed the ADR-0187 ruleset. This log is append-only and deliberately unrotated, so unredacted state would sit on disk permanently.

**Exporting to a SIEM is unchanged** (ADR-0191): `nova audit-log export --source dashboard --format ocsf|cef|jsonl`. ADR-0231 added no format and no sink; the same records simply carry more.

⚠ In the OCSF projection a token fingerprint appears as `actor.user.uid` with `user.type_id: 0` (Unknown) and `actor.nova_identity_source`, **never** as `actor.user.name`. It used to be `user.name`, which a SIEM renders in a column headed *User* — reading as a person when it is one shared session credential.
- `extra` — action-specific metadata (e.g. `asset_id`, `replay_id`, `size_bytes`, `key_autogenerated_at`)

The file is append-only with mode 0600. To read it: `cat ~/.novafabric/dashboard-audit.jsonl | jq` or use the dashboard's **Audit** tab.

### What is recorded

These calls write a record, for an attempt that is refused or fails too.

| What | `action` |
|---|---|
| Rebuild, indexes, migration | `rebuild_metadata_db`, `reindex_runs`, `ingest_capsule`, `lineage_import`, `capsule_migrate`, `topology_seed` |
| Knowledge graph changes | `kg_init`, `kg_ingest`, `kg_ingest_all`, `kg_alias_register`, `kg_entity_approve`, `kg_entity_reject` |
| Signing | `policy_sign`, `sigstore_sign`, `ratchet_init`, `ratchet_rotate` |
| Compliance exports | `export_aibom`, `export_c2pa`, `export_hipaa_proof`, `export_nist_rmf`, `export_rocrate`, `export_ropa`, `export_audit_bundle`, `export_examiner`, `export_euaiact`, `export_prov`, `aibom_generate` |
| Assets | `register_asset`, `eval_asset`, `approve_asset`, `promote_asset`, `rollback_asset`, `unregister_asset` |
| Runs | `forensic_replay`, `dry_run_replay`, `semantic_replay`, `exact_replay`, `redact`, `score_submit`, `capsule_delete` (also `_refused`, `_failed`) |
| Other exports | `export_evidence`, `export_system_card`, `evidence_cart_export`, and `export_<kind>` for the other Compliance exports |
| Console upload checks *(experimental)* | `console_upload_check`: the operation, and the size and SHA-256 of each file sent, not what the file holds |
| Dashboard sign-in *(experimental)* | `session.sign_in` (`args.method` is `link` or `token`), `session.sign_out`, `session.refused` (result `denied`), `session.new_link` (`nova serve --new-link` without `--scope`; a scoped link is recorded as `issue_token`), `session.end_all` (`nova serve --end-sessions`, recorded only when it succeeds; `args.revoked_tokens` is a count) |
| Administration | `issue_token`, `revoke_token`, `issue_topology_credential`, `revoke_topology_credential`, `assign_role`, `revoke_role`, `dashboard_apply`, `view_save`, `view_delete`, `incident_open`, `incident_transition`, `erasure_request`, `seal_bypass` |

A refused Compliance export or saved view records the HTTP status in place of the refusal's text, which can quote the request. A viewer token that cannot be revoked at sign-out is recorded as `revoke_topology_credential` with the result `error`.

These attempts are not recorded, on purpose:

- A call that needs `confirmed: true` and does not have it. It attempts nothing.
- A request turned down before its route runs, such as one with no token, with a body that is not JSON, or with fields of the wrong type. Nothing was attempted. A `403` is recorded, as `authz.denied`.
- A Compliance export of an unknown kind (`404`). It names no export.

**When the log cannot be written.** The calls in the table check the log before they act: when it cannot be opened for appending, the answer is `503` with `the dashboard audit log cannot be written, so nothing was done`. When the write fails only after the action, the status does not change and the server log names the action. An answer that reports what was done, or a refusal with a body of its own, has `audit_recorded: false` added. A request refused with only an error message (`{"detail": …}`) carries no such field: there the server log alone says that the record is missing. Do not repeat a call that ran. The console warns about every answer that carries the field, whichever action it was: a warning at the top of the page names the request (method and path) and stays until you dismiss it or reload the page. Some calls differ:

- **Revoking a token or a role** (`revoke_token`, `revoke_role`) goes ahead without the check, so that access can be taken away while the log is broken.
- **Issuing a token or a viewer credential** (`issue_token`, `issue_topology_credential`) hands nothing out when the record cannot be written: the answer is `503` and the token is withdrawn.
- **Signing in and out** goes ahead whether or not it can be recorded; the answer then carries `audit_recorded: false` and the server log names the lost record. A sign-out revokes its viewer tokens either way.
- **Deleting a run** answers `500` with `audit_append_failed` when the capsule was deleted and its record was not written. The text also names the stores that may still hold the run.

A seal bypass is recorded in the seal's own chained log before it takes effect; when the dashboard record of it cannot be written, the answer carries `audit_recorded: false`.

Not written to this log:

- **Legal holds and PII erasure** are recorded in the hash-chained audit log; `nova audit-log export --source audit` writes it out and checks the chain. A hold is placed or released only when that log takes an entry (otherwise `503`), and an entry lost afterwards is answered with `audit_recorded: false`. The console warns about it as about any other, and the Holds tab and the two erasure panels also say it beside the action. A held, deferred or failed erasure request erased nothing and is not run again later, so send it again once the hold, the retention period or the error is gone.
- **Reading and checking** (queries, verify, validate, compare, cost, knowledge graph searches, the audit report) stores nothing. A refused policy check is recorded as `authz.denied`.
- **The short-lived stream and download tickets**, a sign-out that was refused, and a session that ends by a time limit, a restart or `nova serve --end-sessions`.
- **OTLP ingest** is a collector's traffic, not a dashboard action. Trace ingest is recorded only when the server is set to store content.

**Refused sign-ins are limited.** After 10 within 60 seconds from one address, `POST /api/session` answers `429` with `Retry-After`; a fresh link still signs in. To keep callers without a credential from filling the log, it takes at most one `429` record per address in that window, 100 refused sign-ins in all and, counted apart, 20 requests from another origin. All loopback addresses count as one address, so another local user can block token sign-in from the same machine; a link still works. Details: [Dashboard sign-in](../SECURITY.md#dashboard-sign-in-in-nova-serve).

The records name what a call was about by identifiers and paths. They hold no key material, no knowledge graph names and no list of policy subjects, only how many; `export_evidence` records the path of its signing key.

A credential sent inside a value, such as a connection string in a path field, is replaced by `[REDACTED]` before the record is written. The rules find known forms (URL passwords, `password=`, token shapes, and the value after `--auth`, `--cookie`, `--credential` or `password`); they cannot find a secret that looks like an ordinary word, such as `password` followed by letters only. A URL password is taken to run to the last `@`, so more than the password can be masked. A record keeps the first 4,096 characters of a value and reads at most 8,192 of them for credentials; a longer one loses its last, broken word, and the record says how long it was. For a long unbroken value of up to 32,768 characters in which no secret shows, it also gives the SHA-256. One metadata database rebuild runs at a time: while one does, another request is answered `409` and recorded, not queued. A rebuild that never ends is cleared by restarting the server. Records written by an earlier version keep what they hold.

Where the mask takes a part of a role subject (such as `api_key:name`), the record also carries `subject_ref`, an HMAC of the subject under the installation's content-digest key. The same subject gives the same reference. To check a known subject, compare with `keyed_digest(load_digest_key(), subject, domain="dashboard-audit-subject")` from `novafabric.capture.content_digest`, in lower case after `hmac-sha256:`.

---

## Trace viewer (v0.7.1)

The **Trace** view (click a run row → "Trace" button) shows three sub-tabs:

### Waterfall tab

Renders the `trace.jsonl` span tree as an indented Gantt chart.

- **Span tree** — indented rows; collapse/expand branches by clicking the arrow.
- **Agent label column** — shows the `nova.agent.id` of the span's owning agent
  (or the nearest non-root ancestor name when the attribute is absent).
- **Outcome coloring** — bar colour encodes outcome: green = success/ok, red = any
  error status. Span type is readable from the span name, not the bar colour. The mark before
  the name says the outcome without colour: a check (ok), a cross (failed) or an open ring
  (unknown).
- **Wall-clock concurrency** — each span's bar starts at its true wall-clock offset;
  concurrent spans overlap visually as they did at runtime.
- **Timeline ruler** — 6-tick ruler across the full run duration.
- **Calls** — model (◈) and tool (⚙) calls are drawn under the root span by their recorded
  `started_at`; a call without one is listed last with no bar (*start time not recorded*).
- **Selection** *(experimental, #268)* — in the run inspector, choosing a call selects the
  same event as the Events view (`event=` in the URL); see *Failure-first run explorer and
  event inspector* above.

### Thread tab

Chronological sequence of every model call and tool call, styled as a conversation.

- **Agent badge** — coloured pill showing which agent issued the call. When
  `nova.agent.id` is absent the dashboard infers the agent name from the model
  call's system prompt (regex: `"You are the X"` → `x`; see ADR-0035).
- **Agent group dividers** — a coloured separator appears whenever the active agent
  changes, giving visual phase-boundary annotations without requiring `nova.phase`.
- **Outcome avatar border** — the avatar circle border is green for success, red
  for any error status.
- **LLM call detail** — model name, system (openai / anthropic / ollama / …),
  separate input↑ / output↓ token counts, cache-hit indicator, finish reason badge
  (stop / tool_calls / length / …).
- **Langfuse prompt** *(experimental)* — on an imported call that carries one, the prompt name
  and version, marked *stated by the source, not checked*. A name that ingest withheld is
  said to be withheld
  ([details](integrations/langfuse.md#which-langfuse-prompt-a-run-used)).
- **Expandable rows** — click any event to expand its full arguments (tool) or last
  message + completion text (model). Collapsed: shows first 200 chars inline.
- **Timestamp** — ISO wall-clock time shown above each event (HH:MM:SS.mmm).
- **Selection** *(experimental, #268)* — in the run inspector, **Select** on a call selects
  the same event as the Events view and the Waterfall (`event=` in the URL).

### Long traces

*Experimental.* With more than 200 rows, the Waterfall and the Thread draw only the rows in
view, in a scrolling box, so a run with 5,000 calls opens a small page. Shorter traces are
drawn whole, as before.

- **Keys** — the list is one Tab stop. The arrow keys move one row, `Page Up`/`Page Down` one
  screen, `Home`/`End` to the first and last row; `Tab` goes through the buttons of the current
  row, `Enter` presses one.
- **Find in trace** — the browser's own find sees only the rows on screen, so the box above the
  list searches all of them: names, agents, and in the Thread also arguments, results and
  message text (as much of them as an expanded call shows). `Enter` goes to the next match and
  `Shift+Enter` to the previous one. A match is outlined and becomes the Tab stop; the selected
  event does not change. Rows inside a collapsed span are not searched, and the box says how many.
- **Selection** — a link with `event=`, a selection made in another view and **Jump to first
  failure** scroll to the call wherever it is. The selected and the focused row stay in the page
  while they are out of view.
- **Screen readers** — each row says its place in the whole list, not among the drawn rows.
- **Loaded in part** — a run opened in the Trace view loads its first 1,000 records of each kind
  (model calls, tool calls, spans) and no more by itself. The view says how many of how many are
  shown, and **Load more** reads the next 2,000 of each. The focused row, the selected call and
  the search text stay as they are. Until all are loaded, counts, the search, **Jump to first
  failure** and the Swimlane's wall-clock are about the loaded calls and say so, and an empty
  stretch of the timeline can hold calls that are not loaded. Opening another view of the run,
  such as Events, reads on as described under *Long runs are read in parts*.

The Swimlane still draws a bar for every loaded call.

### Swimlane tab

Gantt chart with **one horizontal lane per agent** — designed to make parallel
evidence-gathering phases visible at a glance.

- **Lane per agent** — inferred or explicit via `nova.agent.id`.
- **Bar per call** — model calls and tool calls appear as bars; width encodes
  duration, x-position encodes wall-clock start offset. A call with no recorded start time has a
  dashed bar at the left edge; that place is not a time.
- **Outcome colours** — green = success, red = error/failure, grey = outcome unknown. A cross
  above the bar marks a failed call and an open ring an unknown one, so the outcome does not
  depend on the colour. Hover for details.
- **Graceful degradation** — when no agent attribution is available, all calls
  appear in a single "root" lane with a hint linking to ADR-0035.
- **Selection** *(experimental, #268)* — in the run inspector, each bar is a button that
  selects the same event as the Events view and the Waterfall (`event=` in the URL). The
  chart is one Tab stop; the arrow keys move between bars.

### Adding agent attribution to your agent code

```python
# When writing a model call record, add nova.agent.id:
capsule.append_model_call({
    "model_call_id": ...,
    "nova.agent.id": "kubernetes_sentinel",
    "nova.agent.type": "evidence",
    # ... rest of gen_ai.* fields
})

# Same for tool calls:
capsule.append_tool_call({
    "tool_call_id": ...,
    "nova.agent.id": "kubernetes_sentinel",
    # ... rest of fields
})
```

When `nova.agent.id` is present the swimlane and Thread views use it directly.
When it is absent the Thread view falls back to system-prompt inference; the
swimlane shows a single root lane.

---

## Evidence Tab (v0.9 + v0.11)

See [ADR-0037](./decisions.md).

The Evidence Tab is a fully operational view over real bundles on disk. It needs at least one exported bundle. A single-run export and an evidence cart export both write to the folder this tab lists: `$NOVAFABRIC_EVIDENCE_DIR`, else `$NOVAFABRIC_HOME/evidence/` (works today). `nova export-evidence` writes where its `--output` says.

**Bundle list view** — table of all bundles found in the evidence directory, showing `run_id`, timestamp, file size, and a manifest-hash integrity badge. The badge is a shallow check (SHA-256 of `manifest.json` fields) that runs at list time; use the Verify button for cryptographic assurance. *(Works today.)* The server lists only the newest bundles; when there are more, the list says how many are not shown, and Home counts `verified` and `not verified` over the listed ones only. A verify request that gets no verdict reads `Not verified` with the reason.

**Detail pane** — selecting a bundle opens a detail pane showing the DSSE statement (pretty-printed JSON), attestation hashes for each artifact, and the signing key fingerprint (first 16 hex chars of the SHA-256 of the public key).

**Verify button (v0.11)** — calls `POST /api/evidence/{bundle_id}/verify` server-side. The route runs the same verifier as `nova verify <bundle>.zip` (`evidence/bundle_verify.py`), so the dashboard and the CLI reach the same verdict on the same bundle. The badges:

| Badge | What is verified | When neutral (`–`) |
|---|---|---|
| `valid` / `invalid` | The overall verdict: every check below that ran passed. Hover for the list of failures | Never |
| `content ✓ / ✗` | Every artifact digest, no missing, extra or duplicate member, `manifest_hash`, and each signed subject recomputed from the bundle's own `run-capsule/` copy and lineage `edges.jsonl` (`manifest.json` itself is not signed) | Against a server older than this check |
| `signer ✓ / ✗ / unanchored` | Whether every attestation was signed by a key in the operator's evidence trust list | `signer unanchored`: the server has no trust list, so the signatures verify only under the key shipped in the bundle. That proves the bundle is consistent, **not who signed it**; hover for the signer's key fingerprint |
| `sig ✓ / ✗` | Every listed attestation is signed and its DSSE signature verifies (with the detached `.sig`) | Never — always attempted |
| `tsr ✓ / ✗ / –` | RFC 3161 TSR in `manifest.dsse.tsr` against the DSSE bytes | When timestamping was not requested at export time |
| `log ✓ / ✗ / –` | NovaSeal Merkle log inclusion for the capsule with this run id on the server | When `novaseal.yaml` is not configured or the capsule dir is not locally available |

When the bundle says it is a selection of runs, its own words stand under the badges and in the detail pane (*experimental*), for example `PARTIAL hand-over: this bundle holds 2 of the 5 runs its producer listed; 3 left out`. `valid` then means that what is there is unchanged, not that every run is there. No such line does not mean the bundle holds every run.

A bundle is `valid` when all non-null checks pass. `valid` with `signer unanchored` means "unchanged since signed by whoever holds the key in the bundle": anyone can re-sign an edited bundle with their own key and reach that state.

**Pinning the signer.** Put the Ed25519 public keys you trust, in PEM (the format `nova verify --public-key` takes; several blocks may be concatenated), in `$NOVAFABRIC_HOME/evidence-trusted-keys.pem`, or point `NOVAFABRIC_EVIDENCE_TRUSTED_KEYS` (in `nova serve`'s environment) at such a file. A bundle signed by any other key then reads `signer untrusted` and `invalid`. A key sent in the request is never used. A configured trust list that is missing, empty, unreadable or holds a non-Ed25519 key makes the route return 500: a broken anchor never silently becomes "unanchored". The file is read on every request, so editing it takes effect without a restart. A bundle above 1 GiB uncompressed is refused with 413; run `nova verify` on it instead.

<a id="download-button"></a>**Download** — saves the raw ZIP for offline verification (`openssl ts -verify`) or sharing. *(In the bundled `nova serve` dashboard since v0.110.0.)* The button first asks the server for a single-use download ticket (`POST /api/evidence/{bundle_id}/download-ticket`, sent with the `Authorization` header, `read` scope), then navigates to `/api/evidence/{bundle_id}/download?ticket=…`. The token never enters the download URL; the ticket that does is valid once, for 60 seconds, for that bundle only, so a copy left in browser history or a log is already spent or expired. The ZIP is sent with `Cache-Control: private, no-store`. If the ticket cannot be minted (an expired session, a missing bundle, or an older server without the ticket route), the button shows the error next to it and nothing is downloaded. Once the ticket is minted the browser takes over: if the server then refuses it (the ticket was already spent, expired, or evicted because more tickets were minted meanwhile, or the token or browser session that minted it has ended), the refusal appears as a **failed download in the browser's download list**, not as a message in the dashboard. A ticket works once, so retrying or resuming a download (including the browser's own *Resume* or *Retry*) needs a new click on **Download**.

Below the `admin` scope, **Download** is refused, with the server's reason next to the button, for a bundle that holds content the token is not served: a file hidden by its name (`.seal/` aside), also one only recorded as not covered by the seal, or the recorded reason why a capsule was left unsealed, or a bundle the server cannot look into. The bundle is signed, so it is sent whole or not at all; an `admin` token gets it ([details](api-reference.md#server-paths-in-responses)). The detail pane of such a token also leaves hidden files out and says how many, and verification results write a hidden file as `(hidden file N)`. *(Experimental.)*


### Records of a run *(experimental)*

Below the bundle list, **Records of a run** shows what a run stored about itself. Type a run id
and press **Read record** (or Enter). The page asks the server for the run record once, with a
one-line record page (`GET /api/runs/{run_id}?limit=1`), so the records of a long run are not
fetched. It writes nothing. Then choose the **kind of record**; each kind shows how many entries
it holds, `none`, or `unreadable` for a malformed block. A capsule that is not on disk, and a
read that fails, are shown as errors, never as "no record". A finding of the server about the
seal stands above the records.

The command palette opens this section directly: **Evidence › Media provenance** or **Evidence ›
Consent receipts** chooses the kind and puts the cursor in the run id field. The address names the
kind (`?tab=evidence&records=media` or `records=conversation`), so it can be bookmarked.

#### Media provenance

What a run recorded about its images, audio and video: the record that `nova provenance show`,
`nova provenance output` and `nova provenance watermark show` print.

**These are stored results. The page compares nothing by itself.** On a server started with
`nova serve --experimental --console-read`, **Verify bindings** under the record has the server do
what `nova provenance verify` does, reading only:

- The first line says how many bindings **failed**, or that all **matched now**, or how many matched
  and how many are not established (no hash binding declared, or nothing to compare with). A binding
  that was not compared is never counted as matched, and says why.
- The certificate chain is not checked, as in the CLI: no offline verifier ships.
- When the server cuts a long list, the page gives no total of it.
- Without `--console-read` there is no button: the page says so and keeps the command to copy.

`nova provenance bind` changes the capsule, so it is copy only.

- **The first line says what the record holds**, with a mark and in words: how many bindings
  failed when they were recorded, that all matched, or how many declare no hash binding.
- **Manifests bound to content** — one row for each manifest: the content hash, whether it is an
  input or an output of the run, the manifest kind and digest, the signer, and the stored checks.
  *Active manifest resolved* or *did not resolve*; *Hash binding matched*, *did not match*, or
  *No hash binding declared* (a missing claim is not a failed one); *Certificate chain not
  checked*, because no offline certificate chain verifier ships. A row also says whether the
  comparison used the stored bytes or only the recorded hash, and whether the manifest bytes
  were kept.
- **Output receipts** — the rows for outputs of the run: the producing model and run, whether
  an AI marking was claimed (`yes`, `no` or `unknown`) and the receipt digest.
- **Watermark claims** — *Claimed present*, *Claimed absent* or *Nothing claimed*, with the method and
  the source of the claim. A claim is recorded; no detector is run. *Nothing claimed* is not a claim
  of absence.
- **Media files that were not read** when the record was made (they leave the capsule, go
  through a link, or are too large) are listed in a note: those parts were compared with the
  recorded hash, not the bytes.

What differs from the CLI:

- The page never refuses a run for its seal. When the seal of the run does not verify, the
  server's finding stands above the record. The commands refuse a capsule whose seal cannot be
  read.
- An entry that does not fit the record shape is left out and named by its position only; the
  commands print a block with such an entry as if the run had none.
- At most 200 rows of each list are shown; the counts are of the whole record.
- `nova provenance watermark show --bind` (read claims from manifests, and `--write` them),
  and `nova provenance bind` stay in the CLI: the page shows the command to copy.
- A run without the record says so and shows the `nova provenance bind` line that looks for
  manifests without changing the capsule.

#### Frontier safety

What `nova safety control show`, `nova safety tripwire list` and `nova safety signal list` print,
from the run's `facets.frontier_safety` block, with the same columns:

- **Control-protocol decisions**: protocol, decision, governed action, monitor, verdict
  reference and C4 guardrail reference. A field takes a governed-action digest, as `--action`
  does.
- **Fired tripwires**: indicator, framework, commitment, what triggered it and the verdict
  reference, filtered by framework as `--framework` does. A fired tripwire is reported; it is
  never drawn as a failure of the run.
- **Alignment-risk signals**: deception signals, sandbagging records, autonomy attempts (with
  the reported total) and elicitation records, filtered by type as `--type` does.

The page prints the boundary line the commands print: NovaFabric records external decisions by
reference, computes no verdict and blocks nothing. A run with nothing recorded is **not
evaluated: neither safe nor unsafe**. The filters work on the record already read, and the copy
line of each table carries the filter.

These records hold references (digests, URIs, ids), never content. An entry that does not fit
the record shape (a missing field, a value that is not a digest or a reference where one is
required, or inlined content) is **never printed**: it is counted and named by its position.

What differs from the CLI:

- The commands refuse the whole block (exit 2) when any record in it does not fit; the page
  shows the records that fit. The page does not read the threshold evaluation or the commitment
  binding, which these three commands do not print either.
- The page never refuses a run for its seal, and the commands do not check it.
- At most 200 rows of each list are drawn, and there is no `--json` output.

#### Embodied

What `nova embodied odd show`, `nova embodied sim2real show`, `nova embodied teleop list` and
`nova embodied timing show` print, from the run's `facets.embodied` block:

- **Operational design domain (ODD)**: the digest of the declared domain and the observed
  excursions (time, condition, observed value). The verdict is always null: the safety
  judgement is the operator's. No excursion is not a finding that the system stayed inside.
- **Sim-to-real binding**: the simulated policy, the simulation environment, the domain
  randomization, the deployment run and whether the binding is unbound. A binding with no
  policy reference is unbound, as the command reads it.
- **Teleoperation handoffs**: time, direction, pseudonymous operator, trigger and latency,
  filtered by direction as `--direction` does.
- **Clock domains**: domain, time source, offset (or *unrecorded*) and largest observed latency.

A condition or an observed value that looks like a credential is replaced by *(not shown: looks like
a credential)*; the command prints it as stored.

Each missing record says what its command says for it. The page prints the boundary line and
the notes the commands print. The kind shows the number of entries: the ODD record, the
binding, the handoffs and the clock domains together.

A record or an entry that the command would refuse is **never printed**. It is named by its
position only, or the page says that the record does not fit. A list that is out of time order,
or that records a clock domain twice, shows no row.

What differs from the CLI:

- The commands report the whole record or list as defective when any entry in it does not fit;
  the page shows the entries that fit.
- The page does not show the two warnings the commands work out from the record: a handoff
  direction repeated twice in a row (`teleop list`) and a sensor clock domain with no timing
  entry (`timing show`).
- **The page checks nothing.** A server started with `--console-read`
  can run `nova embodied trajectory verify` and `nova embodied sim2real verify` from the Commands tab
  (experimental); there, `sim2real verify` re-hashes no local file. The page shows each command to copy.
- The page never refuses a run for its seal, and the commands do not check it.
- At most 200 rows of each list are drawn, numbers are shown as stored, and there is no
  `--json` output.

#### Science

What `nova science lab show` and `nova science instrument show` print, from the run's
`facets.science_provenance` block:

- **Lab experiment**: lab kind, whether it was a simulation or real, the run id of the lab, the
  protocol and outcome digests, the declared start time (or *not declared*), the lineage node (or
  *none*), the number of instrument references and the experiment digest.
- **Instruments**: id and class, firmware digest, calibration record digest and time,
  manufacturer reference and record digest.

These are declarations of the producer: NovaFabric never contacted a lab or an instrument. The
page prints the boundary line of the commands, and what a command says for a missing record. The
kind shows the number of entries: the experiment and the instrument records together.

A record that the command would refuse is **never printed**. An instrument is named by its
position only, or the page says that the record does not fit. A list with two records of the same
record digest shows no row. Long texts are cut at 200 characters.

What differs from the CLI:

- The commands refuse the experiment and the instruments together when any one record does not
  fit; the page shows the records that fit.
- The commands run the secret scanner of the capture over every text. The page looks only for
  common key shapes, so it can show a text that the command refuses as a secret.
- **The page checks nothing.** It computes no digest again, matches no instrument reference and
  compares no calibration time. A server started with `--console-read` can run
  `nova science lab verify` and `nova science receipt verify` from the Commands tab (experimental); the page
  shows each command to copy. The reproducibility receipt
  (`nova science receipt build`) and the hypothesis lineage in the same block are not shown.
- The page never refuses a run for its seal, and the commands do not check it.
- At most 200 instruments are drawn, and there is no `--json` output.

#### Conversation

What `nova consent show`, `nova hitl context show` and `nova hitl handoff list` print, from the
run's `facets.conversation` block. **These records are about people.** The page shows the declared
fields of the three record types and nothing else: never a turn of the conversation thread, never
message content and never an added field.

- **Consent receipts**: receipt id and digest (and the turn, when one is named), the pseudonymous
  data subject, purpose and processing codes, time given and expiry (`-` when none), and the
  withdrawal time or *not withdrawn*, with whether the consent can be withdrawn.
- **Decision-context receipts**: deciding turn, decision, reason (a code, or a digest), decision
  time, the pseudonymous person who decided, the items shown to that person (kind, digest, time),
  the context root and an approval reference. A **Deciding turn** field narrows them as `--turn`
  does; a turn with no receipt says what the command says. The command needs `--turn`; the page
  shows every receipt until a turn is typed.
- **Accountability handoffs**: turn and time, from and to, scope codes and reason, and the stored
  signature with its signer, key and run id.

The page prints the notices of the commands, and `Consent receipts: 0` or `Handoffs: 0` as they
do. The kind shows the number of entries of the three lists together.

A record that the command would refuse is **never printed**. It is named by its position only: a
ref that holds an `@` (an e-mail address), a person not written as a `human:` ref where the record
needs one, a reason written as a sentence, or an added field whose name says that it holds
content. When the conversation thread itself does not fit, `hitl context show` and
`hitl handoff list` print an error and nothing else, so the page shows no receipt and no handoff
of theirs.

**What the record shape does not stop.** A single word such as a first name passes as a turn id, and
the part of a ref after `human:` may be a readable name. The commands print such a value, and so does
the page. A run recorded before the current rules may also hold an e-mail address as a turn id, or a
ref with a full-width `@`. The page shows such a record with *(not shown: holds an @, as an e-mail
address does)* in place of the value, here and in the human-oversight records of the Governance tab;
the commands print it as stored. A deciding turn that you type yourself is still matched.

What differs from the CLI:

- **The tables check nothing**, and show none of the values the commands work out. The one check the
  page offers is for the consent receipts (below). For a decision:
  whether the turn is in the thread, whether the context root matches the shown items, whether an
  item was rendered after the decision, a second receipt for the same turn and whether the decider
  wrote the turn. For a handoff: whether the turn is in the thread, the signature check, the key
  binding and the run binding.
- **Whether a consent is in force today is not said**, by the page, by `consent show` or by the check:
  no expiry is compared with the time.
- `nova consent verify-attestation` needs a file and `nova hitl context verify` is run from the Commands
  tab; this page shows each command to copy. `consent record`, `consent withdraw` and `consent attest`
  write: the page shows them to copy, under **Commands that change records**, and runs none of them.
  `attest` needs your private key.
- The added fields that `--json` prints, and the error name of a refused entry, are not shown.
- The page never refuses a run for its seal, and the commands do not check it.
- At most 200 rows of each list and 20 shown items of each receipt are drawn.

**Check the consent receipts** *(experimental)*. On a server started with
`nova serve --experimental --console-read`, a run that stored consent receipts has a **Verify receipts**
button under them. The server then does what `nova consent verify` does, and reads only:

- The result is **All N receipts intact**, with how many were withdrawn, or how many of the N are not
  intact, each named with its reason: the stored digest does not match the receipt, its turn is not in
  the conversation, or another receipt has the same id.
- **Intact** says those three things and nothing more. It does not say that the consent was freely
  given, informed, lawful or in force.
- When the server cuts a long list, the page does not give a total. It says how many defects it can
  see at least, or that the server found none.
- An answer the page cannot read, or one that contradicts itself, is shown as an error, not as a result.
- Without `--console-read` there is no button: the page says so, with the command to run in a terminal.
- The check reads the run with your token. When the server refuses, the page says so.

The check is offered also for a list of receipts that the page cannot draw.

#### Trust and liability

What `nova model chain show`, `nova trust-path show` and `nova insurance liability show` print,
from the run's `facets.model_provenance`, `facets.federation.trust_path` and
`facets.risk_transfer.liability_chain`:

- **Checkpoint chain**: the model id, then for each checkpoint its position, stage, id, digest and
  parents (or *none (root)*). A character that is not printable is written as its code, as the
  command writes it. A model id, a checkpoint id or an organisation that looks like a credential, or
  is a URL with a password, is replaced by *(not shown: looks like a credential)*; the command prints
  it as stored. Only common key shapes are looked for, so this is no replacement for redaction.
- **Trust path**, not verified: hop, from and to organisation, statement digest, anchor digest and
  maximum path length (`-` when none). No signature is checked.
- **Liability-attribution chain (evidence, not a fault finding)**: role, party, acted as, basis
  and contribution marker. Parties and sources are digests, never names. A marker records what a
  named source asserted, not that it is true. It is not a finding of fault or of coverage.

Each list prints the boundary line of its command, and what its command says when the record is
missing. The kind shows the number of checkpoints, hops and entries together; a model record with
no checkpoint counts as one.

**Each record is shown whole or not at all, as its command prints it.** One value that the record
shape refuses, anywhere in it, and nothing of that record is shown: an unknown field on a hop of
the trust path, a `recorded` or `disputed` marker with no basis, a key that reads as a finding
(for example `fault`), or an *acted as* that goes in a circle. The page does not say which value
it was; the command to copy does. The other two records are still shown.

What differs from the CLI:

- **The page checks nothing.** It walks no chain, computes no head, verifies no signature and
  attributes nothing. The command also says whether the checkpoint chain is intact, unbound,
  broken or absent; the page does not. A server started with `--console-read` can run
  `nova model chain verify` from the Commands tab (experimental). `nova trust-path verify` (with trust anchors
  that you pin) stays in the CLI. The page shows each command to copy.
- The values that only `nova model chain show --json` prints are not shown: flags, findings, the
  recorded and computed chain head, the fingerprint results and attestation references.
- `nova insurance liability show` can read a chain from a file (`--chain`) and store it
  (`--write`). The page shows only the chain stored in the run.
- The page never refuses a run for its seal, and the commands do not check it.
- At most 200 rows of each list and 20 parents of each checkpoint are drawn, long texts are cut at
  200 characters, and there is no `--json` output.

At 390 px each row stacks: the first column first, then the rest. Tests:
`tests/unit/media-provenance-record.test.tsx`, `tests/unit/run-records-frontier-safety.test.tsx`,
`tests/unit/run-records-embodied.test.tsx`, `tests/unit/run-records-science.test.tsx`,
`tests/unit/run-records-conversation.test.tsx`, `tests/unit/run-records-trust.test.tsx`,
`tests/e2e/dashboard-provenance-record.spec.ts` and `tests/e2e/dashboard-run-records.spec.ts`
(keyboard only, one read and no write, 1440 and 390 px).
---

## Retention preview *(experimental)*

The **Storage** tab has a **Retention** section for what `nova retention status`, `plan` and `explain`
print. **It removes nothing.** It needs a server started with `nova serve --experimental --console-read`;
without it the section says so and shows the commands to copy.

- **Preview retention.** Type the name of a registry. The page reads the status, then the dry run, and says
  how many capsules apply would act on and how many it holds back. When the server cuts a long list or a
  capsule cannot be read, the count reads *at least*. When nothing is shown as due but not everything could
  be read, the page says that, and does not say that there is no capsule.
  - **Retention bindings:** one row for each enabled binding: action, due now, how many of those apply
    would skip, held or in error, capture runs left out and the next due time.
  - **Plan (dry run):** one row for each capsule: what apply would do, the reason as a code, the lock time
    when there is one and the binding.
  - Warnings of the server stand above the tables: a legal-hold ledger that cannot be read, capsules whose
    data subjects are not known, keys that cannot be read, and stores a purge would not clear.
- **Explain.** Type a capsule id: the matching bindings with their due times, the active registry legal
  holds, the legal holds of retention bindings (*unknown* when they cannot be read), the storage lock and
  whether apply includes the capsule in its sweep.
- **Apply stays in a terminal.** `nova retention apply` destroys data. The page shows the command to copy
  and has no control that runs it.
- A read that is refused or fails, or an answer the page cannot read, is shown as that with a **Retry**
  button, never as "nothing is due". A cut list and capsules that could not be read are marked above the
  tables. Editing the registry clears the earlier answer.

What differs from the CLI: the server reads only its own capsule directory (no `--capsule-dir`, `--worm-db`
or `--action`), and there is no JSON output here. The Commands tab offers the raw result of the same reads.

## Cross-run comparison (v0.9)

**Works today** (shipped v0.9; see [ADR-0036](./decisions.md)) — the compare-selected flow below is live in the Runs tab.

The current diff workflow has six friction steps: find run A in the Runs tab, copy its `run_id`, navigate to the Diff tab, paste it, find run B, copy and paste its `run_id`. The v0.9 additions remove the copy-paste steps entirely.

**D2 — Two-click compare from RunsTab.** Select any two rows in the Runs tab (checkbox or Shift-click) and a "Compare" button appears in the toolbar. Clicking it navigates directly to the Diff tab with both `run_id` values pre-filled and the diff auto-triggered.

**D3 — Compare against… from CapsuleInspector.** A "Compare against…" dropdown inside the CapsuleInspector lets you pick a second run from a recency-sorted list, then jumps to the Diff tab pre-filled.

**D4 — Word-level LCS diff for model responses.** Model call response text is diffed at the word level using a Longest Common Subsequence algorithm, with insertions highlighted green and deletions struck through in red — making prompt-sensitivity changes legible at a glance.

**D5 — Mutation badge on tool call pairs.** When a matched tool call pair has different arguments or outputs, a ⚡ mutation badge appears on the pair header. Badge tooltip shows argument key(s) that changed.

### Aligned comparison and first divergence *(experimental)*

**Experimental** (implemented; the layout may change). After a two-run diff (the **Diff** button, a Runs-tab compare, or a `?run_a=…&run_b=…` link), the Diff tab shows an **Aligned comparison** panel above the structural diff. Everything in it comes from `GET /api/diff`, which runs the same diff engine as `nova diff`; the browser does not re-diff anything.

- **Approximate alignment** *(works today)*. When the engine reached its alignment work limit (long runs that differ; see [`nova diff`](cli-reference.md#nova-diff-capsule-a-capsule-b)), this panel and the structural diff below both say `Alignment approximate` and name the calls affected, and an N-run card adds `approximate` to its badge. Which calls are paired, and the counts, may then differ from an exact alignment. A comparison the server marks `complete: false` (for example an approximate one that lists no difference, or content that cannot be compared) is shown as **partial**, never as `no differences`.
- **Trace comparison is limited** *(works today)*. The **Trace comparison** section below is computed in the browser from the two runs' records. It compares span names, nesting and duration (more than 50 ms or 10% counts as retimed), not what a span contains. When it finds nothing it says the comparison was limited, and it counts `trace.jsonl` lines that could not be read. `GET /api/diff` does not compare trace spans, so this panel's `No differences` says that too.
- **Pairs in alignment order.** One table for model calls and one for tool calls. Each row is one aligned pair from the engine, numbered from 0, with its verdict in words: `Changed`, `Added in B` (only run B has the call), `Removed in B` (only run A has it), `Content not compared`, or `Unchanged`. Colour is never the only signal. **What differs** lists the engine's flags: `request`, `response`, `provider`, `params` (with the parameter names) for model calls; `arguments`, `result`, `status` (with both statuses) for tool calls, and `content` when the difference was found by comparing keyed content digests. The tables show record ids, tool names and statuses only, never a prompt, response, argument or result.
- **First divergence.** The panel names the earliest changed, added or removed call exactly as `nova diff` prints it (`Step N: model call changed (response)`), with each run's step and record id, and says how steps were counted: by `started_at` across model and tool calls, or per stream when a call has no `started_at`. The matching row is highlighted, marked `First divergence` and scrolled into view. **Go to first divergence** moves keyboard focus to that row (screen readers hear it as the current step).
- **When it cannot say.** If the server sends no first divergence (a `nova serve` older than this field), or sends one this view cannot read, the panel shows **Not derivable** instead. If the divergence names no unique record id, no row is highlighted. If the calls agree but the environment or outputs differ, it says so and points to the structural diff below. If the engine skipped malformed record lines, the comparison is marked **partial** and is never called identical.
- **Content that was not compared** *(works today)*. When a capsule keeps keyed digests in place of content and two digests cannot be compared (another installation's key, or no digest), the pair is not known to be equal. It reads `Content not compared` with the engine's reason (a pair that also changed stays `Changed` and names both), is never folded or hidden with the unchanged pairs, and has its own **Next pair not compared** button (↓/↑ move between such pairs from there). A notice states how many calls this affects, also when the runs differ elsewhere; the first divergence is then marked as the first one that could be established, or **Not derivable** when no call was found to differ. The structural diff carries the same notice, and N-run badges add `content not compared`.
- **To the run and the event** *(works today)*. Under the heading, **Run A** and **Run B** each link to that run and to its verification view. Each record id, in the tables and in the first-divergence panel, opens that event in the run's Events view (the `?run=…&event=…` link; no token). In the app it is a new history entry, so **Back** returns to the comparison, which is asked from the server again. An id that several pairs or records share, or that the loaded run does not hold, stays plain text. Only the selected row's two links are in the Tab order (the other rows' links are for the pointer), so a long table can still be passed with Tab.
- **Show only differences** hides unchanged pairs; the counts in each table caption stay complete.
- **Long traces** *(experimental)*. A run of 50 or more unchanged pairs in a row is not drawn as rows: one line says `Show 200 of N hidden unchanged pairs (#a to #b)` and each click opens the next 200. Changed, added and removed pairs are never folded into such a line. Each table draws at most 300 rows: a row above or below says how many are not drawn (and how many of them differ) with a button that draws them, the table declares its full row count, and **Next difference** and the arrow keys reach every loaded differing pair, moving the window to it. Caption counts, the verdict and the `partial` mark are the server's and do not depend on what is drawn. Measured in jsdom on a 5,000-pair stream with three differences: 5,001 table rows and about 3.1 s to render before, 6 rows and about 50 ms after; shaping 100,000 pairs takes about 50 ms. Those are jsdom figures. In Chromium against a mocked server, `tests/e2e/diff-scale.spec.ts` bounds what the page mounts for 10,000 model and tool calls (counts, never timings), and [Diff of two long runs](ops/dashboard-scale.md#diff-of-two-long-runs-measured-not-a-latency-gate) has one-off browser timings, including every pair changed and choosing runs on a 100,000-run store (issue #270).
- **Comparisons read in parts** *(experimental)*. The tab reads the first 2,000 pairs of model calls and of tool calls, and the first 2,000 of each kind of record of the two runs; most runs hold fewer, and then nothing below appears. For a longer pair a notice says `First 2,000 of 10,000 model calls shown.` and **Load more** reads the next 2,000. The server compares the two runs again for each part, so no part is read until you ask. The verdict, the counts and the first divergence are of the whole comparison from the start. **Next difference** stops at the last loaded difference, and the notice says how many differences are in calls that are not loaded; the panel also says when the first divergence is one of them. A call whose record is not loaded says so in place of its fields. **Trace comparison** needs every span: for a longer trace it says how many are loaded and offers **Load all spans and compare**. If a run changed between two parts, they are not put together and the tab asks you to compare again. With several runs, one **Load more** reads the next part of each long comparison, a call whose pair may be in an unread part reads `Not loaded`, a line under each table says how many differences are not in it yet, and the time order says when calls may be missing from it (of the baseline's records at most the first 10,000 of each kind are read). An older server that does not answer in parts sends everything, which is shown as before.
- **Step through differences.** **Next difference** and **Previous difference** move keyboard focus from one changed, added or removed pair to the next, model calls first and then tool calls, each in alignment order. This is list order, not time order: the time-ordered earliest change is the first divergence above, and after **Go to first divergence** the buttons continue from that row. Once focus is on a differing row, `↓`/`↑` (and `j`/`k`, unless single-key shortcuts are turned off) move between differences and `Home`/`End` go to the first and last. Each step is announced to screen readers (`Difference 2 of 4: Model calls pair #2 — Added in B.`). Differing rows stay out of the Tab order, so a long diff does not trap the Tab key; unchanged pairs are skipped, and **Show only differences** does not change which pairs you can reach.
- **Long runs in the structural diff** *(works today)*. A model-call or tool-call list of more than 200 pairs names the differing pairs only, 200 at a time with a **Show more** button, and says how many unchanged pairs it leaves out; a shorter list is shown in full. Measured sizes and their limits: [Diff of two long runs](ops/dashboard-scale.md#diff-of-two-long-runs-measured-not-a-latency-gate).
- **Fields of the selected pair.** The selected differing pair opens a field table beneath its row: the first divergence when a comparison loads, then whichever pair **Next difference**, **Previous difference**, the arrow keys or a click select. `Enter` on a differing row, or a click on it, opens or closes the table; **Hide fields** closes it and returns focus to the row. The table puts each run's recorded value side by side and marks every value that is not the same in both runs with the word `differs`. Model calls show the provider, requested and served model, operation, every recorded sampling parameter (a parameter recorded on one side only counts as different, as in the engine), the number of request messages and response choices, finish reasons, status, error type, token counts, duration, provider response id and artifact refs. Tool calls show the tool name, version, provider, transport, status, error type, the arguments and result digests, mutation flags, sizes, retries, cache hit and duration. The table never lists message, choice, argument or result content. When the server reports a `request`, `response`, `arguments` or `result` change, the panel says so, because that part of the change may be in content the table leaves out. The records come from the two runs the Diff tab already loaded (`GET /api/runs/{id}`, the same data as the run explorer's Event inspector), matched by record id. A run that could not be loaded, a pair with no record id, or an id shared by several records is reported as such. The view never picks a record by position. The server's verdict is unchanged: the `differs` marks compare only the values shown. When a record says it did not store content (a field withheld at OTLP ingest, a capture that kept no message content, or a tool call that holds only the digest of its arguments), the panel names the run and what it did not store.
- **Word differences** *(works today)*. **Show word differences**, under the field table, compares the two records' stored text and marks what only one side has (run A struck through, run B underlined, each also named for screen readers): the request messages and response choices of a model call, or the arguments and result of a tool call. Messages and choices are paired by position, structured values are compared as indented JSON with sorted keys, and long unchanged stretches are shortened with the number of characters left out. A record that says it did not store content (withheld at ingest, or a capture that kept none) is not compared, and nothing is filled in; a value one record does not hold is said, not shown as added or removed. The limits are 100,000 characters per text, 4,000,000 token comparisons per pair (words and the spaces between them both count, so about 1,000 differing words on each side) and 50 differing parts; past one, the panel says so and the records below remain. This view changes no verdict: the server's stays the comparison's.
- **Records as readable JSON.** Below the table, **Show run A record as stored** and **Show run B record as stored** open each record as indented JSON. Content renders only after you open a record. String values over 200 characters are shortened (`… (N more characters)`), the text is capped at 20,000 characters, and a note says when either happened. The JSON block is a named, focusable region, so it can be scrolled from the keyboard. **Copy run A/B record JSON** copies the record as stored, in full and unshortened, and announces the result (or says how to copy by hand when the clipboard is unavailable).
- **First divergence announced.** When a comparison loads, screen readers hear where the runs first diverge (`First divergence is at step 1, a model call changed (response).`). **Go to first divergence** announces the pair it moves to.
- **Swap.** The **Swap** button beside **Diff** exchanges run A and run B. If a comparison is on screen it is fetched again the other way round, so B→A results are never shown under A→B labels.
- **N-run cards say what the server found.** With three to five runs, each card's badge comes from the same server verdict as this panel: `N differences`, `no differences` (only when the comparison was complete and found nothing), or `partial` (the engine skipped malformed record lines, the case where `nova diff --assert-no-regressions` exits 2). A card never says "identical". An open card also gives that pair's first divergence in `nova diff`'s words, `none in model or tool calls`, or `not derivable`, and says when an earlier call may differ in content that could not be compared.
- **Three to five runs side by side** *(works today)*. Above the cards, one table has a row for each call of the baseline (the first run) and a column for each other run: `Unchanged`, `Changed` with what changed, `Not in this run`, `Content not compared`, or `Not listed` when that run's comparison has no pair for the call. Each column gives that run's own first divergence from the baseline, linked to the two events, and a row counts the calls only that run has. Calls are lined up across runs by the baseline's record id, never by position; calls that no record id names are left out and counted under the table. A column whose comparison has not arrived or failed reads `comparing…` or `no comparison`, never a verdict. **Only rows that differ** hides the rest, and each stream draws 300 rows until you ask for more. **Open pair** shows that run against the baseline in the two-run view above, with its fields and records. With more than five runs there is no table, only the cards.
- **Calls in time order** *(experimental)*. The tables list model calls and tool calls separately. **Show calls in time order**, below the two-run tables and below the table of three to five runs, lists the baseline's (run A's) calls of both kinds by their recorded `started_at`, with the time after the first call, each run's verdict beside each call, and a line per run saying at which row it first diverges. Only the baseline's calls are placed: the clocks of two runs are not compared, so calls only another run has are counted, not placed. When a baseline call has no start time, no order is shown. It draws 300 rows at a time, and can list only the calls that differ. For three to five runs the baseline's records are loaded when it is opened.
- **Refused or missing runs** *(works today)*. When the server refuses the comparison (HTTP 401 or 403) the Diff tab shows `Access refused (<server reason>)` and no aligned panel, diff or verdict; a 404 says a run in the pair was not found; a run list that cannot be loaded is reported with a **Retry** button instead of leaving the run picker empty. N-run cards word a refused pair the same way.
- **Very long runs** *(works today)*. A local server (loopback bind, no OIDC, no listed host, no reverse proxy) has no comparison limit unless you set one. A shared server by default compares at most 100,000 model-call and tool-call records, in at most 60,000,000 bytes of record files, per pair of runs. It also limits how many values it parses, how deeply they nest and how large `capsule.yaml` and `env.lock` may be. Above any of these the Diff tab shows the server's message, which names the limit and the `nova diff` command; no panel, diff or verdict is shown. Comparing long agent runs on a shared server needs the byte limit raised (`nova serve --max-diff-bytes`, and `--max-diff-calls` for very many records) **and server memory sized for it**; `nova diff` on the command line is not held to these (only to the [per-stream record limit](cli-reference.md#environment-variables)) ([details](api-reference.md#long-runs-paging-and-the-comparison-limits)). The tab asks for the two runs' records only after the comparison is answered, one run at a time and once per run (each further part of a long run on request), and a swap reuses them. A shared server holds each run's records to the same limits; if it refuses them, the comparison is shown with the server's message in place of the views that need the records. The Runs tab shows the same message for such a run.
- **Copy command** copies the equivalent `nova diff <run-a> <run-b>` (refs shell-quoted when needed). `nova diff` accepts a run id and looks it up in the default capsule store (`NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`). If `nova serve` reads another capsule directory, set that variable or pass the two capsule paths. Add `--output-format json` to get the report this panel reads.

**Experimental (implemented; in the bundled dashboard since v0.113.0):** the Diff tab keeps run A and run B in the page URL as `?run_a=…&run_b=…` (run ids only, never a token). Picking a suggested pair or swapping is a history entry, so browser Back and Forward return to the earlier pair and drop the comparison of the other one; typing in a field updates the URL without adding history entries. A comparison of three or more runs is `?run_ids=a,b,c` (baseline first, run ids only). **Open pair**, **← 2-run mode** and the **Diff** button replace it with the pair as a history entry, so **Back** returns to the runs, which are compared again. An id with a path separator, a control character or over 200 characters is ignored. Not yet in the dashboard (**future design**, no target version): an aligned table and time order for more than five runs.

**Works today (since v0.114.0): no kept copy of run content.** Leaving the Diff tab and coming back runs the last two-run comparison again. The browser's `sessionStorage` holds its two run ids and nothing else (no report and no record), so a run that has since been refused or deleted is reported as such and is not shown from a copy. Anything else in the stored entry is dropped when the dashboard starts. The **Trace comparison** block belongs to the report on screen: typing or picking another run removes it. N-run cards keep naming the baseline they were computed against when the run A field is edited afterwards.

---

## Infrastructure tab (v0.12.6)

The **Infra** sidebar entry (under the Platform group) has one card per component: what it does, its
maturity and the CLI commands for it.

| Card | Maturity | A CLI command |
|---|---|---|
| Run Capsule + Capture | works today (runners and proxies experimental) | `nova capture <command>` |
| Parent / Child Capsules | experimental | `nova run show <parent-capsule-dir> --with-children` |
| NovaSeal Cryptographic Core | experimental | `nova verify <capsule>` |
| Metadata DB (Postgres) | experimental | `nova db migrate-to-postgres` |
| Lineage at Scale | experimental | `nova lineage provenance <ref>` |
| Server Mode | experimental | `nova server start` |
| Policy + Approval Gates | works today (WORM adapters experimental) | `nova policy test` |
| Standard Eval Suites | works today (only the smoke suite runs as installed) | `nova eval run` |
| Collector, Docker Runner, Object Capsule Store | experimental | `nova storage inspect` (object store) |

Each badge says what the dashboard offers for a card, not how mature the component is: **dashboard UI**
(green), **partial UI** (amber) or **CLI only** (neutral text with a border).

The **Collector** card's own detail list separates what ships from what does not:
`novafabric-hpc-hub` is listed under **Future design — not implemented**, because the binary is a
stub that exits `1` (see `ROADMAP.md`), and the 100K events/sec / p99 < 200 ms figures are labelled a
design target, not a measured result. When the server has no collector-status route, the card says
"Collector status is not reported by this server" instead of checking forever. Any other
failed read (a server error, a network failure) is reported as a failed check; after a good check,
the card keeps the last status and says it is from the last successful check.

A health file is only what the collector last wrote. When its write time, or its
`last_heartbeat`, is more than 120 seconds old, the Infrastructure card and the Storage tab say
**Stale** with the age of the last update instead of **Detected**. They say **Unknown** when the
age cannot be told: `last_heartbeat` is present but is not an ISO-8601 time with a zone, or a time
is more than 5 seconds in the future. If the collector's metrics
endpoint answers, its live values are shown instead of the old file. A value the collector did not
report is shown as not available, never as `0`. The count from the metrics endpoint is shown as
**Events processed (total)**; **Events/sec** is filled only by a health file that reports a rate.

---

## Eval trend chart (v0.9)

**Works today** (shipped v0.9; see [ADR-0038](./decisions.md)) — the sparkline + history panel below are live in the Registry tab.

**Per-asset eval sparkline.** Every row in the Registry tab gains an 8×32px inline SVG bar chart showing the last 10 eval results for that asset — green bars for pass, red bars with a cross for fail. The sparkline is lazy-loaded via `IntersectionObserver` so it does not block initial table render.

**Eval history panel.** Clicking the "EVAL" button for an asset opens an expanded history panel (above the trigger form) showing the last 20 eval results in a table: suite name, score, pass/fail, and relative timestamp (e.g. "3 days ago"). The panel is fetched on demand and cached for the session.

**v0.12.8 display fixes:**
- **Null score** — suites that produce only a pass/fail signal (no numeric score) store `{"score": null}`. Previously rendered as `0.00`; now renders as a muted `—` so it is not confused with a zero-score failure.
- **Empty suite name** — if `suite_name` is blank or absent in the database, the eval row shows italic `(unknown suite)` instead of empty whitespace.

---

## UX conveniences (v0.7)

- **Theme toggle** in the header — light / dark / system. Persisted in `localStorage`. An inline `<script>` runs before hydration to prevent flash.
- **Link sign-in.** Click the link `nova serve` prints; the SPA strips its single-use ticket from the visible URL and exchanges it for a session cookie. No token is stored in the browser.
- **Auto-bounce on 401.** When a request returns 401, the dashboard asks `GET /api/version` with the same credential. Only if that is refused too (e.g. server restart, token rotation), or the server has no such route, does it clear the stored connection and show the connect screen. Otherwise the one request fails with HTTP 401 and you stay signed in.
- **Confirm dialogs for every mutation.** Each shows a one-line description, the action's arguments where editable (e.g. promote target dropdown), the equivalent CLI command (or says that there is none), and the audit-log notice.
- **Toast notifications** for success and failure of mutations — visible bottom-right for ~4.5 seconds; hovering or focusing a toast keeps it on screen, and clicking it dismisses it.
- **Auto-refresh on the runs tab.** Opt-in 5-second polling; off by default.

---

## Accessibility and keyboard use *(experimental — #280)*

The dashboard is built **towards** WCAG 2.2 level AA. It has **not** been audited against it or
certified, and nothing here is a conformance claim. This section says what works today, how it
is checked, and what is still missing.

### Keyboard shortcuts *(works today)*

| Keys | Where | Does |
|---|---|---|
| `Tab` / `Shift+Tab` | everywhere | Move between controls. The first `Tab` on a page reaches **Skip to main content**. |
| `Ctrl+K` / `⌘K` | everywhere, also inside fields; not while another dialog is open (the `?` overlay does not count) | Open or close the command palette |
| `↑` / `↓`, `Enter`, `Esc` | command palette | Move the highlighted entry, run it, close the palette |
| `?` | outside fields | Open or close the keyboard-shortcut reference |
| `g` then a key | outside fields | Go to a view (`g h` Home, `g r` Runs, `g c` Compliance, …; the full list is in the `?` overlay) |
| `r` | outside fields | Refresh the current view |
| `j` / `k` | Runs view | Move the run selection down / up |
| `↑` / `↓`, `j` / `k`, `Home` / `End` | a run's Events list | Move between events; the keys stay in the list |
| `Esc` | dialogs, Runs view | Close the innermost dialog (focus goes back to the control that opened it); with no dialog open, clear the run selection (focus goes back to that run's row, or to the main region when the row is not shown) |
| `Enter` / `Space` | Audit rows, Evidence run IDs | Open the row's detail |

Single-key shortcuts (`g …`, `r`, `?`, `j`/`k`) never fire while you type in a field, while a
modifier key is held, or while a dialog is open (inside the `?` overlay only `?` and `Esc` act,
and both close it). **Turn them off** under **Appearance › Keyboard › Single-key shortcuts** if you use
speech input or tend to trigger them by accident (WCAG 2.1.4). The setting is stored per browser
in `localStorage` (`novafabric.single-key-shortcuts`). `Ctrl+K`/`⌘K`, `Tab`, arrows and `Esc`
keep working either way.

### Screen-reader notes *(works today; not yet verified with a screen reader, see gaps)*

- **Landmarks and headings.** The sidebar is a `complementary` region ("Dashboard navigation")
  holding the `navigation` landmark; the current view is in `main`. The page has one `h1`, the
  name of the current view (the bar above the content); each view titles its content with an
  `h2`, and dialogs carry their own heading.
- **Navigation is announced.** After the page has loaded, changing view by any route (sidebar,
  `g` shortcut, command palette) is announced politely as "*<View>* view". Focus stays where it was (on the sidebar button
  you activated, for instance); use the skip link to jump to the content. **Compare selected** in Runs
  is the exception: its button leaves with the Runs view, so focus moves to the main region, where
  the Diff view opens (the next `Tab` reaches its first control).
- **Command palette.** The search field is a combobox over a listbox of commands. The highlighted
  entry is announced as you press `↑`/`↓` (for a `nova` command: its name, its place, what it does and,
  when it is CLI only, why), and the number of results ("12 results", "No matches.") is a polite live
  region. Results that arrive late do not move the highlight to another entry. Focus stays inside the
  palette and returns to where you were when it closes.
- **Dialogs** (confirmations, keyboard reference) are named by their title, take focus when they
  open, keep `Tab` inside, and give focus back on close. Confirmations are built on Radix Dialog;
  where one says in a sentence what the action does, a screen reader hears it after the title.
- **Toasts** are a polite live region. Each is spoken with its tone in words ("Error: …",
  "Success: …"). Hovering or focusing a toast stops the auto-dismiss.
- **Verification verdicts are spoken, not only coloured.** In the Evidence list the manifest
  column reads "Manifest hash matches" / "Manifest hash mismatch", and each badge reads
  *passed*, *failed* or *not established* after its label. An **untrusted** signer ("signer
  untrusted … failed") is distinct from an **unanchored** one ("signer unanchored … not
  established"), which only means no trust list pins the key. After **Verify**, the result is
  announced and focus returns to that bundle's row.
- **Form fields** in every view have an accessible name; a unit test (`form-control-names`) scans
  every tab for unnamed inputs, selects and text areas.
- **Status marks have a shape and a name.** The small mark beside a run in the run list, beside
  an event in a run's **Events** list, in the event detail heading, on a waterfall row, on a
  lineage node and in the *Compare to…* run picker is a check (success), a cross (failure), three
  dots (pending) or an open ring (unknown), not a dot that differs only in colour. It is
  announced as "Status: *failure*" (or *success*, *unknown*, …) unless the text beside it
  already says so (WCAG 1.1.1, 1.4.1).
- **Other states that were colour only now have words or a mark.** The Registry list writes each
  asset's recorded status (*staging*, *archived*, …) under its name; a failed run is crossed out
  in the eval trend and reads *fail* in the eval history; an eval run's metrics read *passed* or
  *failed*, and a significant change in an eval comparison reads *significant*; an old entry under
  **Resume Last Session** reads *may be stale*.
- **Chart series differ by more than colour.** On the Analytics, Reports and Dashboards charts the
  first series is solid; each further line has its own dash and point shape, each further bar its
  own hatch, and the legend shows the same mark. Exported SVG and PNG images keep them.
- **A selected control has a bar and says that it is selected.** The chosen filter, view, time range,
  file, report, asset, version or run carries a bar on its bottom edge, the same one in every view
  and in the sidebar, and a screen reader hears it as pressed, selected or current (WCAG 1.4.1, 4.1.2). The bar is
  drawn from that announced state, takes the text colour, moves nothing, and stays in
  forced-colours mode, where it takes the system's highlight colour. The buttons that open
  **Compare against…** and the Lineage query panel say whether the panel is open. Not covered: the
  live topology viewer, a separate package.
- **Names start with the visible text** (WCAG 2.5.3), so speech-input users can say what they
  see: the replay workspace's start button reads "Run in dashboard: *mode* (asks for
  confirmation)" or "… (not permitted)", and the triage panel's claimed-run link reads "Open
  in the Run Explorer (not verified): Run *run id*".
- **Long operations say that they started and how they ended.** Exports, report and proof
  generation, comparisons, validations, scans, policy checks, lineage queries, imports and
  exports, reindexing and migration announce "*<operation>*: in progress." and then either
  "*<operation>*: finished." or the verdict: for example ALLOW or DENY, a gate that passed or
  failed, a secret scan that failed, or an erasure that was deferred or is partial. A capsule,
  Merkle log, Sigstore bundle, seal proposal or audit report is also said to be only partly
  checked when it is. An answer that reports failure is not announced as finished. A failed
  request is spoken by its error box or notification.
  Releasing a hold, revoking a token, reading records, refreshing eval suites and the risk,
  energy, ledger, safety-case and storage checks say how they ended too. The safety case says how
  many claims are unsupported, contested or unknown, and a lineage import how many folders it
  did not import. A report download says when it started. Confirmation dialogs,
  recording an approval, registering a suggested asset and bulk promotion announce the start,
  and the notification says how they ended.
  A button that shows a spinner and keeps its label says "*label*: in progress." when pressed.
  **Load more** then says how much is shown ("Showing 100 of ~250."), and **Retry** whether
  what it read was loaded or failed again. The Audit tab's **Load more** does not announce it yet.
  A busy button that shows only dots keeps its label as its name. Views that read again by
  themselves announce nothing on each read.
- **Triage panel loads are announced.** One polite status region in **Linked runs** says
  "Loading 2 linked runs…" and then "Loaded 1 of 2 linked runs; 1 could not be loaded." The
  per-run lines are not live regions of their own, so nothing is spoken twice.
- **Copy buttons announce the result.** The small copy buttons used across the views (CLI
  commands, ids, JSON documents) say "Copied to the clipboard." through a polite live region,
  or "Clipboard unavailable. Select the text and copy it manually." when the browser refuses
  or has no Clipboard API (the button then reads **Copy manually**). The message belongs to
  the text that was copied and goes away when that text changes; copying the same text again
  is announced again; the button keeps its name.
- **Lineage controls say why they are disabled.** **Calls** (no run in scope) and **Graph** (at
  the call level) carry the reason as their accessible description, not only as a hover
  tooltip. The lineage **overview** drawing is one image whose name lists the node kinds and
  relationship count and points to the **Show …** buttons and the **Table** view, which hold the
  same information; its nodes are no longer `Tab` stops that do nothing (a mouse click on a node
  still picks the kind).

### Motion and colour *(works today)*

- With the operating-system **reduce motion** setting on, CSS transitions and animations collapse
  to ~0 ms and the Lineage graph's zoom-to-fit jumps instead of panning.
- Text tokens measured against the page, raised and sunken backgrounds (WCAG contrast formula):
  dark theme ≥ 5.5:1 for the faintest text, light theme ≥ 5.7:1. Tinted status badges
  and accent chips are measured too; see the token table below.

### Appearance: theme, accent and density *(works today)*

**Appearance**, at the bottom of the sidebar, sets the theme (light, dark or as the system), the accent
colour, the density and the single-key shortcuts. The choice is kept in this browser.

The default accent is **indigo**. It marks where you are and what you can press: the selected tab, links,
main buttons and the focus ring. To choose another, open **Appearance** and pick a colour under
**Accent**: Indigo, Green, Violet, Cyan, Amber or Rose. Green was the default before; a browser that has
it saved keeps it. The panel saves all its settings together, so a browser where only the theme or the
density was changed has green saved too: pick **Indigo** there to get the new default.

**Green means that a check passed** or an action succeeded. It is not used for "selected" or for a
button, so with the default accent a green mark is a result. With the green accent the two look alike again; the word next to a
result says which it is. A level or a category (a capture level, the kind of an event, a chart series)
has no green either. Some low risk levels still do: *Minimal
Risk* and *Low* in the risk panels.

### Colour tokens and measured contrast *(works today)*

The colour tokens live in `ui/dashboard/src/styles/tokens.css`. The dashboard ships two themes,
**dark** (default) and **light** (manual, or the system setting), each with six accent presets in
the Appearance panel (indigo is the default);
there is no high-contrast theme to choose, but the console follows the system's *increase contrast*
setting *(experimental)*, and has a little `forced-colors` styling (see *Forced colors* below). With
`prefers-contrast: more`, secondary text moves toward the body text (at least 7:1 on every
background) and panel and table dividers become visible edges (at least 3:1), in both themes and
all six accents. The values are checked by the unit test; how the screens look with it has not been
reviewed in a browser. A unit test
(`tests/unit/design-token-contrast.test.ts`) parses that file and checks every pairing listed in
its table (the rows below) in both themes and all six accents: **4.5:1** for text (WCAG 2.x SC 1.4.3) and **3:1** for focus
indicators, form-field borders and lineage edge strokes (SC 1.4.11). A token that is in no pairing and not on the
test's explicit not-gated list fails the test, so a new token has to be classified.

Ratios are the **lowest** over the page, raised and sunken backgrounds (and over the six accents
where the token depends on the accent). Translucent tints are composited over the surface they
sit on: status tints over all three backgrounds, the accent and faint tints over the raised one.

| Token | Role | Dark | Light |
|---|---|---|---|
| `--color-text` | body text | 15.14 | 16.55 |
| `--color-text-muted` | secondary text | 8.00 | 7.89 |
| `--color-text-faint` | labels, captions, placeholders | 5.53 | 5.78 |
| `--color-text-faint` on `--color-faint-tint` | faint chip | 4.79 | 5.41 |
| `--color-accent` | links and accent text | 6.32 | 5.67 |
| `--color-accent` | focus ring and focused-field border (needs 3:1) | 6.32 | 5.67 |
| `--color-accent` on `--color-accent-tint` | accent badge | 5.57 | 5.41 |
| `--color-accent` on a 15 % accent mix | selected filter or view (all three backgrounds) | 5.15 | 4.55 |
| `--color-accent-on-tint` on a 20 % accent mix | hovered accent button (all three backgrounds) | 4.72 | 4.55 |
| `--color-text-muted` on a 14 % accent mix | quiet text in a selected row (all three backgrounds) | 5.73 | 6.27 |
| `--color-accent-fg` on `--color-accent` / `-hover` | button label | 6.63 | 6.29 |
| `--color-on-status` on a solid status fill | danger-button and hovered destructive-action label | 10.24 | 6.87 |
| `--color-text` on `--color-accent-tint-strong` | highlighted text | 9.59 | 13.49 |
| `--color-status-success` | success text / on its tint / on a 20 % badge mix | 14.70 / 11.79 / 8.73 | 6.21 / 5.37 / 4.61 |
| `--color-status-failure` | failure text / on its tint / on a 20 % badge mix | 9.76 / 8.24 / 6.56 | 6.45 / 5.48 / 4.62 |
| `--color-status-pending` | pending text / on its tint / on a 20 % badge mix | 14.30 / 11.50 / 8.56 | 6.20 / 5.38 / 4.62 |
| `--color-status-warning` | warning (medium risk, contested); same value as pending | as pending | as pending |
| `--color-edge-*` (14 tokens) | lineage edge strokes (needs 3:1) | 7.80 | 4.64 |
| `--color-border-control` | resting border of text inputs, selects and textareas (needs 3:1; against the field fill and the surfaces a field sits on) | 3.58 | 3.73 |
| `--color-border` | panel, card, table and divider edges (decorative, **not gated**) | 1.15–1.24 | 1.28–1.42 |
| `--color-border-strong` | dividers, hover outlines (**not gated**) | 1.32–1.43 | 1.86–2.06 |

Accent text sits on tints of its own colour, up to 20 % on a hovered button. In the light theme
that was below 4.5:1 for four of the five accents offered at that time, so they were darkened in HSL lightness only: green
`#2f6a14` → `#2e6714` (4.44 → 4.60:1 on the 20 % mix), cyan `#0d7490` → `#0b637b` (3.69 → 4.55:1),
amber `#8a5a00` → `#7e5200` (4.05 → 4.57:1), rose `#b02060` → `#a71e5b` (4.24 → 4.55:1). Violet needed no
change. In the dark theme, faint text on a selected row's accent tint was 3.95–4.43:1; inside such a row it now
takes the muted colour (`QUIET_TEXT_ON_TINT` in `ui/dashboard/src/lib/quietText.ts`).

Agent names in the trace views have one palette for both themes. As text it was as low as 3.40:1 in
the dark theme and 1.63:1 in the light one; names and initials now mix that colour toward the body
text (at least 6.32:1 and 4.69:1), while dots and borders keep it. The waterfall's model and tool bars
use `--color-edge-attested-by` and `--color-edge-contains` (at least 3:1 at the 75 % opacity they are
drawn with), and the p95 line on the Analytics tab is mixed the same way. The same test measures all three.

The live topology viewer has its own fixed colours. The selected view button, the pause button and the
labels of mid-size clusters in the treemap were white on `#3b82f6` (3.68:1) and are now on `#2563eb` (5.17:1);
the error text, the time under the slider and the *LIVE* button when paused were 3.31–4.04:1 and are now at
least 6.18:1. A test in the viewer's package
(`test/topology/hardcoded-colours.test.ts`) counts its hard-coded colours per file so that they cannot
grow; none measures their contrast yet.

20 % is the strongest status-colour background the test allows under status text on a plain
background. A badge inside a box that is itself tinted uses less, because the two tints add up: 12 % in an
8 % box (the notice on the Capture tab, the Sigstore result) and 15 % in a 5 % row (replay comparison). To meet
4.5:1 on those badges, three light-theme status colours were darkened in HSL lightness only (same
hue and saturation): success `#1f7a2c` → `#1a6825` (on a 20 % badge over the sunken background
3.73 → 4.61:1), failure `#b6262c` → `#a82329` (4.15 → 4.62:1), pending `#7a5900` → `#755500`
(4.37 → 4.62:1). The dark theme needed no change. `--color-status-warning` was referenced by
the compliance, MCP-scan and Accountability Spine panels but never declared, so those labels
lost their colour (text inherited the surrounding colour, tinted backgrounds were transparent);
it is now declared as the pending amber. The Admin confirm dialog's danger button and the hovered
**revoke** and **release** actions (Tokens, Roles, Legal holds) printed white on the solid failure
fill, 1.93:1 on the dark theme's red; they and the hovered **place hold** button now use
`--color-on-status` (dark text in the dark theme, white in the light theme), and the Admin and
Tokens accent buttons use `--color-accent-fg` instead of white
(1.28–2.06:1 on the dark accents before). The Admin confirm dialog has since become the
dashboard's shared one, whose danger button is outlined instead of filled.

Form fields have their own edge token. A field's resting border is the boundary that identifies
the control, so SC 1.4.11 applies to it; it used `--color-border` (1.15–1.42:1) until it got
`--color-border-control` (`#6b6b75` dark, `#7c7c85` light: at least 3.58:1 and 3.73:1). Every
text input, select and textarea takes it through one constant, `FIELD_EDGE` in
`ui/dashboard/src/lib/fieldClass.ts` (the `Input`, `Select` and `Textarea` primitives use its
colour part, `FIELD_BORDER_COLOR`, next to their invalid state); focus still turns the edge to the
accent. Panels, cards, table rules and dividers keep `--color-border` and `--color-border-strong`,
which stay below 3:1: they are decoration, which SC 1.4.11 does not cover. Checkboxes and radio
buttons keep the browser's own rendering. One text field is a deliberate exception: the command
palette's search box (**Ctrl/⌘ K**) has no resting edge of its own. It fills the top of the modal
palette, which identifies it together with its placeholder and focus outline, and the rule under it
(`--color-border`, about 1.2:1) is a divider between the box and the result list, not the
field's edge. Warnings use `--color-status-warning` everywhere; the
Cost tab's *unpriced calls* notice used an undeclared `--color-warning` with a hard-coded
fallback colour and now uses it too.

### State names and the indigo accent *(works today)*

Each state that a screen can say about its data has one name and one token, `--color-state-<name>`.
The token follows the theme. Several states share a colour, so the word is always written as well.

| Name | Means | Colour of | Dark | Light |
|---|---|---|---|---|
| `loading` | the answer has not arrived | `--color-text-muted` | 8.00 / 6.64 | 7.89 / 6.56 |
| `empty` | the answer arrived and holds nothing | `--color-text-muted` | 8.00 / 6.64 | 7.89 / 6.56 |
| `error` | the read or the action failed | `--color-status-failure` | 9.76 / 7.90 | 6.45 / 5.30 |
| `denied` | the server refused it | `--color-status-failure` | 9.76 / 7.90 | 6.45 / 5.30 |
| `partial` | only a part is shown or was checked | `--color-status-pending` | 14.30 / 10.89 | 6.20 / 5.22 |
| `stale` | it was read earlier and could not be refreshed | `--color-status-pending` | 14.30 / 10.89 | 6.20 / 5.22 |
| `not-verified` | no check has given a result | `--color-status-pending` | 14.30 / 10.89 | 6.20 / 5.22 |
| `captured` | recorded in the capsule | `--color-text` | 15.14 / 11.41 | 16.55 / 12.92 |
| `derived` | computed from what was recorded | `--color-text-muted` | 8.00 / 6.64 | 7.89 / 6.56 |
| `unknown` | cannot be told; not zero and not a failure | `--color-text-faint` | 5.53 / 4.79 | 5.78 / 4.91 |
| `proven` | a check ran and passed | `--color-status-success` | 14.70 / 11.15 | 6.21 / 5.21 |

The two numbers are the lowest contrast on the three backgrounds, and on a 12 % mix of the state's own
colour over them. The contrast test also fails when a state other than `proven` takes the colour of a
passed check.

The shared empty, loading and failed-read states, the *partial UI* badges of the Infra tab and the
*derived* tags of the event inspector take their colour from these names. Elsewhere a view writes the
same colour through the token in the third column.

Indigo is `#818cf8` in the dark theme and `#4f46e5` in the light one. Lowest contrast, dark / light:
accent text 6.32 / 5.67, button label 6.63 / 6.29, accent text on a 20 % accent mix 4.72 / 5.30. The
last light value is for `--color-accent-on-tint` (`#4338ca`); the light accent itself reaches only 4.22
there, so text on a mix above 15 % uses that token, and a test refuses the plain accent. In every other
preset the token equals the accent. The same test fails when the default accent and
`--color-status-success` have the same value in any theme.

The series of the dashboard charts use six of the lineage edge colours. They leave out the accent,
which the user can change, and the edge colours that equal the green of a passed check or the pending
amber in the dark theme.

### Token adoption guard *(works today; issue #267, second slice)*

`ui/dashboard/src/styles/tokens.css` is the one place colour and type size are defined. A unit
test (`tests/unit/design-token-adoption.test.ts`) reads it and the component sources, with no
browser, and fails when a component hardcodes a value the tokens define:

- **Hex colours.** A hex literal equal to any colour-token value (any theme or accent) is allowed
  only where the test lists it as a reviewed exception with its reason: the accent swatches in the
  Appearance panel (a second test keeps them equal to the accent presets in `tokens.css`), the
  sidebar's inline brand mark, the two `theme-color` meta tags, and the chart-export background
  fallback. Every other hex literal (chart and graph palettes that no token covers) is counted per
  file and may not grow. The tables only get shorter: a file that is migrated must lower its entry.
- **Other hard-coded colours.** Classes of Tailwind's own palette (`bg-teal-500`, `bg-black/40`), colour
  functions such as `rgb()` and `hsl()`, and short hex are counted per file in the same way.
- **Undeclared tokens.** A `var(--color-…)` that `tokens.css` does not declare fails the test: it
  paints nothing, as the background of the Lineage tab's *Show* list did.
- **Type floor.** `--text-2xs` (10 px) is the smallest size. A `text-[Npx]` class or an SVG/style
  `fontSize` below it is counted per file and may not grow; use `text-2xs`.

The cache badge on a model call (Thread view and the call inspector) used a fixed emerald that no
token defines, `#10b981`, on a 15 % tint of itself; it now uses `--color-status-success` on
`--color-success-tint`, which the contrast test measures in both themes, and the Thread badge's
9 px text is `text-2xs`. The badge still says `cached` or `no cache` in words.

**Not done (planned).** The guard does not yet cover spacing or radius tokens, `text-[10px]`
written instead of `text-2xs` (902 places), 11 px text (no token), or the 92 existing sub-10 px
classes and 12 SVG font sizes listed in the test's baseline; those migrations change layout and
need the visual baselines on a browser VM first. Density and the screenshot matrix of the issue are
**planned**. Every shared component in every state is on a
[page of the development server](developer-guide.md#component-gallery) (works today); it is not part of
the dashboard that `nova serve` serves.

### How this is checked

- **Unit tests** (vitest, run in CI): `tests/unit/a11y-keyboard-and-announcements.test.tsx`
  (shortcut guard, focus trap, palette semantics, toasts, Evidence verdict text),
  `tests/unit/form-control-names.test.ts`, `tests/unit/a11y-new-views.test.tsx` (status marks,
  label-in-name in the replay workspace and triage panel, triage load announcements) and
  `tests/unit/lineage-overview-graph-a11y.test.tsx` (overview text alternative, no dead tab
  stops); `tests/unit/lineage-explorer.test.tsx` covers the disabled-control descriptions and
  `tests/unit/copy-button-announce.test.tsx` the copy-button announcements;
  `tests/unit/states-not-by-colour.test.tsx` fails when two states of a mark differ only in colour;
  `tests/unit/selected-state.test.ts` fails when a control takes a selected look and has no state
  that says so (it reads the source, so a class passed in from another file is not seen);
  `tests/unit/design-token-contrast.test.ts` computes the contrast of every colour-token pairing
  listed in its table,
  and `tests/unit/design-token-adoption.test.ts` fails when a component hardcodes a colour,
  uses an undeclared colour token or sets a font size below the type floor that the tokens define
  (see *Token adoption guard*).
- **Playwright + axe** (`npm run test:a11y` in `ui/dashboard/`): `tests/e2e/a11y.spec.ts` covers
  the showcase pages; `tests/e2e/dashboard-a11y.spec.ts` covers the authenticated `/dashboard`
  route against fixture data (seven views, palette, keyboard reference, skip link, shortcut
  toggle, reduced motion). Both run in CI as part of the `browser-gates` job of `ci.yml`
  (serious and critical axe findings fail it), as does every other spec under `tests/e2e/` and
  the live smoke in `tests/live/` (see *Real-browser budgets* under Performance budgets below).
- **Size and theme matrix** *(experimental, written for CI; not yet run)*: the same seven views are
  checked by axe at widths 390, 768, 1024 and 1440 px, each in the light and the dark theme (eight
  tests, one API mock per cell). This is "checked by axe at these sizes", not a conformance claim.
  Not covered by this matrix: manual screen-reader output (above).
- **Reflow at 200 % and 400 % zoom widths** *(experimental, written for CI; run locally once)*:
  `tests/e2e/dashboard-reflow.spec.ts` loads the same seven views in a 640 x 400 and a 320 x 256 CSS
  viewport (a 1280 x 800 window at 200 % and 400 % zoom), fails when the page itself scrolls
  sideways (a table or code block scrolling inside its own container is allowed) and runs axe
  (serious/critical). It also checks that the skip link, the single `h1` and the `main` landmark
  stay reachable. It resizes the viewport; it does not drive the browser's zoom control, so it is
  not a manual zoom review. It found one defect, now fixed: in a short viewport the **Runs** filter
  controls filled the whole list pane, the run list got no height and rendered no rows. The list
  now keeps a minimum height and the pane scrolls.
- **Forced colors (Windows High Contrast)** *(experimental)*: a `forced-colors: active` block in
  `src/styles/global.css` keeps the focus ring, control borders and status pills visible with
  system colors, and gives the label of a filled button or badge the system's text colour;
  outlines are never removed. A Playwright test emulates forced colors and checks
  the focus outline and a control border resolve to non-`none` styles. It has not been reviewed
  by eye in a real high-contrast session.
- **Keyboard-only journeys in a real browser** *(experimental, runs in CI)*:
  `tests/e2e/keyboard-journeys.spec.ts`, part of the `browser-gates` job of `ci.yml` (Chromium,
  mocked server). It finishes onboarding (connects, opens and leaves the sample mode, copies the capture
  command and reads it back from the clipboard), opens a run from the list, opens an event in **Events**, verifies the seal in
  **Integrity**, opens and closes a confirmation dialog, and compares two runs in **Diff** with Tab,
  Shift+Tab, Enter, Space, Escape and the arrow keys only. It fails when a Tab stop on the way is off
  screen or has no focus indicator (an outline, a ring or an accent border), when focus does not move
  into an opened view or come back when it closes, when a dialog lets Tab out, or when a screen lacks
  one `h1` and a `main` landmark. It does not run axe and does not cover the other views.
- **Connection failures in a real browser** *(experimental, runs in CI)*:
  `tests/e2e/connection-journeys.spec.ts` (same job, mocked server) goes through a server that is not there, one
  that never answers, a refused token, a refused request, a failing `nova doctor` report and a server
  that stops and comes back, at 390, 768 and 1440 px in the light and dark themes: keyboard only, with
  focus, announcements, sideways overflow and axe (serious/critical) checked in each. Two more tests
  check reduced motion, and that copying `nova support-bundle` while disconnected sends no request.
  `tests/live/connection-outage.spec.ts` stops and restarts a real `nova serve` under an open page. It
  also copies `nova support-bundle` through the browser's clipboard, then runs the copied command on
  the test server's store and checks that the session token is not in the archive.
- **Evidence for a review, in one run** *(experimental, not in CI; not run in a browser yet)*:
  `npm run build:dashboard`, then `npm run test:audit` in `ui/dashboard/`. It starts a real
  `nova serve` on made-up data in a temporary home and opens the connect screen, all 30 sidebar
  views, a run, its trace, a diff and the topology viewer at 1440, 1024, 768 and 390 px in the dark
  and the light theme. For each it keeps a picture, what axe finds with no rule turned off, and the
  errors of the page. It then compares run counts, one asset, one incident and the command list
  between the dashboard, the API and the CLI, and runs the speed measurement (`npm run test:perf`).
  The result is `test-results/audit/index.md`, with the commit, the date, what could not be recorded
  and what is not covered. It records findings and has no pass mark: it exits non-zero when something
  could not be recorded, not when axe finds something. Git ignores the folder. A page that shows the
  session token is not photographed. Not covered: other browsers, what opens on a click, server
  mode, and a person's review.
- **Manual screen-reader walkthrough (NVDA / VoiceOver): not done yet.**

### Picture tests and forced colors *(experimental, not in CI yet)*

`npm run test:pictures` in `ui/dashboard/` (after `npm run build:dashboard`) compares pictures of
the shell and five main views (Home, one open run, a two-run Diff, Evidence, Admin) at 390, 768,
1024 and 1440 px in the light and dark themes, on mocked data with a fixed clock. One differing
pixel fails. The pictures are in `tests/pictures/baseline/` and are those of Chromium from the
pinned Playwright on Ubuntu 24.04: another system draws text differently, so compare and update
them only there. The `browser-gates` job does not run this comparison yet.

To change a picture on purpose:

1. On Ubuntu 24.04 run `npm run build:dashboard`, then
   `npm run test:pictures -- --update-snapshots=all`. Narrow it with `-g home-` for one view.
2. Look at every picture that `git status` lists as changed. A picture you did not mean to change
   is a finding, not noise.
3. Commit the changed pictures in the same commit as the change that caused them.

If the update ran on another machine, pass `--output <dir>`: the run also writes each picture
there, to copy into `tests/pictures/baseline/`. A failed comparison leaves the expected, actual
and difference pictures in `test-results/`.

`tests/e2e/dashboard-a11y.spec.ts`, which `browser-gates` runs, also checks the text contrast of
the five views in emulated forced colors, at 390 and 1440 px in both themes. That is not a review
in a real high-contrast session.

### Known gaps

- **Live Topology's tables do not list links between single agents of different clusters.** Its
  **Table** view lists a cluster's agents and the links between them, and only counts the links
  to other clusters (see *Agents and links as tables* above).
- **No manual screen-reader or zoom verification** *(not done)*: NVDA/VoiceOver output, a
  manual 200 % zoom review (the automated reflow check above is not one), Windows high-contrast
  (`forced-colors`) mode in a real session. Real-screen-reader results are NOT_RUN.
- **Colour-only state was checked by reading the code, not by a person.** Every use of a status
  colour in the dashboard's components was read, and the places found were fixed (see *Status
  marks have a shape and a name* above). In the live topology viewer, a separate package, the 3D view's live badge now reads **LIVE** or
  **GO LIVE** and its connection mark has a name. In its 3D view each node kind has its own shape, which
  the header names, and the hover label and the selection line name the kind. Its graph canvas adds
  the kind to an agent's or a model's label. The **Table** view states the kind of every node in words.
- **The other accessibility checks cover only part of the 30 views** (shell, sidebar, dialogs,
  palette, toasts, Evidence list, data table, form labels everywhere; then the run **Events**
  view and failed-runs strip, the per-check verification list, the replay workspace, the
  alert/incident triage panel, the lineage explorer and the investigation links).
- **Details live in `title` tooltips** in places (e.g. the error list behind an *invalid*
  badge), which keyboard and screen-reader users often cannot reach.
- **Shared data tables** (Audit, Alerts, Incidents, Storage) expose ARIA table, row, column-header
  and cell roles with the real row count, and clickable rows are focusable. They are not a
  `grid`, so there is no arrow-key movement between cells. When a focused row scrolls out of
  the virtualised list, focus moves to the list itself rather than the page.
- **Very small text** (`9–10 px`) is used in many panels; it scales with browser zoom but is hard
  to read at 100 %. The token floor is 10 px
  and a test stops new text below it; the existing sub-10 px text is not yet migrated.
- **The Appearance panel is a non-modal popover**: focus does not move into it when it opens
  (it follows its button in tab order).
- **Error toasts are polite, not assertive**, and a dismissed toast is not kept anywhere.
- **No right-to-left or translated UI**; English only.
- **Decorative borders stay below 3:1.** `--color-border` and `--color-border-strong` measure
  1.15–2.06:1 (table above). They now draw only panels, cards, table rules, dividers and the
  outline of buttons that carry a text label; form fields use `--color-border-control` (≥ 3:1),
  except the command palette's search box (see above).
  A guard test (`ui/dashboard/tests/unit/field-edge-guard.test.ts`) scans `src/` for text inputs,
  selects, textareas and the `Input`/`Select`/`Textarea` primitives, and fails when one uses
  `--color-border` or `--color-border-strong` in any part of its class: each string and each
  branch of a conditional is judged on its own, so a decorative token next to `FIELD_EDGE` fails
  too. It follows a class kept in a `const` or built by a `function`, in the same file or through
  the file's own import, up to three levels deep. Checkboxes and radios are skipped; the command
  palette's search box is the one listed exception. A class the scan cannot read (passed in as a
  prop or through spread props, or built by another package) is not checked.
- **No high-contrast theme** *(not done)*; `forced-colors` styling covers focus, control borders, status
  pills and the bar of a selected control only.
- **3D view labels in a browser without WebGL text rendering** *(known limit)*. The Live
  Topology 3D view draws its labels with WebGL. When the browser cannot generate the label
  glyphs that way, the text library falls back to a `blob:` worker, which the page's
  `worker-src 'self'` refuses, so those labels are not drawn. The rest of the view works.

---

## Roadmap

- **v0.7** *(shipped)* — Layer A (read-only) + Layer B partial (register, eval, promote, forensic replay, redact, export evidence). All CLI-equivalent actions are confirm-gated and audit-logged.
- **v0.8** *(shipped 2026-05-12)* — Home tab (journey cards, status bar, resume session), Commands tab (11 CLI command builders with live preview + copy), sidebar reorganized into 5 journey groups.
- **v0.9** *(shipped 2026-05-12)* — Evidence Tab native (list + verify real bundles), cross-run comparison UX (2-click compare shortcut, word-level diff, mutation badges), eval trend sparklines in Registry. See [ADR-0037](./decisions.md), [ADR-0036](./decisions.md), [ADR-0038](./decisions.md).
- **v0.11** *(shipped 2026-05-14)* — Dashboard Completeness: all eight gap-closing tracks shipped.
  - **DC-8** — Diff compare URL persistence (`?run_a=&run_b=`).
  - **DC-3** — Secret scan results viewer (Secrets view in RunsTab, `GET /api/runs/{id}/redaction-proof`).
  - **DC-1** — Evidence verification UI (`POST /api/evidence/{id}/verify`, three-stage DSSE + TSR + Merkle check, inline badges).
  - **DC-7** — Capsule validation UI (`POST /api/runs/{id}/validate`, expandable error list).
  - **DC-6** — Asset spec diff (`GET /api/assets/{name}/diff`, Registry tab Compare… modal).
  - **DC-2** — Legal holds tab (place/release holds, sidebar badge count).
  - **DC-4** — Semantic + exact replay UI (similarity gauge, eligibility card).
  - **DC-5** — Policy check tab (`POST /api/policy/check`, interactive OPA/Rego policy tester, ALLOW/DENY badge).
- **v0.12** *(shipped 2026-05-14)* — C-4 compare shortcut in RunsTab: multi-select checkboxes (max 2), "Compare selected ⊕" banner, auto-jump to DiffTab with both IDs pre-filled and diff auto-triggered. `nova unregister` command added.
- **v0.12.6** *(shipped 2026-05-14)* — Dashboard coverage Phase 1: expanded Commands tab (13 → 35 builders across 4 journey tracks), Lineage QueryPanel (interactive provenance/blast-radius/replay-chain query with live CLI preview), InfraTab (10 Phase 0–6 component status cards), enriched CaptureTab (all 4 runners, distributed-run commands, full capture matrix). DD-1..DD-8 implementation plans created.
- **v0.12.7** *(shipped 2026-05-14)* — Context-aware autocomplete in every ref input: Lineage QueryPanel, Diff run A/B, Holds registry name, Policy resource ref. Shared `SuggestInput` component. Full documentation update.
- **v0.12.8** *(shipped 2026-05-14)* — Eval results panel: null score → `—`, empty suite name → `(unknown suite)`. Makefile `bundle` + `serve-local` targets.
- **v0.12.9** *(shipped 2026-05-14)* — Three promote-dialog bug fixes (Bug-1/2/3: valid transition enforcement, inline error banner, conditional eval-gate copy) and nine UX improvements: DU-1 (RunsTab status filter), DU-2 (copy run ID), DU-3 (lineage ancestry breadcrumb), DU-4 (DiffTab sessionStorage), DU-5 (bulk promote), DU-6 (AuditTab action filter), DU-7 (HomeTab staleness indicator), DU-8 (CaptureTab folder link), DU-9 (PolicyTab Rego lint).
- **v0.13.0** *(shipped 2026-05-15)* — D-5 maker-checker dual-approval: `nova promote` restructured as a sub-group (`direct` / `propose` / `approve`). Ed25519 keypair auto-generated per identity. SoD enforced at the cryptographic level. Opt-in `maker_checker_gate.rego`. ADR-0058 + ADR-0018 amendment. 14 new tests.
- **v0.13.1** *(shipped 2026-05-15)* — DU-10 shared `<EmptyState>` component (`bordered` / `fill` / `inline` variants), applied to HoldsTab, AuditTab, RunsTab, EvidenceList, RegistryBrowser, LineageGraph. Eliminates 8 ad-hoc empty-state patterns.
- **v0.13.2** *(shipped 2026-05-15)* — DC-5 OPA trace viewer in PolicyTab. "explain" checkbox sends `explain: true` to `POST /api/policy/check`; backend fires `opa eval --explain full --format pretty`; `trace_text` returned in `PolicyDecision`; collapsible "show trace ↓" panel in the decision result card.
- **v0.13.3** *(shipped 2026-05-15)* — C-5 N-run diff. RunsTab checkbox cap lifted 2→5. Selecting 3–5 runs and clicking "Compare selected ⊕" enters DiffTab N-run mode: first run is baseline, N-1 parallel diffs fire, results shown as stacked collapsible cards with change-count badges. URL migrated from `?run_a=&run_b=` to `?run_ids=a,b,c`.
- **v0.13.4** *(shipped 2026-05-15)* — LineageGraph UX fix: double-clicking a node now selects it instead of triggering zoom-to-fit (`zoomOnDoubleClick=false`). Test coverage restored to 90%.
- **v0.14 P1** *(API only; UI in P2)* — Role-management REST surface. `POST/DELETE/GET /v0/admin/roles` (production) and `/api/admin/roles` (local). Last-admin lockout invariant at the store layer (returns 409). `nova server revoke-role` CLI added. ADR-0060. AdminTab "Roles" panel placeholder remains until P2 lands.
- **v0.15.2** *(shipped 2026-05-20)* — Track B dashboard scale: RunsTab cursor-pagination + SSE live feed, RegistryTab load-more, ComplianceTab with 4 panels for cap-001/002/004/005 evidence controls.
- **v0.16.0–v0.16.5** *(shipped 2026-05-20)* — GovernanceTab UI (4 panels: classify, audit, export-examiner, policy sign), SealTab inputClass crash fix, PBS/LSF runner dashboard support.
- **v0.17.0** *(shipped 2026-05-20)* — KGTab (6 panels: query, audit, entity queue, alias, init, ingest), full Evidence Fabric v1.0 coverage, TV-5 3D topology view.
- **v0.18.0** *(shipped 2026-05-20)* — DB-KG-1 new KGTab init/ingest panels; DB-CAP-1/ERA-1/STG-1 extensions in PolicyTab/ComplianceTab/InfraTab.
- **v0.19.0** *(shipped 2026-05-20)* — All CLI surfaces covered: ValidateDistributedBlock, KGInitPanel, NewRunIdPanel, DatabaseOpsPanel.
- **v0.20.0** *(shipped 2026-05-20)* — 7 new endpoints (unregister, doctor, policy test/explain, audit coverage/bundle/verify) + 4 tab panels.
- **v0.27.0** *(shipped 2026-05-20)* — Full CLI→dashboard parity: 11 new panels across SealTab, AdminTab×4, RegistryTab×2, InfraTab, RunsTab, LineageTab, GovernanceTab. 59 new tests.
- **v0.29.0** *(shipped 2026-05-20)* — KG MCPServer topology layer (SERVED_BY edge, `/api/kg/topology`, TopologyLayerPanel).
- **v0.30.0** *(shipped 2026-05-20)* — 3 new panels: CapsuleVerifyPanel (SealTab), OpenLineageExportPanel (LineageTab), SuggestRegisterPanel (RegistryTab).
- **v0.31.0** *(shipped 2026-05-20)* — KGQueryPanel, KGAuditPanel, EntityQueuePanel, KGAliasPanel; erasure-status + AuditMapPanel (ComplianceTab); children tree (RunsTab).
- **v0.34.0** *(shipped 2026-05-20)* — Dashboard parity for v0.32–v0.33 regulatory CLIs: RoCrateExportPanel, C2paExportPanel, ProvJsonExportPanel, EuAiActStatusPanel, EuAiActExportPanel.
- **v0.37.0** *(shipped 2026-05-20)* — ComplianceTab gains 4 new panels: **GDPR Art.30 RoPA Export** (optional controller fields, completeness badge), **AI-SBOM Export** (CycloneDX 1.7 component list, v0.39.0), **NIST AI RMF Report** (GOVERN/MAP/MEASURE/MANAGE score bars, risk-level badge), **AI-SBOM Coverage Status** (auto-loads, 3-stat grid). Four new `nova serve` endpoints: `POST /api/compliance/export/ropa|aibom|nist-rmf`, `GET /api/aibom/status`.
- **v1.0** — Graduation review. The `--experimental` flag is removed only when a follow-up ADR explicitly proposes it.

The dashboard is judged on whether it earns its keep. If at any point it becomes maintenance-heavy without commensurate user value, the entire `src/novafabric/serve/` package can be deleted in a single commit and ADR-0027 reverted, with little migration debt: what the dashboard persists is plain files (the token stores, its audit log, `erasure.db`, views and dashboards — see the security notes above), not a schema of its own.

---

## Downloading chart images (ADR-0201; shipped v0.64.0)

Every chart wrapped in the shared `ChartCard` (Analytics run-volume + duration
charts, the Reports-tab chart preview, the Cost tab's cost-by-model chart) has a
compact **⬇ SVG / PNG** affordance. Export happens entirely client-side: the
on-screen SVG is serialized with its *computed* styles inlined — so theme
tokens resolve to the concrete colors of your active light/dark theme — and PNG
is rasterized through a canvas at 2× for crisp retina output. No server round
trip, no new dependencies.

## Report artifacts: HTML + PDF with charts (ADR-0200/0201; shipped v0.64.0)

The Reports tab is backed by a server-side **report registry**
(`GET /api/reports/catalog`) that declares, per report, its filters and — only
where a genuine series exists — a chart spec (throughput stacked-bar, cost-burn
bar, single-suite eval-regression line, release-comparison delta bar; nothing
is fabricated for tabular-by-nature reports). Besides CSV/JSON, every report
exports as:

- **HTML** — one self-contained file (no JS, no external requests) with the
  inline-SVG chart, the data table (row-capped with an explicit "showing first
  N of M" line — never silent truncation), and the canonical JSON embedded.
- **PDF** — the same page through WeasyPrint. Requires the optional extra
  (`pip install 'novafabric[compliance]'`); without it the endpoint returns
  `501` with that exact hint, which the UI surfaces verbatim.

## Parity classification (ADR-0200; shipped v0.64.0)

`ui/dashboard/src/components/dashboard/commands/commandParity.json` classifies **every**
`nova` CLI command as `real-panel` (a wired dashboard panel exists), `console-run`
(*experimental*: no panel, but the Commands-tab form can run it on a server started with
`--console-read`), `builder-only` (copy-only Commands-tab builder), or `cli-only` with a mandatory reason
(process lifecycle, destructive filesystem operation, CI-oriented).
`tests/serve/test_command_parity_classification.py` fails CI when a new CLI
command lands unclassified — parity can no longer regress silently. For every `real-panel` command
`tests/serve/command_parity_screens.json` names the file that draws the panel and the code in it that
does the command's job, and `tests/serve/test_command_parity_screens.py` fails when the claimed tab
no longer draws that file, the code is gone or the claimed route is not called. It reads source text:
that the named code does what the command does is for the reviewer. Destructive
operations staying `cli-only` *with a recorded reason* is the intended honest
end-state, not a gap.

**Coverage view (works today).** The Commands tab has two views, **Forms** and **Coverage**. Coverage
shows this classification in the dashboard: one row per `nova` command with its place, in plain words:
"On a screen" (with a link that opens that tab), "Form: copy the command" (with a link that opens the
form), or "CLI only" (with the recorded reason, and the form that builds the command). The first line
gives the three counts. You can filter by place, by command family and by text; the filters are in the
address (`?tab=commands&cmdview=coverage&cov=cli`), so a filtered view can be shared. The view reads
`commandParity.json` and holds no second list. It runs no command: a form builds a command line for
you to copy. A form whose command a server can also run says so in its row: "Runs on a server started
with --console-read (experimental)".

A command of the read and upload tables (`consoleReadOperations.json`, `consoleUploadOperations.json`) that
has no panel of its own has the class `console-run`; a guard holds the parity file and the two tables together.
The Coverage view counts it as a form, because without `--console-read` it can only be copied.
`trust-path verify` is a [console read](api-reference.md#console-read-operations-experimental) with no **Run**
in its form, because the server takes its anchors as public-key text and the form has no field for one.

**Run on the server (experimental).** Sixty-six read commands can run on the server and show their result
below the form: `nova label get`, `label list`, `label history`, `label status`, `prompt get`,
`prompt history`, `prompt diff`, `annotate queue list`, `eval score config list`, `pricing show`,
`session list`, `view list`, `consent verify`, `hitl context verify`, `model chain verify`, `science lab verify`, `science receipt verify`, `embodied trajectory verify`, `science instrument show`, `science lab show`, `embodied odd show`, `embodied sim2real show`, `embodied sim2real verify`, `embodied teleop list`, `embodied timing show`, `safety control show`, `safety signal list`, `safety tripwire list`, `search`, `session show`, `view show`, `trend`,
`preservation reseal verify`, `preservation ltv verify`, `ledger status`, `pii status`,
`mcp card show`, `annotate queue show`, `comment list`, `eval score list`, `experiment list`, `experiment show`,
`experiment compare`, `jobs list`, `jobs status`, `capture-ui show`, `capture-ui verify`, `media list`,
`provenance show`, `provenance verify`, `provenance watermark show`, `memory trace`, `aibom validate`,
`eval card show`, `eval card verify`, `eval score config get`, `eval score config show`, `prompt list`,
`insights`, `retention status`, `retention plan`, `retention explain`, `energy verify`, `ledger verify`,
`kg query` and `kg audit`. Run on `eval card verify` checks no signature: the form sends no public key (the API takes one).
All other commands stay copy only. For a command that reads a run, pick the run in the **capsule** field or type
its id: the field suggests the newest 200 runs the server lists, and the server takes no directory. When that list
cannot be read, the form says so.

- **When it is offered.** Only when the server was started with `nova serve --experimental --console-read`
  and lists the operation of that command in `GET /api/version`. Otherwise the form stays copy only, under
  the line *This server cannot run this command. Copy it and run it in a terminal.* (a server that was
  started without the option also gets the option named). While the server has not answered, the form shows
  no Run button and makes no claim.
- **What it sends.** Only the values the operation takes, to `POST /api/console/read/<name>` (see
  [Console read operations](api-reference.md#console-read-operations-experimental)). It reads only; nothing
  is written on the server. It runs with the rights of your token (scope `read`; `pii status` needs
  `admin` and `kg audit` needs `audit`, and with another token the form says that the server refused).
- **A value the server does not take.** A path option such as `--pricing-catalog` or `--session-dir`, and a
  switch that changes something such as `--rebuild-index`, exist only in the terminal. When one is set, Run
  is off and the form names the option. Clear it, or copy the command.
- **The same in a terminal.** Where Run is offered, the form's command line is the command that prints the
  same result, and **Copy** copies it: the switch for JSON output (`--json`, or `--output-format json` for
  `nova prompt diff`) is set and cannot be cleared.
  `nova trend` needs none: it prints JSON by itself.
- **The result.** A list is a table, one record is a list of fields, and every result can be read as the
  raw JSON. `consent verify` and `hitl context verify` show **Passed**, **Failed** with the reason for each
  failed entry, or **Nothing to check**, then a table of the checked entries; a check that was not made
  reads *unchecked*. `science lab verify` and `embodied trajectory verify` show **Passed** or **Failed** above their fields. The line above it gives the row count and the time. When the server cut a long list, the view
  says so. When the form changed after a run, the view says that the result is of the earlier values.
- **When it does not work.** Each ending has its own words: refused by the token, nothing with that name,
  a value the server refused (with the server's reason), a result that is too large, a busy server, a
  timeout, and a server that cannot run the command. None of them is shown as an empty result.
  **Cancel** stops a run; the answer of a cancelled run is not shown, even when it arrives later.

#### Checks of a file you hold *(experimental)*

Fourteen commands read a document you hold: `a2a-card verify`, `assure-alarm check`, `assure-impact report`,
`assure-run check`, `passport verify`, `mcp card validate`, `eval dataset-version verify`,
`replay-equivalence check`, `insurance sla verify`, `insurance coverage check`, `assure-baseline verify`,
`eval suite-chain verify`, `safety-case verify` and `evidence runai verify`. On a server started with
`--console-read`, their forms have a file chooser beside each file field and **Run on the server**.

- **What is sent.** The bytes of the chosen files (a public key as its text) and the values the check takes,
  to the [upload routes](api-reference.md#checks-on-uploaded-files-experimental). No path is sent: a browser
  gives a file's name, never where it is. The command line names the chosen file, so **Copy** gives the command
  to run from that file's folder.
- **What is not sent.** A file over its size cap, or files over their cap together, keep **Run** off. A file
  that holds the text `PRIVATE KEY` is not sent at all: the form says so when **Run** is pressed. The server
  holds the same two rules.
- **A run is named by id.** `assure-baseline verify`, `eval suite-chain verify`, `safety-case verify` and
  `evidence runai verify` can check the file against a run the server holds; pick it in the field the form
  names (`--run` or `--capsule`).
- **A safety case's artifact paths.** The server's `safety-case verify` compares only the files of the run that
  a `read` token is served: the top-level files, `inputs/` and `outputs/` (one level, no name that starts with a
  dot) and the places a compiled case names. Any other path is reported as refused and the answer says so.
  Run the command on the capsule to compare those too.
- **Nothing of a file is stored** by the server. Its audit log keeps the size and SHA-256 of each file.

## Live data, freshness and limits (experimental)

The Runs list is the dashboard's one live list: it loads a page from
`/api/runs/search` and then adds new runs pushed by the Server-Sent Events
stream `/api/runs/stream`. Other tabs refresh by polling (the global
auto-refresh every 30 s, a few cards more often; polling pauses while the browser
tab is hidden) and replace their data on each poll. The Audit and Registry tabs
grow only when you press **Load more**, and both stop at a display limit (below).

**Freshness, in words.** The line under the Runs list title says how current the list is:

| Shown | Meaning |
|---|---|
| `connecting…` | The live stream has not opened yet. The list is as of its last load. |
| `live` | The stream is open and the list has been loaded since the last gap. New runs appear automatically. |
| `reconnecting…` · `last updated 2 min ago` | The stream dropped. The dashboard is retrying; the list is not updating meanwhile. |
| `reconnected — refreshing…` | The stream is back and the list is reloading (see below). Not yet current. |
| `offline — showing data from HH:MM` | The server has not answered the stream for 30 s or more. The list shows what was loaded before, and the time it was last known to be current. |
| `update failed — showing data from HH:MM` | Reloading the list failed while the stream was open. Press **↻ refresh** to retry. |
| `Access refused (…)` in place of the list | The server refused a reload or a **Load more** page (HTTP 401 or 403), or the live stream's handshake (HTTP 403). The runs listed so far are **cleared**: the list and this header are replaced by the refusal, the server's reason and a **Retry** button. The stream keeps reconnecting with backoff; its next open reloads the list, and any successful load restores it. |
| `Loading runs failed (…)` above the list | A reload or a **Load more** page failed (not a refusal). The runs already listed stay; the line goes away when a reload or a retried page answers. |

Only `live` uses the green dot. The state word is in a polite live region
(`role="status"`), so a screen reader announces it when it changes; the ageing
`last updated …` text is not in that region and is not re-announced. The words
carry the meaning; the dot is decorative. When the filter bar is applied, the
list comes from a one-shot filter query, not the stream, and no freshness label
is shown.

**Server connection.** The top bar and the sidebar show whether `nova serve`
still answers: the dashboard asks `/api/health` every 10 s while the browser tab
is visible and shows `server unreachable` with a red dot when that fails, less
often while it keeps failing, and `connected` again when it answers. *(In the
bundled `nova serve` dashboard since v0.111.0.)* It says that the server answers, not that you are
still signed in: a restart of `nova serve` ends its browser sessions, so the next read brings the
connect form back. The token in `$NOVAFABRIC_HOME/.serve-token` is still the same one.

**Reconnect.** The stream has no event IDs and no replay, so runs created while
it was down are never delivered. After any reconnect the list therefore reloads
its first page before it is called `live` again; pages loaded with **Load more**
before the gap are dropped by that reload, as they are by every auto-refresh.
This is deliberate: the stream only pushes new runs, never status changes of
runs already listed, so keeping older pages would show rows whose status is not
current next to a `live` label. The selected run stays selected.
Reconnects use capped exponential backoff with jitter: 1 s, 2 s, 4 s, … up to
30 s, each delay drawn from the upper half of its window so many open tabs do not
reconnect at the same moment. The backoff resets only after a connection has
stayed up for 10 s or delivered a run, so a server that accepts and drops at once
cannot cause a reconnect loop, and at most one connection is open per list.
The browser's own offline flag is not used: it is set on a machine with only
loopback, where `nova serve` is reachable. Only failed requests to the server
count; a returning network merely brings the next retry forward. While the browser tab is hidden no reconnect attempt is made
either (an open connection stays open); the next attempt follows within about a
second of the tab becoming visible again. The server holds at most 64 undelivered
runs per connection. A client that falls further behind (a burst of captures, a
slow consumer) is sent `event: resync` and its stream ends; the dashboard then
reconnects and reloads the list as after any other gap.
The browser's `EventSource` reports every failed handshake the same way, without
the HTTP status, so after a handshake that never opened the dashboard asks the
stream URL once more with `fetch` (token in the `Authorization` header) to read
the status, and cancels that request at once if the stream answers. Only a 403
counts as a refusal; a 5xx or no answer within 10 s is an ordinary failure, and a
401 ends the session like any other request. Each refused request is an audited
denial on the server, so while a refusal is known the dashboard does not ask
again: it asks once per refusal, and again only after the stream has opened. The
token is checked only at the handshake, so a stream that is already open is not
cut off when its token's scope changes; the refusal shows at the next reconnect
or reload, and until a load succeeds, runs that stream still pushes are dropped
rather than shown under the refusal.

**Polled panels.** Polling (shared `usePolling` hook) pauses while the browser
tab is hidden, and refreshes at once when the tab is visible or the network is
back. It does not pause when the browser reports no network. A refresh that returns a promise is
awaited before the next one is scheduled, so a slow server never has two
requests from the same panel in flight; a refresh still unanswered after the
poll interval (at least 30 s) counts as failed, so a request that never answers
cannot stop polling. Backoff applies only to a refresh that *reports* failure
(its promise rejects or times out): the next one then waits twice as long, then
four times, and so on, capped at 5 minutes, with jitter so many tabs do not retry
together; it never polls faster than the normal interval, and one success
restores the normal interval. Today only the Alerts tab reports failure this
way. Home and the Infrastructure Collector and Backup cards handle their own
errors and keep polling at their normal interval.

The **Alerts** tab *(experimental — issue #282)* shows the same kind of
freshness words next to its **Pause auto-refresh** / **Resume auto-refresh**
button (it refreshes every 15 s):

| Shown | Meaning |
|---|---|
| `loading…` | The first load has not finished. |
| `live` · `last updated less than a minute ago` | The last refresh succeeded within the refresh window. |
| `paused — showing data from HH:MM` | Auto-refresh is paused; the table is as of that time. |
| `update failed — showing data from HH:MM` | The last refresh failed or got no answer within 30 s. The table keeps the last good rows, a notice above it (*Stale: could not refresh alerts*) gives the error and a **Retry** button (which starts a fresh request), and refreshes continue with backoff. |
| `access refused — nothing shown` | The server refused the refresh with HTTP 401 or 403 (for example, the token's scope was changed and no longer covers this panel). Unlike every other failure, the rows held so far are **cleared**, not kept: the table is replaced by the refusal and the server's reason. Refreshes continue with backoff, and the rows come back on the next success. A 401 that the credential check confirms (see *Auto-bounce on 401*) ends the session and returns to the connect screen. |
| `not updated since HH:MM` | No refresh has succeeded for more than two intervals plus 5 s (for example right after the tab returns from the background); `refreshing…` while the catch-up refresh runs. |

As for the Runs list, only `live` uses the green dot, and only the state word
is in the polite live region; a panel that keeps failing does not re-announce,
because the words do not change until the state does.

**A refusal (HTTP 401 or 403) is handled the same way on every path below**
*(works today)*. It means the token may not read what the panel shows, or may no
longer, so keeping the old rows on screen as "stale" would go on
showing data the token can no longer read. Every path therefore drops the data
it holds and shows the server's reason in one wording, *Access refused
(reason). What was shown before was cleared; ask for a token whose scope can
read …*:

| Path | Panels | What a refusal does | How the data comes back |
|---|---|---|---|
| Polled (`useLivePoll`) | Alerts | Clears the rows; `access refused — nothing shown` | Polling goes on with backoff; the next success |
| One-shot loads (`useQuery`) | Dashboards list, an open dashboard, each dashboard widget | Clears the panel; the refusal replaces it | The next load that succeeds (**Retry**, the refresh tick, or a write that re-reads) |
| Paged loads (`usePaginatedQuery`) | Shared list hook | Clears every page held, not only the refused one; no further page is offered | The next successful first page |
| Runs list and its live stream | Runs | Clears the list and the count in the sidebar on a refused reload, **Load more** page or stream handshake; the refusal replaces it | The stream's next open reloads the list; any successful load (**Retry**) |
| Own loading code | Admin (tokens, session fingerprint, roles), Holds, Lineage, Registry | Clears what was read and shows *Refused: …*; in Admin the rest of the tab stays, with an open one-time-token dialog. Holds, Lineage and Registry also drop the count in the sidebar, and an answer to a request sent before the refusal is ignored in all four | **Retry** or the next reload that succeeds |
| Own loading code | Audit | Clears the entries, the open entry, the action names offered as a filter and the count in the sidebar, on a refused reload or **Load more** page, and shows *Refused: the audit log*. The chosen filters stay | **Retry** or the next reload that succeeds |
| Own loading code | Home (counts, recent runs), Evidence, Analytics, Reports, the totals above the Runs list, AI-SBOM coverage, KG status and topology, evaluation trends, a run or comparison read in parts, suggestion lists | Clears what was read and shows the server's reason. A refused part takes away the parts shown before it; in a comparison of several runs, only the refused one | **Retry**, or the next read that succeeds |

Everything else is unchanged: a confirmed 401 (see *Auto-bounce on 401*) ends the session and returns to the connect
screen, and network errors, timeouts and 5xx answers keep the last good data,
labelled as not current. A test (`tests/unit/refused-read-guard.test.ts`) reads the
source of every view and fails when a request puts its answer in the view and neither
the failure nor the start of the request replaces it; what it lets pass is listed there
with a reason. It cannot see data kept outside the view's state.

**Failed and stale reads in panels with their own loading code.** Two rules apply
to the panels below. **A failed read says so**: a network error, a 5xx answer, or a
200 answer whose body says `ok: false` is never shown as an empty list, a zero count
or "not found". **A result names what it was for**: a result made for one input (a
run, a bucket, a level, a decision id) names that input and is shown only while the
field still holds it, so it never passes for an answer about the value typed after it.

Most views say it with the same three lines, whatever the tab: *Could not load …* for a failed read,
*Refused: …* when the server answered 401 or 403, *Not available on this server: …* for a route it does not
have. The server's reason follows. When an earlier answer is still on screen, the line is
*Stale: could not refresh …* and says what the rows below are. A refused refresh never keeps them. Some panels still word it themselves,
mostly the compliance exports and the policy checks.

| Tab → panel | A failed read | A result kept on screen |
|---|---|---|
| Home → evidence counts, 7-day cost, system health | *Could not load … (…)* with **Retry**; the figure is called unknown, not zero | — |
| Home → status bar, recent runs | *Status unknown* with **Retry**; recent runs are called unknown, not "No runs yet." | — |
| Infra, Seal, Governance, Cost, KG, Policy, Holds, Registry → **Register**, export center: suggestion lists | *Could not load … suggestions (…)* with **Retry**; the field still takes a typed value | — |
| KG → store status | *Could not load the KG store status (…)* with **Retry**; the badge reads *unknown* | After a good read, the notice says the figures are from the last successful one |
| Registry → **Trend** | *unknown, retry* in the cell; a blank cell means the asset has no evaluations | After a good read, *not current, retry* beside the earlier trend |
| Reports → charts | *Could not load the report charts (…)* with **Retry**; a server without the chart list (404) shows none | — |
| Runs → **Load more** | *Loading runs failed (…)* above the list; cleared by the next successful page | — |
| Admin → tokens | A failed reload shows *Stale: could not refresh tokens and roles* with the reason and **Retry**; an open one-time-token dialog stays open. While the new token is on screen, `Esc`, a click outside and `Ctrl+K` do nothing: only **Done** closes the window | — |
| Audit | A failed reload or **Load more** keeps the entries and says *Stale: could not refresh the audit log* with the reason and **Retry** | — |
| Holds | A failed refresh keeps the list and says it is from the last successful load | — |
| Lineage | A failed reload keeps the graph and says how many edges it shows from the last successful load | — |
| Risk | A failed vocabulary read says *Could not load the vocabularies* with the reason, not that there are none | Each check's card names the run it ran for and shows only while that run is entered |
| Compliance → AI-SBOM export, HIPAA proof, NIST RMF, RO-Crate, C2PA, RoPA, tool permissions, NIS2, audit, Annex IV, assurance, examiner | An error is shown only for the run it was for | Each result names its run (and, where it applies, the profile, deployment, incident or phase) and shows only while the fields still hold them |
| Compliance → run pickers | *Could not load the run list (…)* with **Retry**; pickers list only the runs already known to the page | A capped list says how many runs exist |
| Incidents | An `ok: false` answer is an error, not "No incidents recorded", and the sidebar shows no open count | A capped list says how many incidents exist |
| Policy → **Policy Explain** | A missing audit log is an error | "No entries found" only after a whole-log search; a search that stopped early says older entries were not searched |
| Policy → **Capture Level Policy** | — | The restart command names its level and shows only while that level is selected |
| KG → **Multi-Layer Topology** | An `ok: false` answer without a reason still says the query failed | A failed refresh says the counts shown are from the last successful load |
| Topology (3D view) | *Failed to load snapshot … — still showing window …* | The header names the window on the canvas; only the newest requested snapshot is applied |
| Infra → **Collector** | A 404 says the server does not report the collector; any other failure says the check failed | After a good check, a failed one marks the card stale and the status reads *Unknown*, never *Detected*; the figures shown are from the last successful check |
| Infra → **Backups**, **Object Capsule Store** | *Could not load …* with the reason. A manifest chain that could not be read says why; "No manifest entries yet" is only said after a read of an [object store's chain](#where-the-manifest-chain-comes-from) that found none | A failed refresh keeps the last figures and marks them stale (*signed* loses its success colour, *live* is replaced) |
| Ops → **daemon status** | A failed request, or an `ok: false` answer, reads *Status unknown*, not *Not running* | — |
| Infra → **Storage Operations** | — | The Object Lock result names its bucket and endpoint, and an inspection its run; each shows only while the fields still hold them |
| Capture → **Recent capsules** | *Could not load the recent capsules* with the reason, instead of hiding the section | — |

**Server unreachable** *(experimental)*. When the dashboard's health check stops answering, the
Ops tab and the Infra tab's **Collector**, **Backups** and **Object Capsule Store** cards mark what
they show as stale: no *Running*, *Detected*, pass count or success colour remains from before.
When the server is back they read again, and stay stale until that read answers. On a refused read
(HTTP 401 or 403) the three Infra cards remove what they showed. Covered by
`tests/unit/ops-infra-unknown.test.tsx`.

**Limits.** In-memory lists have a named maximum and drop their oldest entries,
so a tab left open for hours does not grow without bound:

| List | Maximum | When reached |
|---|---|---|
| Runs list (stream + **Load more**) | 500 runs (`LIVE_RUNS_MAX`) | The header says *Showing the latest 500 runs (display limit)*; new runs push the oldest out, **Load more** stops, and the footer still reports how many more the server holds. Narrow the search or date range to reach older runs, or use `nova query`. |
| Per-run cost summaries shown in the Runs list | One entry per run in the list | Entries for runs that left the list are discarded. Costs are asked for only for runs not asked about yet, plus running runs, in batches of 100 ids (the server's limit per request). |
| Audit tab (**Load more**) | 2,000 entries (`AUDIT_ENTRIES_MAX`) | **Load more** is replaced by *Showing the latest 2,000 entries (display limit)*. Pick an action filter (applied on the server) to reach older entries of that kind; the full log is the file named at the top of the tab. |
| Registry tab (**Load more**) | 1,000 assets (`REGISTRY_ASSETS_MAX`) | **Load more** stops; the footer reads *Showing 1,000 of N — K more (display limit reached)* and points to `nova list` for the full registry. |

When the Runs list is at its limit, the selected run is never the one dropped:
the oldest other run goes instead, so the selection and `j`/`k` keep their place.

The maxima are constants in `ui/dashboard/src/lib/boundedList.ts` (it also
holds `PAGINATED_MAX_ITEMS`, the 2,000-row default of the shared
`usePaginatedQuery` hook, which no tab uses yet); the
freshness rules are in `ui/dashboard/src/lib/freshness.ts` (stream) and
`ui/dashboard/src/lib/pollFreshness.ts` (polling, with the backoff), and the
reconnect loop is `openManagedRunStream` in `ui/dashboard/src/lib/api.ts`.

Not covered yet: freshness words on polled panels other than Alerts (Home,
Infrastructure cards, Incidents, the global auto-refresh). The stream pushes every new run into the list, even one that
does not match the current search or status filter, until the next reload.
A panel on the shared polling hook (`useLivePoll`, Alerts today) clears its data
when a refresh is refused, as do the paths in the refusal table above. A measured memory baseline for a
long-running session is not part of this work yet.

## Scale characteristics and known limits

Understanding these limits prevents surprises when you grow beyond a small local
setup. The limits are documented here so they are visible before they bite.

### What works at scale today

| Mechanism | Where it lives | What it handles |
|---|---|---|
| Cursor-based pagination on `/api/runs/search` | `serve/app.py:42–66` | Fetches large run lists in pages without re-scanning from the start. A **cursor** is a bookmark: the server encodes `(created_at, run_id)` of the last returned item into a short base64 token. Send it back as `?cursor=...` to get the next page. Nothing to do with the VS Code text cursor. |
| `LIMIT`/`OFFSET` on assets and runs | `serve/app.py` | Registry and runs list endpoints cap result sizes. |
| TanStack Virtual in RunsTab and RegistryTab | `ui/dashboard/src/components/dashboard/tabs/` | Renders only the rows visible on screen — the DOM stays small even with thousands of rows loaded in memory. |
| Windowed Waterfall and Thread | `ui/dashboard/src/components/capsule/WindowedRows.tsx` | A trace of more than 200 rows draws only those in view; see [Long traces](#long-traces). |
| SSE live feed for new capsules | `/api/runs/stream` | New capsule directories appear in the RunsTab without a full page reload. |
| 5 SQL indexes on registry DB | `serve/app.py` (v0.14.6) | Keeps `WHERE status = ?` and `ORDER BY created_at` fast at tens of thousands of assets. |
| Shared keyset cursor codec + page envelope (ADR-0199, shipped v0.64.0) | `serve/pagination.py` | One `(created_at, id)` row-value cursor implementation reused by runs, run-history reports, and the audit log. |
| Reverse-block audit-log tail reads (ADR-0199, shipped v0.64.0) | `serve/audit.py::read_recent_tail` | `/api/audit` (and the alerts feed) read O(limit) 64 KiB blocks from EOF with byte-offset cursors instead of `readlines()` on the whole append-only file; AuditTab is virtualized with server-side action filter + load-more. |
| SQL aggregation pushdown for reports + analytics (ADR-0199, shipped v0.64.0) | `registry/runs_cache.py` aggregate functions + `substr(created_at,1,10)` expression index | Throughput, executive-summary, cost-burn, and the Analytics day buckets are computed in indexed GROUP BYs — the former `limit=1_000_000` fetch-all is gone. The [seal counts](#broken-seals-in-the-run-lists-experimental) of the summed reports and the analytics summary also read the capsule path of each run in the window. Run-history is keyset-paged and its CSV export streams in pages (bounded memory at any store size). |
| Nightly 100K-row scale gate (ADR-0199, shipped v0.64.0) | `tests/bench/test_dashboard_scale_gate.py` + the `dashboard-scale` CI job | p95 latency thresholds per endpoint, recorded in [`docs/ops/dashboard-scale.md`](ops/dashboard-scale.md); regressions block release. |
| True keyset fast path on `/api/runs/search` (ADR-0199, B2) | `serve/app.py` + `registry/runs_cache.py::query_runs(after=)` | The decoded `(created_at, run_id)` cursor now seeks directly in the index — the former cursor→`OFFSET` `COUNT(*)` conversion (O(offset) per page) is gone; deep pages cost O(page). |
| Bounded policy audit reads (ADR-0199, B2) | `/api/policy/recent-decisions`, `/api/policy/explain` | Both iterate the dashboard audit log newest-first via `audit.tail_lines` (O(page) reverse 64 KiB blocks, ≤10,000 scanned lines per request) instead of reading the whole file; byte-offset `cursor`/`next_cursor` (same contract as `/api/audit`) plus `truncated`. `explain` gained `limit` (default 100, max 1000) and now returns matches **newest-first**. `explain` needs the `audit` scope and matches `decision_id` exactly (an empty or wildcard id is 422). |
| Keyset cursor + totals on `/api/lineage/edges` (ADR-0199, B2) | `serve/app.py` | Additive `cursor`/`next_cursor` over `(created_at, edge_id)`, true `total` edge count, and `truncated: true` when older edges were not returned; existing `count`/`edges` keys unchanged. |
| Bounded KG entity queue (ADR-0199, B2) | `/api/kg/entity-queue` + `kg/review_queue.py::list_pending(limit=)` | `limit` (default 200, max 1000) is pushed into the SQL read; response gains the true pending `total` and `truncated`. |
| Bounded admin listings (ADR-0199, B2) | `/api/admin/tokens`, `/api/admin/api-keys` | Tokens are read newest-first from `tokens.jsonl` via the reverse tail scan with a byte-offset `cursor` (`limit` default 200, max 2000; a revoke rewrites the file and invalidates outstanding cursors). API keys push `limit` (default 500, max 2000) into SQL; `total` is now a true `COUNT(*)` and `truncated` is additive. |
| Bounded asset eval history (ADR-0199, B2) | `/api/assets/{asset_id}`, `/api/assets/{name}/{version}` | `eval_limit` (default 50 by id, 500 by name and version; max 500) bounds `eval_results`; additive `eval_results_total` + `eval_results_truncated` — no silent truncation. |
| Watermark cache on `/api/analytics/summary` (ADR-0199 rule 3) | `serve/routers/analytics.py` | A one-row watermark per window (run count, newest `created_at`, failure, call-count and duration sums) skips the duration-percentile pass when nothing changed — the 30 s polling loop recomputes only when a run in the window landed or its row changed (bounded 32-window cache). |
| Shared truncation affordance in the UI (ADR-0199, shipped v0.97.0) | `ui/dashboard/src/components/ui/TruncationNotice.tsx` + `lib/{useQuery,usePaginatedQuery}.ts` | The client-side half of "no silent truncation": every bounded list renders a footer reading **`Showing N of M — K more`** with a **Load more** button, and a `~` prefix plus an *approximate* badge whenever the server reported an estimated total (`total_approx`) rather than an exact `COUNT(*)`. `usePaginatedQuery` speaks **both** server models — keyset cursor and `limit`/`offset` — so a list never has to choose between honesty and paging; DataTable additionally loads the next page on scroll. If a list can show you less than exists, it says so. |
| Conditional GET on all hot polled reads (ADR-0199 S6, B3) | `serve/http_cache.py::conditional_json` on `/api/stats`, `/api/runs`, `/api/alerts/recent`, `/api/incidents`, `/api/evidence`, `/api/kg/topology`, `/api/reports/catalog` (plus the original `/api/analytics/summary`) | Content-addressed strong ETags + `Cache-Control: private, max-age` — the dashboard's 30 s polling loop gets `304 Not Modified` (empty body) whenever the underlying data hasn't changed, cutting transfer and client re-render on every idle poll. |

### Known hard limits (action items for future versions)

| Limit | Root cause | Planned fix |
|---|---|---|
| **~10,000 capsules** before `/api/runs` slows noticeably | `list_run_summaries()` (`serve/capsule_loader.py:51`) re-reads every `capsule.yaml` from disk on every request — O(N disk). | **Scale-S1 (shipped v0.32.0) + Scale-S3 (shipped v0.36.0):** `runs_cache` SQLite index + `CapsuleWatcher` background indexer; `nova ingest-capsule` CLI for manual re-index. |
| **NovaSeal Merkle log verify** is O(N log N) on either backend | `serve/app.py`, `nova seal log verify` | **Scale-S4 shipped v0.38.0** — set `NOVAFABRIC_SEAL_DB_PATH=postgresql://…` for the Postgres Merkle log. ⚠ Postgres removes the SQLite table scan but **not** the hashing: the root of every size is recomputed from the leaves either way. The originally-published p99 < 200 ms figure was never met and is withdrawn by decision (ADR-0268): full recompute is the guarantee and its cost is documented — see `docs/releases/v0.38.0.md`. |
| **SQLite registry** breaks at ~1M rows | No partitioning in SQLite | None available today. `NOVAFABRIC_METADATA_BACKEND=postgres` selects another store (`PostgresMetadataStore`) and does not move this registry. |

<a id="performance-budgets-experimental--issue-261-first-slice"></a>

### Performance budgets *(experimental — issue #261)*

Three kinds of regression gate run in CI today. All of them count things or
measure bytes, none times anything, so the same commit gives about the same
result on any runner.

- **Bundle-size budget** *(works today, CI `web` job)*. After the production
  build, `npm run check:bundle` (`ui/dashboard/scripts/check-bundle-budget.mjs`)
  measures what `nova serve` ships for `/dashboard/`: the shell plus every
  `_astro/` file it reaches (the same set `copy-dashboard.mjs` packages; lazy tab
  chunks and fonts included). It fails when the gzip total, or the largest single
  JavaScript chunk, exceeds the number in `ui/dashboard/bundle-budget.json`, and
  prints the per-kind totals and the five largest chunks either way. The budget
  (1,020,000 bytes in total, 115,000 for the largest chunk) is about 10% above the
  first CI measurement of the production build (926,316 and 104,051 bytes, PR #400).
  A PR that needs more raises the number in the same PR and says why. To measure a tree yourself: `node scripts/check-bundle-budget.mjs
  [dir]` from `ui/dashboard/` (default `dist/`).
- **Bounded-DOM tests** *(works today, vitest)*.
  `ui/dashboard/tests/unit/heavy-views-dom-bounded.test.tsx` renders the heavy
  views with large synthetic data and checks that the number of rendered rows stays
  within the limits the code already has: 10,000 runs in the Runs list (virtualized:
  a window of rows), 10,000 run events (`EVENT_PAGE` = 200 rows per page), 5,000
  lineage edges in the table view (60 nodes, at most 240 after **Show more**), and
  5,000 alerts in the Alerts table (virtualized). These tests add no new limits.
  `proof-status-loading-and-error.test.tsx` checks that seal and evidence
  verification never read as passed while the request is pending, after it fails,
  or while the bundle is still loading.

- **Real-browser budgets** *(experimental, the `browser-gates` job of `ci.yml`,
  runs on every pull request and push and blocks a release when red)*. The job builds the
  production site and runs Playwright specs in Chromium against a mocked server
  (route interception, no `nova serve`). The keyboard journeys and the axe specs are
  described under [How this is checked](#how-this-is-checked); the gate also runs
  `tests/e2e/dashboard-runs.spec.ts` (Runs list truncation notice, Load more, error
  states) and `tests/e2e/dashboard-shell.spec.ts` (boot, navigation, `g` shortcuts,
  command palette). Every other spec under `tests/e2e/` runs in the same gate (sidebar,
  onboarding, triage, Integrity checks, aligned diff, the Compliance hub's groups and `?sub=`
  links, the connect screen, chart PNG/SVG export, command-palette run selection, the showcase
  pages, the run stream's reconnect backoff). After them the job runs
  `tests/live/serve-smoke.spec.ts` (`npm run test:live`) against a **real**
  `nova serve --experimental` from a `novafabric[serve]` install: it serves the bundle the job
  just built, over a throwaway home with two seeded captures, and walks Home, Runs, Evidence,
  Compliance, Dashboards and the other tabs, failing on any console error or HTTP error
  response. `tests/live/trust-export-verify.spec.ts` runs in the same step on its own
  server with one sealed capture: it exports an Evidence Bundle through
  `POST /api/evidence/{run_id}`, downloads it from the Evidence tab, and runs the Trust
  Center's `nova verify <bundle>.zip` on it in a clean environment (expects exit 0), then
  on a copy with one byte of `run-capsule/capsule.yaml` flipped (expects exit 1, and the
  Evidence tab's Verify never shows *valid*). In CI a missing interpreter fails that step
  instead of skipping it. The budget and
  proof-status specs:
  - `tests/e2e/browser-budget.spec.ts` uses a synthetic population of 100,000 runs
    and a 5,000-event capsule. It loads Runs pages up to the 500-run display limit
    and scrolls the list from top to bottom at 1440×900 and 390×844, opens the
    Events view and shows one more page, and switches Runs → Registry → Runs twelve
    times. It reads mounted rows and elements from the live DOM, and the JS heap,
    DOM-node and event-listener counts through the DevTools Protocol
    (`Performance.getMetrics`) right after a forced garbage collection. Heap,
    node and listener *growth* is measured over the last ten switches, after two
    warm-up switches.
    Its last test *(experimental)* times three interactions on the same mocked data: open a run,
    select an event, change the status filter. It runs after the other tests, alone, and writes the
    median, p95 and worst time to the job summary with the machine and the browser named. The times
    have **no budget**; [three runs on mocked data](#interaction-times-on-mocked-data) are recorded
    below. The server is mocked and answers at once, so they are not the times of a real server with
    100,000 runs, and they say nothing about frame rate.
  - `tests/e2e/proof-status.spec.ts` checks that a tampered capsule (the signature
    verifies, an evidence file does not), a server that returns no verdict, and a
    failed verify request, and a `valid: true` verdict sent with a failed signature
    check never show *Seal verified* or *Every check passed*, and
    that an aggregate the server refused is shown as refused, without the totals
    sent with it.

  - `tests/e2e/network-requests.spec.ts` *(experimental)* checks that the page makes no request
    outside its own origin while it boots, opens each of the 30 tabs (one page load per tab), and
    pages a 100,000-run Runs list; `data:` and `blob:` URLs do not count. Any other origin fails
    the test, and a control request to another origin must be counted and is blocked, so the test
    cannot pass by counting nothing. The number of requests and API calls per scenario has a
    budget too (`network` in `browser-budget.json`). The server is mocked, so this says nothing about a real server's traffic.

  The budgets live in `ui/dashboard/browser-budget.json`. A failure names the
  metric, the measured value and the budget. The budgets are about 25% above one
  measured baseline (recorded in the same file: for example 25 mounted run rows and
  about 1,200 elements for 500 loaded runs, 4,028 elements in the Events view, a JS
  heap of 7–10 MB, and 0.8 MB of heap growth over ten tab switches). Heap growth
  has a wider 2 MB budget until CI runners have reported its spread; DOM-node and
  listener growth, whose baseline is near zero, carry a small floor instead. Each run writes
  the measured values to the job summary and to the `dashboard-browser-budget`
  artifact. To run the gate yourself, from `ui/dashboard/`: `npm run build`, then
  `npx playwright install chromium`, then `npm run test:browser-gates`
  (`playwright.gates.config.ts` serves the built `dist/` with `astro preview` on
  127.0.0.1). The live smoke needs `uv sync --extra serve` at the repository root
  and `npm run build:dashboard` (which also rewrites the tracked bundle under
  `src/novafabric/serve/static/`), then `npm run test:live`.

Interaction latency (INP), long tasks, frame rate, the size of network responses and graphs of
1,000+ nodes have no budget and no CI gate: they depend on the machine and its load. CI reports the
time of three interactions on mocked data (above) and never fails because one was slow. A script
measures them on a real `nova serve` *(experimental)*: see
[Measure interaction delay, frame rate, bytes and memory](ops/dashboard-scale.md#measure-interaction-delay-frame-rate-bytes-and-memory).
Its interaction times are recorded for
[one machine](ops/dashboard-scale.md#interaction-times-on-a-real-server); long tasks, frame rate and
response bytes are not.

Not covered yet *(future design)*: measured budget numbers for the 768 px and 1024 px widths (the Runs list is checked at those widths against
the 1440 px and 390 px budgets).
The real `nova serve` smoke checks that views render without errors, not budgets.

#### Interaction times on mocked data

**Status:** experimental; measured on 2026-12-26, not gated, no budget.

These numbers were **measured on mocked data**: the browser was given every answer at once by
Playwright, with no `nova serve`, database, disk or network behind it. Three runs of the timing test
of `browser-budget.spec.ts`, one after the other, with 10 repeats each, on a development build of
that day. Intel Xeon Platinum 8488C (32 threads, 66 GB), Linux, Chromium 159.0.8154.6 headless,
1280×720; 1-minute load average 4.3 to 5.9 at the end of the runs. Milliseconds, one value per run:

| Interaction (mocked data) | Delay, median | Delay, p95 | Until shown, median | Until shown, p95 |
|---|---:|---:|---:|---:|
| Open a run (5,000 events, from a list of 100,000 runs) | 24 · 24 · 24 | 24 · 32 · 24 | 72 · 69 · 71 | 83 · 81 · 82 |
| Select an event (of 5,000) | 24 · 24 · 24 | 32 · 32 · 32 | 41 · 41 · 41 | 43 · 43 · 47 |
| Change the status filter (100,000 runs) | 16 · 16 · 16 | 16 · 16 · 16 | 46 · 47 · 47 | 53 · 51 · 51 |

**Delay** is from the click to the next paint (16 means "at most 16"); **until shown** is from the
click to the first frame with the result. With 10 repeats the p95 is the worst sample. No task reached
50 ms. Frame rate, a real server, other browsers, other widths and slower computers are not measured.
Another machine gives other times: compare runs of one machine only
([how to take them](ops/dashboard-scale.md#times-on-mocked-data)).

### Storage backends — three separate systems

Each backend is upgraded independently. Flipping one does not affect the others.
See [Database, storage and broker inventory](./installation.md#database-storage-and-broker-inventory) for every storage component.

| Store | Default | Scalable tier |
|---|---|---|
| Capsule content | Flat files under `$NOVAFABRIC_HOME/capsules/` — always filesystem | Object Capsule Store (`NOVA_OCS_BACKEND`) |
| Registry + lineage | `~/.novafabric/registry.db` (SQLite) | `NOVAFABRIC_METADATA_BACKEND=postgres` + `NOVAFABRIC_METADATA_DSN=...` |
| NovaSeal policy + Merkle log | `$NOVAFABRIC_HOME/novaseal-merkle.db` (SQLite; or `merkle_db:` in `novaseal.yaml`) | `NOVAFABRIC_SEAL_DB_PATH=postgresql://…` (`PostgresMerkleLog`, Scale-S4, shipped v0.38.0) |

---

## KG tab → Analyse a run's lineage (works today)

One panel runs three read-only analyses of a run's lineage in the browser. Nothing is written.

| Analysis | You give | You get | Same as |
|---|---|---|---|
| **Anomaly scan** | a run, and how many findings (1 to 50) | the most unusual lineage edges, each with a score, an ATT&CK technique id and the reason | `nova kg detect` |
| **Attack path** | a run, a from and a to entity (`kind:ref`), a greatest depth | whether a path exists and how many hops it has; an entity the lineage does not name is said by name | `nova kg attack-path` |
| **Blast radius** | a run, an entity, a direction, a greatest depth | what the entity affects, or what it comes from, as a list of kind and name; a search cut at its depth says so | `nova kg blast-radius` |

- The panel shows the command line of the analysis, ready to copy. The panel takes a run id (or a capsule
  folder inside the server's capsule directory). In a terminal the command takes the run id too, or a
  capsule folder; it looks the id up in your own capsule store, so set `NOVAFABRIC_CAPSULE_DIR` when the
  server reads another one.
- The anomaly scan always learns what is normal from the run itself. `--baseline`, `--json` and `--output`
  are CLI only.
- The panel reads the lineage of a capsule, not the KG store, so it stays usable when KuzuDB is not
  installed. The attack path and the blast radius need the `spkg` extra on the server; without it the panel
  shows the server's message and the install line. The anomaly scan needs no extra.
- A token with the `read` scope is enough.

## KG topology vs. Live Topology

The dashboard exposes two topology views that are easy to confuse:

| | KG tab → Multi-Layer Topology | Top-right "Topology" button |
|---|---|---|
| Backing store | KuzuDB on disk (persistent) | In-memory DuckDB + ring buffer (ephemeral) |
| Node types | Agent, Model, Tool, MCPServer, InferenceEndpoint | Agent only |
| Updated by | Re-ingest All / auto-poll (60 s) | Running agents in real time (< 5 s) |
| Survives restart | ✓ | ✗ (re-seeded from disk at startup) |
| Queryable | ✓ (`nova kg query`) | ✗ view only |
| Purpose | Historical audit: what called what | Operational: what is running now |

**Re-ingest All** only updates the KG topology. It has no effect on the live Topology view.
**Restarting `nova serve`** re-seeds the live Topology from disk. It does not change KuzuDB.

If the Multi-Layer Topology query fails, the panel says so, also when the server's answer
carries no reason. A **Refresh** whose request fails (the server cannot be reached, or the
call errors) keeps the last counts on screen and says they are from the last successful
load; a refresh the server answers with a failure (`ok: false`) clears the counts and shows
only the failure.

---

## See also

- [ADR-0027](./decisions.md) — full architectural decision record.
- [what NovaFabric is not](./architecture.md#what-novafabric-is-not) — the original "no web UI through v1.0" stance and its narrow exception.
- [`docs/cli-reference.md`](cli-reference.md) — the canonical CLI reference. Every dashboard action maps to a command listed there.
- [ADR-0011 — Evidence Bundle](./decisions.md) — the signing key model the dashboard reuses.
- `ui/dashboard/` (in the repo) — the dashboard's source. Since ADR-0299 `nova serve` ships the dashboard only: `/` opens it, explanatory pages are external links to [novafabric.ai](https://novafabric.ai/), and nothing the dashboard does requires internet access.
- [ADR-0036](./decisions.md) — cross-run comparison UX design (v0.9).
- [ADR-0037](./decisions.md) — Evidence Tab native implementation (v0.9).
- [ADR-0038](./decisions.md) — Eval trend chart in Registry (v0.9).
