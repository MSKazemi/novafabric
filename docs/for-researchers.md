# For researchers

Using NovaFabric to make a computational result reproducible, reviewable, and citable — and
an honest account of what it does not solve.

---

## The problem this addresses

Reproducibility in conventional software rests on recovering the code, the inputs, and the
environment. Once a pipeline calls a hosted model or an external tool, that premise fails:
weights are updated without notice, provider behaviour drifts, tool responses vary between
invocations, and a scheduled HPC job rebuilds its environment on every allocation. Pinning
`requirements.txt` does not pin the model that answered.

A reviewer six months later cannot re-run your pipeline and obtain your numbers, and neither
can you. NovaFabric's response is to record the execution itself, as an artefact you keep.

## What a capsule gives a reviewer

Wrapping the command produces a directory holding the command line, the environment lock,
the model calls capture can see (model identifier, parameters, messages, token counts,
latency), tool invocations, the command's standard output and error, and a secret-scan
record (rule-based scanning for known key and token patterns). Capture does not copy your
input files into the capsule today.

```console
$ nova capture python experiments/run_benchmark.py --config configs/main.yaml
✓ Capsule written: ~/.novafabric/capsules/01HXAY7M5JZ8R7K4P9DPBYK2WX
```

A reviewer can then check the capsule. `validate`, `forensic` and `diff` only read what was
recorded, so they need no API key or network access. `mocked` replay **re-runs your command**.

**Checking evidence is not the same as re-running a workload.** `validate`, `verify`, the
`forensic` check and `diff` work offline and execute nothing from the capsule. `mocked` replay,
and experimental `intervention`, re-execute the workload: they can run external code, access the
network, incur costs and produce side effects. Neither is a sandbox, and neither is guaranteed
to work offline.

```console
$ nova validate <run-id>                      # schema-valid, secret-scan record present
$ nova replay  <run-id> --mode forensic       # inspect, execute nothing
$ nova replay  <run-id> --mode mocked         # re-run with the recorded responses
$ nova diff    <run-a> <run-b>                # what actually differed between two runs
```

`mocked` replay is the one that matters most for review: it re-runs the pipeline against
the recorded model responses from the capsule, and a served call is not sent to the provider
or billed. Since v0.105.0 that covers
OpenAI chat completions and Responses API calls and Anthropic messages (Anthropic: experimental, tested mostly against a stand-in SDK), sync or async,
streamed or not, and recorded MCP tool results; every other tool runs live (v0.104.0
served only synchronous, non-streaming chat calls). A model call that replay does not
intercept, such as one to a server on an unlisted host, also goes out live. So a mocked replay
can need network access or credentials, cost money and repeat side effects: run it in a
sandbox or against test credentials (`--hermetic`, experimental, Linux only, runs it without
network access). Re-running is not a determinism guarantee: anything the capsule does not
serve — tools, the clock, the filesystem — can still differ.

## A workflow for a paper artifact

**1. Capture the runs that produce every reported number.** One capsule per experiment.
Failed runs produce complete capsules too, with `status: failure` (`aborted` when a signal killed
the run) — keep them; the negative
results are part of the record.

**2. Register the assets you depend on** so the capsule references stable identities rather
than free text:

```console
$ nova register model-spec.yaml       # name@version, pinned to a git SHA
$ nova list
```

**3. Seal and export.** An Evidence Bundle can be checked offline. `sha256sum` and an `ed25519`
verifier check its file digests and signatures with no NovaFabric installed; `nova verify` runs
the full check:

```console
$ nova export-evidence ~/.novafabric/capsules/<run-id> \
    --key ~/.novafabric/keys/signing_key.pem --output evidence.zip
```

This property is deliberate. Evidence that can be checked only by the tool that produced it
is not evidence, and an artifact-evaluation committee should not have to install your stack
to believe your numbers.

**4. Publish the capsules alongside the paper.** They are plain directories: archive them in
Zenodo, figshare, or your institutional repository next to the code. Read them first: a
capsule holds prompts, replies and command output in full, and the secret scan finds only
known key formats.

**5. Record the lineage** if outputs feed each other, so the dependency graph between runs
and artifacts is explicit rather than implied by filenames:

```console
$ nova lineage provenance <run-id>       # what this run depended on
$ nova lineage blast-radius <run-id>     # what was derived from it
$ nova lineage replay-chain <replay-id>  # the captured run a replay goes back to
```

**6. Pin what a re-run must match, and export a FAIR research object** (**experimental**,
ADR-0164 P2). A *reproducibility receipt* binds the environment digest, seed(s), input-data
digest, code digest and optional workflow digest under one `bound_root`, plus your declared
`determinism_class`. The class is your own declaration and is labelled that way in the output;
nothing is re-run to measure it, and a verified receipt shows the recorded digests are intact,
not that the run reproduces. Anything you do not supply is listed in `receipt_incomplete` — it is
never filled in for you:

