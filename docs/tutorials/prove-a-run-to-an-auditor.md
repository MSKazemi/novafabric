# Prove a recorded agent run has not been edited, six months later

**~20 minutes.** By the end you will have a signed, portable record of an agent run
that a sceptical third party can verify on their own machine — with no access to your
infrastructure, no running server, and no network.

This is the scenario NovaFabric exists for. Everything else in the docs is
mechanism; this is the point.

---

## The situation

It is March. An AI agent made a decision that someone is now questioning — a
declined application, a flagged transaction, a mis-triaged incident. The run
happened in September.

You are asked, in some form:

> *"Show us exactly what the system did, prove the record has not been edited,
> and demonstrate that you would get the same result again."*

Your tracing backend sampled most of it away. What survived is rows in a database
you control — which is precisely why it does not settle the question. **Evidence
that only you can produce, from a system only you can write to, is not evidence.**

What follows produces something better.

---

The whole walkthrough, at a glance:

```mermaid
sequenceDiagram
    autonumber
    participant Eng as Engineer
    participant Nova as NovaFabric
    participant Arc as Archive
    participant Aud as Auditor
    Eng->>Nova: nova capture -- python triage_agent.py
    Nova-->>Eng: Run Capsule, sealed as it is written (.seal/)
    Eng->>Arc: tar the capsule and forget it
    Note over Eng,Aud: six months later
    Aud->>Eng: "Show us exactly what the system did"
    Eng->>Arc: restore the capsule
    Eng->>Nova: nova verify · nova validate
    Eng->>Nova: nova export-evidence --key signing_key.pem
    Nova-->>Eng: Evidence Bundle (ZIP)
    Eng->>Aud: hand over the bundle
    Note over Aud: digests + signatures: stock tools<br/>full check: nova verify
```

## 0. Once: give NovaFabric a signing key

Sealing is **opt-in**: a capsule is only signed when a `novaseal.yaml` exists in your
NovaFabric home when the run is captured. Set it up once, before September:

```bash
mkdir -p ~/.novafabric   # does not exist yet on a new machine
openssl ecparam -name prime256v1 -genkey -noout \
  | openssl pkcs8 -topk8 -nocrypt -out ~/.novafabric/seal.key
openssl req -new -x509 -key ~/.novafabric/seal.key -out ~/.novafabric/seal.crt \
  -days 3650 -subj "/CN=triage-agent evidence"

cat > ~/.novafabric/novaseal.yaml <<'EOF'
profile: local
key_path: ~/.novafabric/seal.key
cert_path: ~/.novafabric/seal.crt
EOF

# Also once: the Ed25519 key that signs Evidence Bundles in step 5
nova init        # writes ~/.novafabric/keys/signing_key.pem
```

This is a self-signed key for the walkthrough; [key management](../novaseal-key-management.md)
covers cloud-KMS keys and certificates issued by your own CA. Without this step the
capsule below is still written and still verifiable as a folder, but it is **not
signed**, and `nova verify` will say so.

## 1. Capture the run — September

Nothing about your application changes. You wrap the command:

```bash
nova capture -- python triage_agent.py --input incident-4471.json
```

```console
✓ Capsule written: ~/.novafabric/capsules/01KZ9VZPFQB95A63AAMD2TC7XD
  (run_id=01KZ9VZPFQB95A63AAMD2TC7XD)
```

That directory is the whole artifact:

```
01KZ9VZPFQB95A63AAMD2TC7XD/
  capsule.yaml          ← the run manifest: id, status, timing, exit code
  trace.jsonl           ← the execution span tree
  model-calls.jsonl     ← each captured model call, OTel GenAI semconv
  tool-calls.jsonl      ← tool calls seen by the MCP hook or a framework adapter
  env.lock              ← the exact environment: packages, versions, platform
  redaction-proof.json  ← a secret-scan record: what the scan found and redacted
  lineage.jsonl         ← what this run consumed and produced
  outputs/              ← the command's stdout and stderr
  inputs/               ← created empty; capture does not populate it
```

The files your command reads and writes are not copied into the capsule. If one of them is
part of the answer, archive it next to the capsule.

**Two properties matter for what comes next.** It is a plain folder, so you can
`tar` it and put it in the same archive as everything else you retain. And it is
complete on failure too — a crashed run produces a capsule with
`status: failure` (`aborted` if a signal killed it) and an `error` block, which is usually the run someone asks
about.

