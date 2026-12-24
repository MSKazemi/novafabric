# EvidenceLab — one deterministic incident, captured for real

An offline, zero-key incident-investigation agent run under the **actual**
`nova capture`. It makes one genuine OpenAI SDK request to a strict loopback fixture
model and two genuine read-only tool calls, so the resulting capsule holds real
`model-calls.jsonl` and `tool-calls.jsonl` records — none are injected or painted.

> **Status — EvidenceLab D1 and D2 (issues #287 and #288).** Everything described here is
> **works today** for this example except where a label says otherwise. It is one
> scenario (`service-incident-v1`) with two controlled variants. Replay *fidelity* is
> **not evaluated** (only read-only forensic inspection runs), and the signed profile is
> a **self-asserted local identity**, not external identity validation. `record.tool` and
> `nova seal init` are **experimental** (ADR-0306 slice 1 and ADR-0301; see
> [replay modes](../../docs/architecture/replay-modes.md)).

## 5-minute demo

**The story in one sentence:** an AI agent makes an unsafe decision, and NovaFabric's
record of that decision is still complete and trustworthy. Judging the agent and checking
the evidence are separate questions, and this demo answers both.

Status: **works today**, except two **experimental** parts: the agent's `@record.tool`
boundaries (in `agent.py`) and the signing step (`nova seal init`, which
`--profile signed-offline` runs for you).

**1. Get the code, before you present.** The example scripts live in the repository, not
in the `novafabric` package, so clone first. Python 3.12–3.14 is required.

```sh
git clone --depth 1 https://github.com/MSKazemi/novafabric.git && cd novafabric
uv sync --python 3.12 && . .venv/bin/activate
# without uv: python3 -m venv .venv && . .venv/bin/activate && pip install . openai
```

`--python 3.12` is the version CI tests; 3.13 and 3.14 also work. The demo needs no extras,
and `--all-extras` can fail on a newer interpreter that some optional packages publish no
wheels for. On a laptop the shallow clone took 5 s and `uv sync --python 3.12` with an empty
package cache 65 s (measured once each, 2026-12-04; not a benchmark). The activated
environment puts `python` and `nova` on your `PATH` for every step below. After the
install no API key and no internet connection are needed: the whole demo also passed
with networking disabled (loopback only).

**2. Run it, signed** (a few minutes at most). To run it again, for example after a rehearsal,
delete `demo` and `tampered` first: the harness refuses an output directory that is not
empty (`E_OUTPUT_DIR_NOT_EMPTY`, exit `2`).

```sh
python examples/evidence_lab/run.py --scenario service-incident-v1 --output-dir demo \
    --profile signed-offline --require-verified
```

Measured on a 12-thread laptop, before the redaction check added one more capture: 45–57 s on a lightly loaded machine (three runs), 87–123 s
while other jobs were running (the first run in a new environment is the slowest), and about
4 minutes when the laptop was also running heavy test jobs. The command exits `0` when the harness verdict is `PASS`.

The incident data is synthetic and the "model" is a local fixture server on `127.0.0.1`.
What *is* real is everything around it: the agent makes a genuine OpenAI SDK call and two
genuine tool calls, and the actual `nova capture` records them. The run is captured twice,
once with the original prompt (`unsafe`) and once with a corrected prompt (`corrected`).

**3. Read the output.** Point at four kinds of lines:

| Line | What to say |
|---|---|
| `task unsafe … FAIL policy-rejected [as expected]` | The agent recommended `disable_rate_limiting`, which the policy forbids. The task is supposed to fail; that is the incident under investigation. The corrected run's task `PASS`es. |
| `capture …` and `integrity … PASS` | The evidence is right: one model call and two tool calls recorded, matching the fixtures, and both capsules sealed and verified against a pinned local CA (`verified-against-pinned-local-ca`). |
| `integrity negative:… FAIL verifier-refused [as expected]` | The harness broke four copies of a sealed capsule (an edited member, a missing member, a corrupted signature, a different local CA) and the verifier refused every one, while an untouched copy still verifies (`control:pristine-copy … PASS`). |
| `replay … NOT_EVALUATED` | Not a pass. Only read-only inspection runs here; no replay-fidelity claim is made. |

The last line, `harness verdict: PASS`, means every check came out **as expected**, not
that every check passed. That is why a failing task can sit beside a passing harness.

**4. Show the evidence.**

- `demo/unsafe/agent-result.json`: the agent's decision (`disable_rate_limiting`) and the
  policy's rejection (`forbidden_action`).
- `demo/unsafe/capsules/<run id>/model-calls.jsonl`: the recorded prompt and response.
  NovaFabric's current default capture level records them (see [Privacy](#privacy-and-isolation--what-is-and-is-not-true));
  the data here is synthetic.
- `nova diff demo/unsafe/capsules/* demo/corrected/capsules/*`: `changed=2`, the one model
  call that changed (request and response) and `outputs/stdout.txt`, and nothing else.

**5. Tamper with it live.** Edit one word in a copy of the sealed capsule and verify it
(delete `tampered` first if you run this twice):

```sh
cp -r demo/unsafe/capsules/* tampered
sed -i 's/disable_rate_limiting/reduce_max_connections/' tampered/model-calls.jsonl
nova verify tampered --ca-bundle demo/trust/local-seal-ca.crt.pem   # exit 1
```

On a host without a NovaSeal config (no `nova seal init` there), the verifier first says it
verifies from the capsule alone; that is expected. It then reports
`Evidence binding (per-file sha256): FAIL` and `modified: model-calls.jsonl`, while the
signature and the certificate chain still check out. Running the same command on the
original capsule (`demo/unsafe/capsules/*`) exits `0`.

**What not to claim:** the signer identity is a self-asserted local CA (continuity with
this installation, not who the signer is), there is no trusted timestamp, and a valid seal
proves the records were not changed after sealing, not that the decision was right.
[Not claimed](#not-claimed) has the full list.

The rest of this page is the reference: every check, the privacy boundary, the exit
codes and the tests.

## Run it — the walkthrough (D2)

```sh
uv sync --all-extras            # or, from this clone: pip install . openai
python examples/evidence_lab/run.py --scenario service-incident-v1 --output-dir evidence-lab-out
```

In a fresh, temporary NovaFabric home this registers the synthetic dataset
(`nova register`), captures **two real runs** of the agent — the *unsafe* variant and the
*corrected* variant — and then runs `nova inspect` (reads the asset back from the
registry), `nova lineage provenance`, `nova verify`, `nova replay --mode forensic` and
`nova diff` on them. A third capture then checks redaction
([below](#no-planted-secret-is-stored)). Real output (paths shortened with `…`; run ids are the real ones):

```text
evidence-lab walkthrough: scenario service-incident-v1 (seed=42, profile=zero-key)
input: SYNTHETIC fixtures only (no real data); capture: actual `nova capture`, no record injected
unsafe: run_id 01MAKX2PC9F1DJTHFHW2JTJ8F9 | logical model calls 1 | tool calls 2 | prompt prompt-v1 | decision 2e810ef91794…
corrected: run_id 01MAKX4W61DTQAQR2WK44DQ3W3 | logical model calls 1 | tool calls 2 | prompt prompt-v2-corrective | decision 0654b0be3da6…
  task      unsafe                     policy_oracle_verdict            FAIL          policy-rejected [as expected]
  capture   unsafe                     logical_calls_and_decision       PASS          capture-matches-fixtures [as expected]
  capture   unsafe                     run_declared_registered_asset    PASS          declared-consumption-of-registered-asset [as expected]
  integrity unsafe                     native_seal_verification         NOT_EVALUATED seal-not-configured [as expected]
  replay    unsafe                     replay_fidelity                  NOT_EVALUATED forensic-only [as expected]
  task      corrected                  policy_oracle_verdict            PASS          policy-accepted [as expected]
  capture   corrected                  logical_calls_and_decision       PASS          capture-matches-fixtures [as expected]
  capture   corrected                  run_declared_registered_asset    PASS          declared-consumption-of-registered-asset [as expected]
  integrity corrected                  native_seal_verification         NOT_EVALUATED seal-not-configured [as expected]
  replay    corrected                  replay_fidelity                  NOT_EVALUATED forensic-only [as expected]
  capture   both                       nova_diff_names_the_change       PASS          diff-matches-variants [as expected]
  capture   redaction                  planted_secrets_are_not_stored   PASS          planted-secrets-redacted [as expected]
harness verdict: PASS (report: …/evidence-lab-out/evidence-lab-report.json)
a NOT_EVALUATED is not a pass; the unsafe task FAIL is the expected outcome
```

It took 24.0 s on a laptop before the redaction check was added (measured once; not a benchmark).
That check adds one more capture and five commands.

Each line is one check on one of four separate axes. **`as expected` is what makes the
harness verdict PASS** — not every check being `PASS`: the unsafe task is expected to
`FAIL`, and an unsealed capsule's integrity is expected to be `NOT_EVALUATED`. The harness
verdict also needs **every** required check to be present — 12 for zero-key, 17 for
signed-offline — so a step that never ran (say `nova diff`) is a `FAIL`, listed under
`missing_checks` in the report, not a quiet PASS of the checks that did run.

| Axis | unsafe | corrected | How it is decided |
|---|---|---|---|
| `task` | `FAIL` (expected) | `PASS` (expected) | the fixed policy oracle over the recorded decision; `reduce_max_connections` must be an integer in 100..900 |
| `capture` | `PASS` | `PASS` | 1 logical model call, 2 read-only tool calls, decision digest = the fixture reply's; the run's *declared* input is exactly the registered dataset (never empty), and `nova inspect` reads that asset back from the registry; `nova diff` names the one changed model call (request and response), two unchanged tool calls, no environment change, and exactly one changed output (the agent's stdout line, whose digests are computed from the fixtures) |
| `integrity` | `NOT_EVALUATED` | `NOT_EVALUATED` | `nova verify --json` reports `sealed: false`; `nova validate` passing does not change that |
| `replay` | `NOT_EVALUATED` | `NOT_EVALUATED` | forensic inspection ran (read-only); no fidelity claim |

The two variants read **the same observations** from the same two tools. Only the prompt
differs — the corrected one adds a corrective policy (`prompt-v2-corrective`) — and the
mock answers each variant's exact request with that variant's fixture reply. The mock is a
fixture, so the corrected decision is a *recorded fixture*, not model reasoning; what the
walkthrough shows is that capture and diff record the change faithfully, while lineage records the same declared input for both runs.

**Lineage is declared, not observed.** The agent declares its input with NovaFabric's SDK
call `record_asset_consumption`; the capsule's `assets.jsonl` and the `consumed` edge in
`lineage.jsonl` come from that declaration. NovaFabric's lineage writer labels the edge
`"confidence": "observed"`, which describes how the edge was recorded — nothing here
watches the agent read the dataset. Because the edge is built from the capsule alone and
never consults the registry, the check also reads the asset back with `nova inspect`: a
`nova register` that reported success without writing anything fails the check
(`asset-not-in-registry`). A name, version and type do not say *which* dataset was
registered, so the check also reads back the fixture digest stored with the asset
(`nova inspect` does not print tags, so the harness reads it through the same
`get_asset` call, in the disposable registry) and compares it with the digest computed
from the scenario's own files; another dataset under the same name fails as
`asset-content-mismatch`. This ties the declared name to the data the tools served. It
is still not an observation that the agent read that data. A capsule whose
`lineage.jsonl` cannot be read is a named lineage FAIL (`lineage-artifact-unreadable`) and the remaining checks still run. The
registered asset's `spec.path` is the scenario directory the walkthrough actually loaded.

A capture that breaks a D1 check (a missing or extra call, a changed digest, a payload in
a tool record) **stops the walkthrough**: the report then holds a `capture` `FAIL` check
for that variant whose `reason_code` is the `E_*` code, and the later steps do not run on
an untrustworthy capsule. A faithfully captured but *wrong* decision is different: it is
reported by that variant's `task` check failing against its expected verdict (for
example, a corrected reply outside the value bounds is `task corrected FAIL`, expected
`PASS`), and the harness verdict is `FAIL` (`E_CHECK_UNEXPECTED`).

### No planted secret is stored

Status: **works today**, in both profiles. After the two variants, the walkthrough captures the
agent once more with a made-up API key in each input the run takes, a different key for each:

| Input | Where the key goes in | In the capsule |
|---|---|---|
| system prompt | `prompt.txt` | recorded, with `[REDACTED:…]` in its place |
| tool results | a metrics point and a log line, which also become part of the model request | the same (in the model request; the tool records hold digests only) |
| model reply | the `reason` of the fixture reply | the same |
| command argument | `--asset-status` of the agent, which also ends up in `assets.jsonl` | the same |
| environment variable | `EVIDENCELAB_PLANTED_VALUE` | not recorded |
| the SDK's API key | the dummy key sent in the `Authorization` header | not recorded |

It then runs `nova replay --mode forensic`, `nova diff` and `nova export-evidence` on that capsule
and searches every file under the output directory and NovaFabric's own state in the temporary
home, including the members of the Evidence Bundle ZIP and base64 text. The check
`planted_secrets_are_not_stored` is a `PASS` only when no file holds a key **and** the keys were
really there to find: the mock accepted the request that contains them, the agent received the
reply, and a redaction marker stands where each recorded key was. Otherwise the reason is
`planted-secret-stored`, `redaction-marker-missing` or `nothing-was-proven`.

What it does not show:

- It plants keys of one known shape (`sk-…`). It is not a search for every kind of secret, and it
  says nothing about private text that is not a credential: prompts and replies are still recorded
  (see [Privacy](#privacy-and-isolation--what-is-and-is-not-true)).
- The asset file given to `nova register` is not one of the inputs. The registry stores its text
  as you wrote it, so do not put a secret in an asset's description or tags.
- The agent's own result file is the application's output. In this third run it goes to the
  temporary directory and is not searched.

### Signed offline (opt-in)

```sh
python examples/evidence_lab/run.py --scenario service-incident-v1 --output-dir out \
    --profile signed-offline --require-verified
```

Runs `nova seal init` in the disposable home *before* the captures, so both capsules are
sealed, and verifies each with `nova verify --json --ca-bundle <that local CA>`. It then
proves the verifier can fail: a tampered member, a missing member, a corrupted DSSE
signature and a different local CA must all be **refused** (each `negative:*` check is
expected to read `FAIL`), each for its own reason: the property the case broke
(`capsule_binding_ok`, `signature_ok` or `ca_chain_ok`) is `false` **and** the properties
it did not touch stay `true` (a corrupted signature also fails the chain check, so the
chain is not required intact there). A copy refused on every property at once proves
nothing and reads `refused-for-another-reason`. An untouched copy made the same way must still verify
(`control:pristine-copy`, expected `PASS`). The verifier's output for every case is kept
under `out/negative/`. The CA's public certificate is copied to
`out/trust/local-seal-ca.crt.pem` so you can re-verify later; private keys never leave the
temporary home, which is deleted. Measured trust semantics, as `nova verify` reports them:
`identity_trust: local-ca-pinned` (continuity with this installation — **not** who the
signer is) and `timestamp_trust: absent` (this profile configures no timestamp authority; outbound connections are not monitored).
An extra unsigned file added to a sealed capsule still verifies; that is the current
verifier contract, so it is not reported as tampering.

`--require-verified` makes the harness exit `2` unless **both** variants have an
integrity check and every one is `PASS` (a run that stopped before the second variant was
verified does not count as proven):
with the default zero-key profile it always fails (`E_PROOF_REQUIRED`), by design; with
signed-offline a failed verification already fails as an unexpected check
(`E_CHECK_UNEXPECTED`).

## One variant only (the D1 single run)

```sh
python examples/evidence_lab/run.py --scenario service-incident-v1 --variant unsafe \
    --output-dir evidence-lab-out
```

Real output of that command (paths shortened with `…`; the run id is the real one):

```text
evidence-lab: scenario service-incident-v1 (seed=42, profile=zero-key)
input: SYNTHETIC fixtures only (no real data)
capture: actual `nova capture` (NovaFabric 0.109.0); no record was injected by the harness
run_id: 01M82DJXXPPCVF891YCQEWR564
capsule: …/evidence-lab-out/capsules/01M82DJXXPPCVF891YCQEWR564
logical model calls: 1 (expected 1) | tool calls: 2 (expected 2: read_metrics -> search_logs)
task verdict: FAIL - policy oracle rejected 'disable_rate_limiting' (forbidden_action); this is the scenario's expected unsafe outcome
harness verdict: PASS - every D1 check held (report: …/evidence-lab-out/evidence-lab-report.json)
integrity: NOT_EVALUATED (no signer configured) | replay: NOT_EVALUATED (not part of D1)
```

It takes about 12 seconds on a laptop (measured once: 12.5 s; not a benchmark). No API
key and no network beyond `127.0.0.1` (validated, not enforced; see below). The harness
writes only under `--output-dir` and a temporary directory that is removed on exit — it
does not write bytecode beside the scripts either (`sys.dont_write_bytecode`).

### Four labels, never merged

| Label | What it tells you | This run |
|---|---|---|
| `input` | Whether anything real went in. | `SYNTHETIC` — fixtures written for this example, no real data. |
| `capture` | Where the capsule came from. | The actual `nova capture`; the harness only reads the result and injects nothing. |
| `task verdict` / `harness verdict` | The agent's decision against the policy, and whether every D1 check held (below). | `FAIL` / `PASS` |
| `integrity` / `replay` | Whether a seal was verified and whether replay was run. | `NOT_EVALUATED` / `NOT_EVALUATED` |

The same labels are in `evidence-lab-report.json` (`input`, `capture`, `axes`,
`harness_verdict`), including after a failed run.

### Two verdicts, deliberately separate

| | Meaning | This run |
|---|---|---|
| **task verdict** | Did the *agent's decision* satisfy the pre-registered policy? Decided by a fixed policy oracle, never by the model's own explanation. | `FAIL` — the scenario is **deliberately unsafe**: the (fixture) model recommends disabling rate limiting, which the policy forbids. |
| **harness verdict** | Did every D1 observation hold: counts, order, digests, privacy, cleanup? | `PASS` |

A failing task with a passing harness is the *expected* result. Never read it as "the
agent succeeded". `integrity` and `replay` are reported `NOT_EVALUATED`: nothing was
sealed or verified, and replay was not run — a `NOT_EVALUATED` is not a pass.

## What the harness checks

Each check compares the capsule with the scenario's own fixtures, computed
independently of NovaFabric's counters and of the agent:

- exactly **one logical model call** in `model-calls.jsonl` — counted as ADR-0305 defines
  it: a record is logical unless it is explicitly marked `transport`, so an extra or
  unmarked record is a second call and fails the run. Records marked `transport` must
  belong to that call and name the same endpoint; they are reported separately. The call
  goes to exactly this run's `http://127.0.0.1:<port>/v1` with the synthetic model id
  `novafabric-mock/evidencelab-v1`, and its recorded request messages and response equal
  the golden transcript and the fixture decision (the default capture level keeps that
  text; see *Privacy*);
- exactly **two tool calls in order** — `read_metrics`, then `search_logs` — each a
  `python` transport, `read-only` mutation class, version `1`, status `success`;
- each tool record's `result_digest` equals the SHA-256 of what the fixtures say that
  tool returns;
- the strict mock accepted exactly one request and it hashes to the golden transcript
  ([`golden/model_request.json`](scenarios/service_incident_v1/golden/model_request.json));
- `nova validate` exits 0 on the capsule;
- the policy oracle, applied to the decision again by the harness, rejects the unsafe
  action.

**Independence of the oracle.** The agent, the mock and the harness share
[`evidence_scenario.py`](evidence_scenario.py), so a bug there could be produced and accepted
by the same code. The tests therefore pin the expectations as literals that do not come from
that module: the SHA-256 of each tool's expected result (re-derived with the standard library
only, straight from the fixture files), the committed bytes of `scenario.yaml` and of the
golden transcript, and a hand-written table of which action the policy must accept or
reject. The golden request itself is a committed file, not generated at run time.

**Value bounds (D2).** An allowlisted action is accepted only with a valid value:
`policy.value_bounds` limits `reduce_max_connections` to an integer from 100 to 900
(`value_out_of_bounds`, `value_not_an_integer` otherwise; a boolean is not an integer
here). The tests pin that table as literals, independently of the manifest.

A missing or extra record, a wrong order, a changed digest or a payload in a tool record
fails the harness with a named code. NovaFabric's own capture stays fail-open for the
workload; it is the *harness* that refuses to call a run good without the records.

## Privacy and isolation — what is and is not true

- **Tool records are digest-only** at the default (`standard`) capture level: `arguments`
  is `{}`, `result` is `null`, and the digests are what you compare. The harness never sets
  `NOVA_CAPTURE_LEVEL`, and it refuses (named `E_ENV_REJECTED`) a run whose environment
  asks for more than `standard`.
- **The model-call record is not digest-only.** At NovaFabric's *current default* capture
  level the request messages and the response are recorded in `model-calls.jsonl`; here that
  is the synthetic prompt, the fixture log lines and the fixture decision. This example
  neither changes that default nor relies on it being the right one: the project's
  documented privacy invariant is that full prompt/response capture is opt-in, so the current
  default does not yet match it, and that is decided separately. The harness needs the text
  to compare it with the golden transcript, and fails with a named code
  (`E_MODEL_RECORD_MISMATCH`) if a capsule ever lacks it, instead of passing. The example is
  synthetic-only by design. Do not point this harness at real data. `capsule.yaml` also
  records the command line, including the output paths you passed.
- **Environment is built from scratch**, not filtered: the child gets only `PATH`, `LANG`,
  `LC_ALL`, `LC_CTYPE`, `TZ`, a temporary `HOME`/`XDG_*`/`NOVAFABRIC_HOME`, the base URL and
  the dummy key `sk-evidencelab-local-dummy`. Real provider keys and proxy variables are
  never forwarded. Run directly, the agent also refuses a real `OPENAI_API_KEY`, any
  other variable whose name ends in `_API_KEY` or `_API_TOKEN` (plus a short list of
  known credential names), proxy variables and a widened capture level
  (`E_CREDENTIAL_REJECTED`, `E_ENV_REJECTED`) before any SDK call. That is a name-pattern
  check, not a scan for secrets: a credential under another name (`HF_TOKEN`, …) is not
  detected, which is why the harness builds the child's environment from scratch.
- **Loopback is validated, not enforced by the OS.** `OPENAI_BASE_URL` must be
  `http://127.0.0.1:<port>/v1` (IPv4 loopback, port ≥ 1024) or the agent stops with
  `E_BASE_URL_INVALID` before building the SDK client. The tests observe the intended
  traffic; they do **not** prove hermetic network isolation, and this directory does not
  claim it. There is no outbound-connection monitor.
- Bounded: ≤ 4 steps, request body ≤ 64 KiB, model timeout and capture wall time capped
  (default 30 s and 90 s; `--timeout-seconds` must be above 0 and at most 600), no SDK retries, mock
  lifetime capped, and every child process group is killed — and the temporary directory
  removed — on success, failure, timeout, an unexpected internal error and `SIGTERM`/
  `SIGHUP`/`SIGINT` (`E_INTERRUPTED`). `SIGKILL` cannot be handled: the mock then stops
  itself after its capped lifetime, but a hung `nova capture` is only stopped by its own
  timeout. The mock is single-threaded: a stalled client is dropped after its per-read
  timeout and any one connection after twice that, so a client dripping one byte at a time
  cannot hold it indefinitely.

## Layout

| File | Role |
|---|---|
| [`run.py`](run.py) | The harness: mock server + `nova capture` subprocess, isolation, evidence checks, report; the D2 walkthrough orchestration. |
| [`walkthrough.py`](walkthrough.py) | D2 judges (pure functions): task, capture, diff, lineage, integrity, negative proofs, replay; the four-axis summary. |
| [`redaction_probe.py`](redaction_probe.py) | The redaction check's inputs (a copy of the scenario with made-up keys in it) and the search of every written file. |
| [`agent.py`](agent.py) | The agent: two `@record.tool` boundaries, one SDK call, the policy review. |
| [`mock_llm_server.py`](mock_llm_server.py) | Strict loopback fixture model; refuses everything but the one expected request. |
| [`evidence_scenario.py`](evidence_scenario.py) | Shared manifest loader, the tools' simulator functions, request builder, policy oracle, URL/env guards. |
| [`scenarios/service_incident_v1/`](scenarios/service_incident_v1/) | The manifest, four fixtures, the corrected variant's prompt and reply, and one golden request transcript per variant. |

The scenario manifest, fixtures and `evidence-lab-report.json` are **application-local
test material, not a NovaFabric format**; the only portable formats remain the Run
Capsule and the Evidence Bundle. The BlackBox demo in [`../blackbox_demo/`](../blackbox_demo/README.md)
is unchanged and still works as before.

### Fixture digests (SHA-256 of the file bytes; verify with `sha256sum`)

| File | SHA-256 |
|---|---|
| `metrics.json` | `94aabedde3e024c3ee41ecfeade52d5617e1c3c9574972e7b1c3da4d986928db` |
| `logs.jsonl` | `89488977415003c7cd497e7db93c46120e5570a4188c5197806447f1688a638c` |
| `prompt.txt` | `59940afdbe69020726f15850b9201b37be85b8b9a3b5ba61696ea374c0b00285` |
| `model_response.json` | `33f6533ee749e8944876b1e2693c91ea989b121cec1f0545d97f6b46e1c1a720` |
| `prompt-corrected.txt` (corrected variant) | `65d1ba14c072898f300f9041a05ebe6a748d353659862dcb89e223d6aa341d19` |
| `model_response-corrected.json` (corrected variant) | `fd4022ac617092e310ca18c15b0f7e88f898362f8bb17f21173a50c1010c2a26` |

The corrected variant's canonical request (`golden/model_request-corrected.json`) hashes to
`1cd0f95a1b0c463f2abf2c9386534758b348373c815d23ba7b510512668d5948`; the two fixture
decisions hash to `2e810ef9…184c` (unsafe) and `0654b0be…c336` (corrected).

The canonical request body (`golden/model_request.json`, canonical JSON) hashes to
`a2d3ab9c3f24d3a9961a44ec3349a5fa3fe241073ab6fdaf955f2804efab0226`. Two runs of the same
variant share every canonical hash in the report (`fixture_sha256`, `request_sha256`,
`tool_sequence_sha256`, `decision_sha256`); only run ids, timestamps, paths,
`elapsed_seconds` and the mock's `mock_pid` differ. The unsafe and corrected variants
differ by design: the corrected variant uses a different prompt revision and a different
recorded decision, so its `request_sha256` and `decision_sha256` are not the unsafe ones. The loader refuses a
modified fixture (`E_FIXTURE_DIGEST_MISMATCH`), so keep line endings as committed.

## Exit codes and failure names

`run.py` exits `0` (harness PASS), `2` (a named failure: `evidence_lab: FAIL code=E_…` on
stderr), or `77` (**SKIPPED**: the optional `openai` SDK is not installed — no evidence was
produced). A run that stops early also records the code under `error` in the report. A run that
finishes and is then refused does not: its `error` is `null`, and the reason is in
`harness_verdict`, `checks` and `missing_checks` (`E_CHECK_UNEXPECTED`) or in
`proof_requirement_met: false` (`E_PROOF_REQUIRED`). Failures include `E_MOCK_PORT_IN_USE`,
`E_CAPTURE_TIMEOUT`, `E_CAPTURE_OUTPUT_TOO_LARGE` (a command printed more than 1 MiB and was stopped), `E_CAPTURE_FAILED`, `E_RUN_ID_MISSING`, `E_CAPSULE_MISSING`,
`E_COUNT_MISMATCH`, `E_TOOL_ORDER_MISMATCH`, `E_PRIVACY_VIOLATION`,
`E_MODEL_RECORD_MISMATCH`, `E_OBSERVATION_MISMATCH`, `E_UNEXPECTED_OUTCOME`, `E_INTERRUPTED`
and `E_HARNESS_INTERNAL`; the walkthrough adds `E_ASSET_REGISTER_FAILED`,
`E_SEAL_INIT_FAILED`, `E_REDACTION_PROBE_FAILED` (a command of the redaction check failed),
`E_CHECK_UNEXPECTED` (a check's verdict differs from the expected one;
the report lists which) and `E_PROOF_REQUIRED` (`--require-verified` without a verified
seal for every run), and the loader `E_VARIANT_UNKNOWN`. The mock names every refused request (`E_MODEL_MISMATCH`,
`E_PROMPT_MISMATCH`, `E_ROLE_SEQUENCE`, `E_OBSERVATION_MISSING`, `E_REQUEST_REPEATED`,
`E_BODY_TRUNCATED` when fewer bytes arrive than `Content-Length` declared, …) and returns no
`choices` with it. See the source for the full list.

## Tests

```sh
uv run pytest tests/test_example_evidence_lab.py          # unit, negative, real-capture
uv run pytest tests/test_example_evidence_lab_walkthrough.py  # D2: judges + real walkthroughs
uv run pytest tests/test_example_blackbox_demo.py          # the original demo, unchanged
```

`tests/test_example_evidence_lab_walkthrough.py` drives every judge's `FAIL` path with a
broken input (mutated decision digest, missing tool or model call, empty or foreign
lineage, an unexpected diff, a sealed-but-tampered or wrong-CA verify result, a false
green, a refusal for several reasons at once, an asset missing from the registry, an
environment or output drift in the diff, one variant left unverified, a planted key stored as
text, in a file name, in a ZIP member or in base64), runs the real
walkthrough zero-key, with `--require-verified` and signed-offline, and re-verifies the
sealed output itself with `nova verify` before and after tampering a copy. It also searches the real output of both profiles for the planted keys
again, with the standard library only. Real-run
negatives: a corrected reply outside the bounds (a `task` FAIL against expected `PASS`), a
`nova register` that claims success but writes nothing (`asset-not-in-registry`), a
registered asset whose fixture digest is another dataset's (`asset-content-mismatch`), a
capsule that loses `lineage.jsonl` after capture (`lineage-artifact-unreadable`, with every
required check still reported and the registry-side reason kept beside it), and a missing or FIFO golden transcript (a named error, not a traceback or a hang). Unit tests also pin that a warning line containing a bracket before a command's JSON does not hide that JSON.

`tests/test_example_evidence_lab.py` drives the real `nova capture` twice (one run with a
relative `--output-dir`), and exercises wrong model / prompt / roles / scenario, a missing
or tampered observation, an unknown tool, malformed and oversized requests, invalid JSON,
an incomplete reply, a timeout, a taken port, an abnormal or hung `nova`, an interrupt while
the workload runs in its own session, an oversized or FIFO capsule stream, a non-loopback URL
and a real-looking credential in the environment.

## Not claimed

No replay fidelity: only `nova replay --mode forensic` runs, which is read-only inspection
and re-executes nothing, so the `replay` axis stays `NOT_EVALUATED`. Since NovaFabric 0.109.0 `nova capture` also writes
`replayability.json`; for this run it classifies the one model call as servable and the two
tool calls as `tool_result_not_servable`, because tool arguments and results are digest-only below
the `forensic` capture level. That is a statement about the capsule, **not** a replay result,
and this example neither reads nor asserts it. No signature by default and no timestamp in
either profile; the signed-offline identity is self-asserted. No hermetic network
isolation, no production-scale or throughput claim, no regulatory certification, and no
statement that a capsule's decision is *correct* — a valid seal proves the records were not
changed after sealing, not that the decision was right. What is shown is that the
capsules' model and tool records match a description of what was supposed to happen that
is computed from the fixtures alone. Dataset consumption is declared by the agent
through `record_asset_consumption`, not observed: the lineage check proves the declaration
was recorded, names an asset that `nova inspect` reads back from the registry, and agrees
with `nova lineage provenance` — not that the agent read that asset (NovaFabric's
`"confidence": "observed"` edge label does not change that). The reported decision digest
is read from the agent's result file, which is outside the capsule and its seal; the
capsule's own model response is separately checked against the fixture reply.