```console
$ nova science receipt build --capsule <run-id> --env sha256:<lockfile> \
    --data sha256:<inputs> --code sha256:<commit-tree> --seed 1337 \
    --determinism statistical --write
$ nova science receipt verify --capsule <run-id>
$ nova export-rocrate-science --capsule <run-id> --out ./crates --orcid 0000-0002-1825-0097
```

`export-rocrate-science` needs a capsule carrying the science-provenance facet (the
hypothesis→claim lineage, NF-321). It writes a Process Run Crate — or a Workflow Run Crate 0.5 when the receipt declares a
`workflow_digest` (override with `--profile`) — as `<run-id>.science.rocrate.zip`, over the
RO-Crate 1.1 carrier `nova export-rocrate` already produces, plus a `<run-id>.fair-binding.json`
record with the crate's metadata digest. The same capsule always produces the same bytes.

The receipt says *what would have to match*; it never re-runs anything and never claims the
run **is** reproducible (`reproducible_in_fact: null`). The workflow and code are referenced by
digest, not included, so a strict Workflow RO-Crate validator will flag the workflow entity as
contextual. The Provenance Run Crate profile (per-step records) is **planned**.

**7. Bind a lab experiment and its instruments** (**experimental**, ADR-0164 P3). When the
experiment ran in a self-driving lab, a cloud lab, by hand, or in simulation, record its
*declared* provenance next to the lineage: the protocol digest, the lab's job id, whether it was
`sim`, `real` or `hybrid`, the outcome digest, and one record per instrument (firmware digest,
calibration-record digest and timestamp, manufacturer reference). The experiment names its
instruments by their record digests, so swapping a firmware digest afterwards breaks the link:

```python
from novafabric.science.lab import attach_lab, build_instrument_record, build_lab_experiment

hplc = build_instrument_record(
    instrument_id="hplc-7", instrument_class="hplc",
    firmware_digest="sha256:<fw>", calibration_ref="sha256:<calibration record>",
    calibration_timestamp="2026-06-30T09:00:00Z", manufacturer_ref="https://ror.org/<id>",
)
experiment = build_lab_experiment(
    lab_kind="self_driving", protocol_ref="sha256:<protocol>", run_id="sdl-job-001",
    sim_to_real="real", outcome_digest="sha256:<outcome table>",
    instrument_refs=[hplc.record_digest], started_at="2026-07-15T09:30:00Z",
)
capsule = attach_lab(capsule, experiment, [hplc])
```

```console
$ nova science lab show --capsule <run-id>
$ nova science lab verify --capsule <run-id>
$ nova science instrument show --capsule <run-id>
```

`lab verify` fails when an instrument reference resolves to no record, an instrument was
calibrated after the experiment started, a digest no longer re-derives, the block names a
`capsule_root` other than the science root the capsule records, or the block names an
unknown `lab_kind`. It checks that your declarations are *coherent*, not that the experiment
was sound (`verdict: null`). NovaFabric never talks to the lab or the instrument, and the
blocks refuse telemetry, raw readings, or credentials outright — record the digest of a
calibration record or data stream, never its contents.

## Artifact-evaluation badges

Most committees assess roughly the axes below (ACM's terminology; other venues differ in
wording, less so in substance). NovaFabric helps with some and not others — the third column
is the honest part.

| Axis | What is asked | Where NovaFabric helps |
|---|---|---|
| **Available** | Artifact is archived with a DOI | Not its job — use Zenodo/figshare. Capsules are ordinary directories and archive cleanly. |
| **Functional** | Documented, consistent, complete, exercisable | Strong. A capsule *is* the documented execution, and `nova validate` reports a capture that stopped part way and record lines that cannot be read. It cannot show an event that was never recorded. |
| **Reusable** | Others can repurpose it | Helps. The environment lock and registered assets state what a reuser must reproduce. |
| **Results Reproduced** | An independent party obtains the results | Partial, and this is the honest limit. `mocked` replay re-runs the pipeline against the recorded model and MCP responses; anything not served from the capsule (other tools, the clock, the filesystem) runs live, so a completed replay alone shows little; a `faithful` verdict (`--require-faithful`, experimental) shows that the checks that decide the verdict matched given those responses, not that the pipeline is deterministic. It does **not** demonstrate that a fresh call to the live model would produce them again — see below. |

## What this does not solve

Stated first rather than last, because a reproducibility tool that oversells is worse than
none.

