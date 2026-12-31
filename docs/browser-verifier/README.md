# Offline browser verifier for Evidence Bundles (experimental)

[`bundle-verifier.html`](bundle-verifier.html) is one static page that checks an Evidence
Bundle without installing NovaFabric. Download the file, open it from disk, choose the bundle
`.zip`, and give the signer's public key if you have one. It loads and sends nothing: its
Content-Security-Policy is `default-src 'none'`.

It needs a browser with Ed25519 in WebCrypto and `DecompressionStream("deflate-raw")`
(recent releases of Chrome, Edge, Firefox and Safari have both). Without them it answers
**NOT VERIFIED**. The automated tests run the page's script under Node 22+, not in a browser.

## Get the page and check it

From v0.114.0 on,
`.github/workflows/release.yml` attaches two files to the GitHub Release, taken from the tagged
commit: `bundle-verifier.html` and `bundle-verifier.html.sha256`, one line `<hex>  bundle-verifier.html`.

```bash
gh release download vX.Y.Z --repo MSKazemi/novafabric \
  --pattern bundle-verifier.html --pattern bundle-verifier.html.sha256
sha256sum -c bundle-verifier.html.sha256    # prints: bundle-verifier.html: OK
```

The `.sha256` file is not signed. It comes from the same release as the page, so it catches a
corrupted or swapped copy of the page, not a compromised release. For the strongest check,
compare the hash with one you obtained separately (for example, one you recorded when you first
reviewed the page). For earlier releases, take the file from the tag in the repository and hash it
yourself.

## What the answers mean

| Page | `nova verify <bundle>.zip` | Meaning |
|---|---|---|
| PASSED | PASSED | Every file is covered by a signature and matches |
| PASSED: signed content only | same | An older bundle: some files are signed by nothing, and are listed |
| PASSED … PARTIAL hand-over | PASSED — PARTIAL hand-over | The bundle's signed `selection.json` names runs in scope that it does not hold. They are listed |
| FAILED | FAILED, or an error | At least one check did not hold |
| NOT VERIFIED | no equivalent | The page could not run a check. This is not a pass |

Without a trusted key the page says **Signer NOT checked**: the signatures verify under the key
shipped inside the bundle, which shows internal consistency and not who made it. Get the
signer's public key from the signer through a channel separate from the bundle.

## What it checks

The same recipe as `nova verify <bundle>.zip` without `--tsa-ca-bundle`: artifact digests,
missing, unlisted and duplicate members, `manifest_hash`, DSSE Ed25519 signatures, the run,
lineage, redaction and energy subjects against the bundle's own files, the manifest's run
claims, the `derived/` files a run statement signs as carried, and the signed members
statement, whose own manifest entry must not contradict the signed entries of the same key. A bundle needs at least one verified run statement, and each certificate in it must
be one PEM public key and nothing else.

It also reads `selection.json` (experimental), which
[`nova evidence export-selection`](../cli-reference.md#nova-evidence-export-selection-experimental)
writes: the counts and lists must agree with each other and with the runs the bundle signs. A page
released before this file existed answers PASSED and does not say the bundle is
partial. A bundle without the file says nothing about what was left out. Who exported, and under
which authority, is shown as "Stated by the exporter, not checked".

The page from an earlier release (v0.111.0 to v0.122.0) does not check the redaction or energy
subjects or the carried files, and does not require a run statement, so it can answer PASSED on
a bundle `nova verify` fails. Use a newer page, or `nova verify`.

It also fails, as `nova verify` does, a bundle holding a capsule whose capture stopped part way
(`metadata.capture_incomplete` in a capsule copy's `capsule.yaml` or signed manifest; since v0.124.0,
v0.122.0 and earlier check this in neither). The page reads only the block-style `capsule.yaml`
NovaFabric writes: for one with comments, flow or block-scalar values, tags or merge keys it
answers NOT VERIFIED.

Both verifiers fail a bundle in which a JSON object they read names a key twice (`manifest.json`,
an envelope or its statement, `selection.json`, a redaction proof, a capsule's sealed manifest):
two readers could keep different values. A sealed manifest holding an integer too long to read also
fails. A page from an earlier release checks neither in the sealed manifest.

A bundle must also have **exactly one reading**, in both verifiers: every byte belongs to a
listed member or to the ZIP index, there is no ZIP comment, each member's header agrees
with that index, and the index marks no member as a link or another special file or gives it a setuid, setgid
or sticky mode. Every member name is a plain relative path, with no empty, `.` or `..` part.
NovaFabric writes bundles this way. If another tool has rewritten one (for example by unzipping and
zipping it again), verification fails: export the bundle again.

Both verifiers also **warn**, without failing, when two member names differ only in letter case,
Unicode form or a trailing dot or space, or use `\` for `/`: macOS and Windows can unpack such a
pair onto one file. They warn too about a name whose `\` would lead a Windows tool out of the
folder. A capsule made on Linux may hold such names.

So a changed byte can leave a bundle verifying, when it changes no member's name, content or
file type. That covers these index fields, which no header repeats: the version and system
that wrote the archive, the disk number, the text-file flag, the DOS attributes and the file
permissions (other than setuid, setgid and sticky). It also covers bits of a compressed stream that do not change what it unpacks
to. Verification says nothing about any of these.

It does **not** check RFC 3161 timestamps, Sigstore or Rekor entries, certificate chains or
revocation, NovaSeal seals inside the capsule copy, custody or admissibility blocks, JSON
Schema conformance, or whether the captured content is true. Use `nova verify` for timestamps.

It applies the [parse limits](../cli-reference.md) of `nova verify`.

It refuses, as NOT VERIFIED, what `nova verify` may accept: bundles over 256 MiB, ZIP64
archives, compression other than store or deflate, non-integer numbers in hashed JSON,
unfamiliar ZIP name encodings, and a `capsule.yaml` in a form it does not read.

## Threat model

- **Whoever sends the bundle must not send the verifier.** A modified page can print any
  verdict. Take the page from a release or repository you trust and compare its SHA-256 (see
  [Get the page and check it](#get-the-page-and-check-it)). The page is not signed.
- **The bundle is hostile input.** The page parses it in memory with size bounds, writes
  untrusted strings as text only, and has no network access to leak the bundle through.
  Tests feed it archives that declare more than it will hold, lie about a member's size,
  overlap or repeat members, carry damaged bytes or ZIP64 markers, or are cut short; none may
  answer PASSED. They run under Node, not in a browser, and measure no memory use: the bound
  is the page's size checks.
- **Trust comes only from the key you supply.** A key that cannot be read stops verification;
  it is never dropped in favour of the bundle's own key. No time is trusted and revocation is
  not checked, so a stolen signing key still produces PASSED.
- **A second implementation can drift.** `tests/evidence/test_browser_verifier.py` compares the
  two on the same bundles, which covers those cases and no others. If they disagree, treat
  `nova verify` as the reference and report it. Ed25519 libraries may differ on malformed
  signatures that only the key holder can construct.
- **The browser is part of the trusted base,** including its extensions.
