# Evidence Explorer: a static, synthetic page for inspecting run evidence

**Status: experimental source, not published.** The page builds and runs from disk today. No
Hugging Face Space exists for it and nothing has been uploaded anywhere. Creating or updating a
Space is a separate, explicitly approved action by the project owner.

Two **synthetic** runs of a toy agent (an invented SKU-stock question; no model, no network, no
real data) shown as one self-contained HTML page:

1. A step timeline of each run, built from real `tool-calls.jsonl` records.
2. A structural diff with the first observable divergence.
3. An evidence glossary.
4. A checksum lab: the browser recomputes the SHA-256 of Run A's `tool-calls.jsonl` and compares
   it with the digest recorded inside the **signed** statement; one edit makes it mismatch.
5. Verbatim transcripts of the real `nova verify` (untouched capsule: exit 0; one-byte edit:
   exit 1) and `nova diff`, plus the commands to reproduce them.

The page needs no server, no login, no Hugging Face account and no network: open
`space/index.html` from disk. The data is inlined, and a Content-Security-Policy of
`default-src 'none'` blocks any request.

## What it is not

- **Not a signature verifier.** The browser compares a SHA-256 checksum only. It does not check
  the ECDSA P-256 DSSE signature, the signer, a timestamp or the Merkle log. In the tampered
  transcript the signature still verifies; the per-file evidence binding is what fails. For a
  browser check of a real Evidence Bundle, see [`docs/browser-verifier/`](../../docs/browser-verifier/README.md)
  (experimental); for everything else use `nova verify`.
- Not evidence about any real agent, model or dataset. The seal key is a throw-away local key
  (identity `self-asserted`).
- Not affiliated with or endorsed by Hugging Face, and not certified by anyone.

## Layout

| Path | Purpose | Published? |
|---|---|---|
| `space/README.md`, `space/index.html` | The static Space (`sdk: static`, `app_file: index.html`) | the only two candidates |
| `template/index.template.html` | Page source with a `__FIXTURES_JSON__` placeholder | no |
| `fixtures/fixtures.json` | Generated fixtures (also inlined into `index.html`) | no |
| `tools/synthetic_agent.py` | The toy agent: three read-only `record.tool` calls | no |
| `tools/build.py` | Runs the real CLI in an isolated sandbox and renders the page | no |

## Rebuild and check

```bash
python examples/hf-static-space/tools/build.py all     # real capture, seal, verify, diff
# NOVA_SPACE_BIN_DIR=<dir with a `nova`> builds with that CLI instead of the one beside python
pytest tests/test_example_hf_static_space.py
python -m http.server 8765 --bind 127.0.0.1 --directory examples/hf-static-space/space
```

The builder gives the sandbox a minimal environment of its own (`HOME`, `NOVAFABRIC_HOME` and
the audit log; no ambient `NOVAFABRIC_*` or `HF_TOKEN`), so it cannot touch a real capsule
store, and it refuses to write fixtures that contain a host path. A rebuild produces new run
ids and timestamps; the structure, answers and exit codes are what the test pins.

Embedded in the page: `tool-calls.jsonl`, `trace.jsonl` and `outputs/stdout.txt` of each run, and
the signed `evidence_digests`. Left out on purpose: `env.lock`, `capsule.yaml`,
`redaction-proof.json` and every `.seal/` file, which carry host, path and certificate detail.

## What was checked, and how

- **Viewed** in headless Chrome at 375 px and 320 px wide (2026-12-18): the page reflows to one column, and
  the document's scroll width equals its client width at both, so there is no horizontal scroll.
  This was a one-off manual pass, not a repeatable test: the repository has no browser harness for
  it. Dark mode, a screen reader, touch and other browsers were **not** checked.
- **Asserted by the test** (`tests/test_example_hf_static_space.py`, text only): the viewport meta
  tag, no fixed width above 375 px, no `nowrap` or forced horizontal scroll, long tokens may wrap, and
  every external link is on an allowed host (github.com, novafabric.ai, arxiv.org, huggingface.co). The test never
  fetches a link, so it does not prove that a link resolves.

## Reproduce the tamper detection with the CLI

Both recipes set `NOVA_CAPTURE_LEVEL=forensic`, as the builder does. Without it a tool record holds
digests and no result, so there is no stock count to change: the edit does nothing and `nova verify`
passes. Payload capture stores what the tools receive and return, which here is invented data.

```bash
export NOVA_CAPTURE_LEVEL=forensic    # record tool arguments and results
nova seal init
DEMO_SOURCE=fresh nova capture -o caps/a -- python tools/synthetic_agent.py
nova verify caps/a/<run-id>                                  # exit 0
# change one value ("on_hand":0 -> "on_hand":9) in tool-calls.jsonl, then:
nova verify caps/a/<run-id>                                  # exit 1: Evidence binding FAIL
```

## Reproduce with an Evidence Bundle

*Experimental, like the example.* Run it from the repository root, with NovaFabric installed.
It uses a temporary folder for the store and the keys, so yours are not touched. The export
signs with a local Ed25519 key, and `--public-key` makes `nova verify` accept that signer only.
The last command is expected to exit 1.

```bash
demo=$(mktemp -d)
cp examples/hf-static-space/tools/synthetic_agent.py "$demo"
cd "$demo"
export NOVAFABRIC_HOME="$demo/home"
export NOVA_CAPTURE_LEVEL=forensic    # record tool arguments and results
nova init
nova seal init
DEMO_SOURCE=fresh nova capture -o caps/a -- python synthetic_agent.py
nova export-evidence caps/a/* --key home/keys/signing_key.pem --output run-a.zip
nova verify run-a.zip --public-key home/keys/signing_key.pub.pem      # exit 0

# Change one stock count inside a copy of the bundle.
python - <<'PY'
import zipfile

with zipfile.ZipFile("run-a.zip") as bundle, zipfile.ZipFile("tampered.zip", "w") as copy:
    for item in bundle.infolist():
        data = bundle.read(item)
        if item.filename == "run-capsule/tool-calls.jsonl":
            data = data.replace(b'"on_hand":0', b'"on_hand":9')
        copy.writestr(item, data)
PY
nova verify tampered.zip --public-key home/keys/signing_key.pub.pem   # exit 1
```

An Evidence Bundle holds a copy of the **whole** capsule, including `env.lock` and
`capsule.yaml`, which name this machine's paths. Keep it local; it is not part of the page.

## Publication checklist (every step needs separate approval)

Upload set, exactly: `space/README.md` and `space/index.html`. No scripts, no `fixtures/`, no
`.seal` files, no keys.

Before asking: run the test file above, check the page at 375 px and at desktop width, read both
files once for claims and links, and confirm each link resolves (github.com/MSKazemi/novafabric,
novafabric.ai, arxiv.org, huggingface.co). After approval the owner creates a public **Static** Space on their own
Hugging Face account and uploads those two files. The Space card's `license` field is a standard
Hub card field but is not on the Space configuration reference page; confirm the Space accepts it
at upload.

## Licence

Apache-2.0, like the rest of the repository. The fixtures are produced by the product itself from
the invented data in `tools/synthetic_agent.py`; nothing is copied from another project.