**Byte-exact replay against a hosted model is not offered.** It would require a deterministic
environment and a per-call seed that hosted endpoints do not provide. The `exact` check only reports whether
a byte-exact re-run would be possible, which is realistic for a local or on-prem model. The `semantic` check does not re-execute and calls
no model: it scores the text similarity of the recorded responses to each other on a 0.0–1.0
scale. If you have seen "deterministic replay"
advertised for hosted models, read the fine print — including ours.

**A capsule does not make a result correct.** It records what happened. A faithfully captured
run of a flawed experiment is a faithful record of a flawed experiment.

**Capturing is not controlling.** NovaFabric does not fix your seeds, your data splits, or
your evaluation protocol. It records what they were.

**The formats are not frozen.** Capsule and Evidence Bundle schemas change until the v1.0
freeze — additively, with old capsules remaining readable, but they move. Pin a version for a
long-lived artifact and state it in the paper.

**No certification of anything.** See [Standards and specifications](standards-conformance.md)
for the full list of what is and is not claimed.

## Citing NovaFabric

The system and its evaluation are described in the paper
[*NovaFabric: Tamper-Evident, Replayable Evidence for Autonomous AI Agent Runs*](https://arxiv.org/abs/2609.12582)
(arXiv:2609.12582, 2026) — cite it for the design and the measured results.

A companion technical report with no new experiments,
[*NovaFabric: A Black-Box Recorder for AI Agents with Sealed, Replayable, Diffable and Auditable Runs*](https://arxiv.org/abs/2610.34594)
(arXiv:2610.34594, 2026), describes the architecture of NovaFabric v0.107.0.

The repository carries a [`CITATION.cff`](../CITATION.cff), so GitHub's "Cite this
repository" button produces BibTeX and APA directly. When you used the software, also cite the
**version you used** —
behaviour changes between releases, and a citation without a version is not reproducible
either.

The software has no DOI yet; until one appears in `CITATION.cff`, cite the repository URL
and the exact version, e.g. `novafabric 0.129.0`. `nova --version` also prints the commit a
release build was made from, `novafabric 0.129.0 (build <commit>)`; a release candidate and the
release cut from it share a version, so cite the commit too when it matters. A source checkout
shows its git commit labelled `not a release build`: do not cite that as a release.

### Erratum to arXiv:2609.12582v1 — Replay evaluation (RQ1)

Version 1 of *NovaFabric: Tamper-Evident, Replayable Evidence for Autonomous AI Agent Runs* reported "no live model call observed in 10/10 scenarios" for mocked replay, and that two tool-using workloads completed.

**The reported absence of live model calls is withdrawn.**

Re-examination of the retained capsules, replay records and evaluation harness established that:

- None of the ten replays completed successfully. Two did not execute a workload, and the remaining eight were stopped at the 300-second time limit.
- All 28 recorded model calls targeted a local Ollama server, and none contained a recorded response that the evaluated replay engine could serve.
- Whether the eight timed-out replays reached a live model was not independently measured: no replay result was written for them, and nothing else observed the model endpoint.
- The evaluation harness classified the observed exit statuses and timeouts as successful outcomes. Consequently, its reported 10-of-10 result did not establish model-response substitution or the absence of live model calls.

This was a defect in our evaluation methodology.

Version 2, dated 10 December 2026, withdraws the unsupported claim and presents a separate, later evaluation with its own experimental scope and limitations in Section 4.3.

Readers should refer to and cite the revised version:

https://arxiv.org/abs/2609.12582v2

Section 3 of version 2 states that replay does not write a new capsule. In v0.101.0, experimental intervention replay can produce a minimal counterfactual capsule. Intervention replay was not evaluated in the paper.

## Working with us

Research use is the case this project was built for, and the feedback loop is short:

- **A capsule that fails to validate, or a replay that diverges unexpectedly, is a bug** —
  and a valuable report. [Open an issue](https://github.com/MSKazemi/novafabric/issues/new/choose).
- **If a field you need for your discipline is missing from the schema**, say so before the
  v1.0 freeze. The schema is additive and optional-first specifically so domain fields can be
  accommodated, and the [v1.0 discussion](https://github.com/MSKazemi/novafabric/discussions)
  is open now. Arguments made there carry real weight; after the freeze they carry much less.
- **If you publish using NovaFabric**, we would like to know — both to link the work and
  because how it is actually used in a discipline is the best available guide to what to
  build next.

## See also

- [Getting started](getting-started.md) · [Concepts](concepts.md)
- [Benchmarks](benchmarks.md) — measured overhead, each number with its command and hardware
- [Standards and specifications](standards-conformance.md) — what is implemented and what is not claimed
- [Assurance cases](assurance-cases.md) — conformance receipts, never verdicts
- [Prove a run to an auditor](tutorials/prove-a-run-to-an-auditor.md)