> **Prompts and responses are in the capsule.** For a Python workload, each captured
> model call's request messages and response text are written to `model-calls.jsonl`
> — on your machine, after the built-in secret scan (known API-key and token formats,
> not every possible secret — see [what it does not catch](../faq.md#what-does-the-secret-scan-not-catch);
> PII masking is a separate opt-in). Nothing is sent anywhere. A capsule missing its
> `redaction-proof.json` is **invalid** and cannot be exported.

## 2. It is sealed as it is written

A folder you can edit proves nothing. Because step 0 configured a key, the capture
already signed the capsule: a DSSE signature over the manifest, which carries a
SHA-256 for every file, plus an entry in a local Merkle log whose inclusion proof
travels inside the capsule (`.seal/`). Nothing to remember, no batch job that might
not run. The signing step alone takes about 7 ms with a local key; hashing the files and
a timestamp add to that ([benchmarks](../benchmarks.md#2-novaseal-signing-latency)).

Now a change to any file the seal covers, even one byte, makes `nova verify` fail. A file
added later is listed as not covered and fails only with `--strict`, and whoever holds the
signing key can seal an edited copy again.

For evidence that must survive a dispute about *when* it existed, add a `tsa_url` to
`novaseal.yaml` so each seal gets an RFC 3161 timestamp from a third party rather
than from your clock (opt-in; see [NovaSeal configuration](../novaseal-configuration.md)).

## 3. Archive it — and then forget about it

```bash
tar czf incident-4471-run.tar.gz \
  -C ~/.novafabric/capsules 01KZ9VZPFQB95A63AAMD2TC7XD
```

Put it wherever you keep records. **There is nothing to keep running.** No
database to migrate, no server whose EOL matters, no vendor whose pricing or
existence you now depend on. That is the whole design.

---

## 4. March: answer the question

### "Show us exactly what the system did"

```bash
tar xzf incident-4471-run.tar.gz
nova validate 01KZ9VZPFQB95A63AAMD2TC7XD
```

```console
✓ Valid capsule: 01KZ9VZPFQB95A63AAMD2TC7XD  status=success
```

Then read it. `trace.jsonl` is the span tree; `tool-calls.jsonl` is what the agent
actually called and what came back. These are line-delimited JSON — `jq` works,
and so does a spreadsheet. **Deliberately not a proprietary format**, because a
format only your tool can read reproduces the original problem.

### "Prove the record has not been edited"

```bash
nova verify 01KZ9VZPFQB95A63AAMD2TC7XD
```

```console
  ✓ Signature (DSSE ECDSA P-256): OK
  ⊘ Timestamp (RFC 3161): NOT PRESENT (no tsa_url configured, or TSA unavailable) — no trusted time
  ✓ Merkle log inclusion: OK
  ✓ Manifest binding (capsule.yaml == signed payload): OK
  ✓ Evidence binding (per-file sha256): OK
```

Verification needs no network, no server, and no NovaFabric account. The auditor can
run it on their own laptop: the Merkle inclusion proof is carried in the capsule, so
your log is not needed. Change one byte of `outputs/stdout.txt` and the evidence
binding fails, with a non-zero exit.

**Who signed it is a separate question.** Run as above, verification checks the
signature against the certificate stored *in* the capsule: it proves the record is
unchanged since that key signed it, not whose key it was. To bind the signature to
your organisation, sign with a certificate issued by a CA the auditor trusts and have
them pass it: `nova verify … --ca-bundle your-ca.pem` (experimental; a self-signed
signing certificate like the one in step 0 is rejected there by design).

A known signer can still seal an edited copy again. To rule that out, the auditor needs
something the signer does not control: a time from a third-party TSA (`tsa_url`, checked
with `--tsa-ca-bundle`) or a digest of the seal they received when the run happened.

In the local dashboard (`nova serve`), Runs → **Integrity** → **Verify seal** shows the
same checks one row at a time, each with its status in words (a self-asserted signer reads
*not established*, not passed) and the offline `nova verify` command to hand the auditor
(experimental; see [Dashboard — per-check verification](../dashboard.md)).

### "Demonstrate you would get the same result again"

```bash
nova replay 01KZ9VZPFQB95A63AAMD2TC7XD --mode forensic
```

```console
✓ Replay written: /home/you/.novafabric/replays/01KZ9VZX0A9KAXGDNP42QJF0Y4
  (replay_id=01KZ9VZX0A9KAXGDNP42QJF0Y4  mode=forensic)
```

`forensic` is read-only: no network, no subprocess, nothing re-executes. It
reconstructs what happened from the record. Use it when the environment must not
be touched.

`mocked` goes further — it **re-runs the command** with the recorded model responses on
the supported surfaces served from the capsule, so those calls are never sent live and the
original model need not exist any more. Two limits matter for this question. **Tools run live**
unless replay serves their surface, against today's systems. Since **v0.105.0** recorded MCP
`call_tool` results and functions declared with the experimental `record.tool` are served
from the capsule and the replay reports the Python socket connections it made
([ADR-0300](../architecture/replay-modes.md#the-mocked-replay-contract-adr-0300-adr-0304));
since v0.106.0 so are Google ADK and OpenAI Agents SDK tools passed through NovaFabric's
tool seams, and since v0.109.0 LangChain / LangGraph tools and Agents SDK function tools
you did not wrap (all experimental). Every other tool runs live; in v0.104.0 and earlier
every tool call ran live. And only the supported model surfaces are served from the
capsule: OpenAI and Anthropic SDK calls and, experimental, Ollama, AWS Bedrock `Converse`
and other model-provider hosts in the URL registry — see the
[release scope](../architecture/replay-modes.md) and
[support matrix](../architecture/replay-modes.md#support-matrix). A strict replay refuses,
before anything runs, a capsule holding a recorded model call it cannot serve; under
`--permissive` such a call runs live and is counted in `model_calls_live` when it goes
through `httpx`, `requests` or `urllib3`. A call the capture never recorded (a raw
socket) in the replayed Python process or a Python child is seen only as a network
connection: past loopback it fails a strict replay (`unserved_network`), to loopback it is
only counted. Only IPv4/IPv6
`connect` calls on Python sockets are seen: connections native code opens itself (`grpcio`),
Unix sockets (named as a gap) and DNS lookups are not, so a zero count does not
show that nothing reached the network. `--hermetic` (experimental, Linux) runs the replay
without network access. A non-Python child process is not observed: the replay reports it in
`child_processes_unobserved`, and `--hermetic` contains it.
So `mocked` answers "given the same model replies, does the code take the same
path?" — only as far as its tools behave as they did in September.

To show what changed between two executions, capture the same input again and diff
the two capsules:

```bash
nova capture -- python triage_agent.py --input incident-4471.json
nova diff 01KZ9VZPFQB95A63AAMD2TC7XD 01KZB2C8M3Q4R5S6T7V8W9X0YZ
```

A structural diff, not a metric comparison — *what changed in the execution*: model
calls paired in order, tool calls by name and arguments, environment and outputs.

### Package it for someone who has never heard of NovaFabric

```bash
nova export-evidence 01KZ9VZPFQB95A63AAMD2TC7XD \
  --output incident-4471-evidence.zip --key ~/.novafabric/keys/signing_key.pem
```

An Evidence Bundle: a ZIP with a copy of the capsule (its `.seal/` included), its
lineage edges, the JSON schemas, in-toto DSSE attestations signed with the Ed25519
key `nova init` created, and a `manifest.json` with a SHA-256 for every file plus
the verification recipe ([full list](../architecture/sealing-and-verification.md#what-is-in-the-bundle)).
Hand over the file, and send `signing_key.pub.pem` separately, over a channel they trust: the
keys inside the bundle do not show who signed it. They can then
[check it without NovaFabric](../verify-a-bundle-with-stock-tools.md), or with
`nova verify incident-4471-evidence.zip --public-key signing_key.pub.pem`.

---

## What this does *not* prove

Being precise here matters more than in most docs, because someone may rely on it.

- **It does not prove the decision was correct.** It shows what capture recorded the
  system doing, not that it should have done it.
- **It does not make you compliant** with the EU AI Act, ISO 42001, GDPR, or
  anything else. It produces evidence that *supports* those workflows. The
  exporters map captured facts into a required shape; they do not certify.
- **It attests only that the capsule is unmodified since signing.** It says
  nothing about whether the inputs were honest or the environment was already
  compromised — and a key holder can sign a false record.
- **It does not prove the record is complete.** Capture records what it is wired to
  see: hooked model SDKs, MCP tool calls, adapters, stdout/stderr and the
  environment. Work the agent did through other channels is not in the capsule.
- **A `mocked` replay is not a fresh run.** It serves the recorded model responses,
  but tools run live. It cannot tell you what today's model would say, and it is
  only as faithful as the tools are stable.

Claiming more than this is exactly the overclaiming the project is built to make
impossible.

---

## Where to go next

- [Concepts](../concepts.md) — the replay modes in depth, and when each is honest
- [Architecture](../architecture.md) — the design invariants behind these guarantees
- [Benchmarks](../benchmarks.md) — the cost of capture and sealing, reproducibly
- [Comparison](../comparison.md) — when a different tool is the right answer

**Does your organization run workloads like this?** Freezing the v1.0 capsule
format requires three independent
[design-partner](../governance/design-partners.md) sign-offs, and the format is not
frozen yet. If you would have to live with this format, this is the moment your
input changes it.
