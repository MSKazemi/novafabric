# Release manifest (experimental)

> **Status: experimental.** `scripts/release_manifest.py` and its offline tests are in the
> repository. The post-publication check `verify-release.yml` writes a manifest from the files
> the public channels serve, signs it keyless with cosign and attaches it to the GitHub Release
> ([below](#signed-manifest-on-the-github-release-experimental)). v0.109.0 is the first release
> that carries one. For a release without one, check it with
> [Operator playbook §2](ops/playbook.md#2-check-the-release-artifacts-before-you-install-them).
>
> Manifest format versions 1 and 2 are stable. A field is added or changes meaning only with a
> new `format_version`; `verify` reads every earlier version, and an older verifier refuses a
> newer one (exit 3). The scripts and the release check remain experimental.

## What it is

One JSON file that names every artifact of a release, so that someone who downloaded the
files can check they have exactly what was built:

- the release `version`, and the `source` commit (`git_sha`, and `tag` when given, which must
  be `v<version>`);
- each artifact file (wheel, sdist, Helm chart `.tgz`, SBOM, any other file) with its `name`,
  `kind`, `size` in bytes and `sha256`;
- each container image as `repository` plus `digest` (`sha256:…`). A tag such as `:0.110.0`
  can be moved, so it is not accepted;
- from format version 2, each Helm chart in an OCI registry as `repository`, `version` (always
  the release version) and `digest`: the digest `helm pull` prints, which is not the SHA-256 of
  the `.tgz` file.

A manifest with no chart is written as format version 1, the same bytes as before. A manifest
with a chart is format version 2, and only version 2 may carry `charts`. `verify` reads both
versions. A copy of this script older than format version 2 refuses a version-2 manifest as
malformed (exit 3, "unknown keys ['charts']"); it never ignores the new field.

Example (hashes shortened):

```json
{"artifacts":[{"kind":"wheel","name":"novafabric-0.110.0-py3-none-any.whl","sha256":"ba59…","size":5}],"format_version":1,"images":[{"digest":"sha256:bbbb…","repository":"ghcr.io/mskazemi/novafabric"}],"kind":"novafabric-release-manifest","source":{"git_sha":"aaaa…","tag":"v0.110.0"},"version":"0.110.0"}
```

The file is canonical JSON: sorted keys, no extra whitespace, ASCII only, one trailing
newline, and no timestamp. The same inputs always give the same bytes, so the manifest's own
SHA-256 (printed by `generate`) identifies it. `verify` refuses a manifest that is not in this
form, so there is one byte encoding to sign later. The `kind` of an artifact is read from its
file name and is informational only; checks use the name, size and hash.

## Use it

The script needs only Python 3 (standard library), so it runs before anything is installed.

Write a manifest for a directory of artifacts:

```bash
python3 scripts/release_manifest.py generate --dir dist/ \
  --version 0.110.0 --git-sha "$(git rev-parse HEAD)" --tag v0.110.0 \
  --image ghcr.io/mskazemi/novafabric@sha256:<64 hex> \
  --chart oci://ghcr.io/mskazemi/charts/novafabric@sha256:<64 hex> \
  --out release-manifest.json
```

`--chart` is optional and writes format version 2; `oci://` may be left out. The chart's version
is `--version`.

`generate` takes the top level of `--dir` and refuses, naming the file, rather than skipping:
a symlink, a sub-directory or a special file; a name that is not a plain file name (letters,
digits, `.`, `_`, `+`, `-`, not starting with a dot or a dash); two names that differ only in
case; an empty directory; an image given by tag; a `--tag` that is not `v<version>`. The
output file must be outside `--dir`.

`generate` reads `--dir` the way `verify` does (below): it opens the directory once, refusing a
symlink as `--dir` (pass the real path), and lists and opens every file relative to that open
directory without following symlinks. The type is decided on the open file, so a file replaced by
a symlink, a FIFO or a directory after the listing is refused, and renaming or replacing `--dir`,
or a directory above it, while it runs does not change what is recorded. It also refuses, with
exit 1:

- a directory with more than 1,000 entries;
- a file larger than 16 GiB;
- a file whose size, modification time or status-change time changes while it is hashed (a
  build still writing it, for example). Run `generate` after the build has finished.

The size and SHA-256 recorded are those of the bytes read. Entries are recorded in name order, so
the order in which the files were written does not change the manifest.

Check downloaded artifacts against it:

```bash
python3 scripts/release_manifest.py verify --manifest release-manifest.json --dir downloaded/
```

Every listed file is re-hashed. The manifest itself may sit in the same directory; any other
file there that the manifest does not list is reported. `--json` prints a machine-readable
report.

`verify` opens `--dir` once and reads every file relative to that open directory, one path
component at a time and without following symlinks, so the whole check sees one directory: if
`--dir` or a directory above it is renamed or replaced while the check runs, the files hashed are
still the ones in the directory that was opened. A symlink given as `--dir` is refused (exit 2):
pass the real path. A listed artifact that is a symlink, a directory or a special file is a
mismatch (exit 1). This needs a platform that can open files relative to a directory descriptor
(Linux, macOS).

| Exit code | Meaning |
|---|---|
| 0 | every listed artifact is present with the recorded size and SHA-256, and nothing else is there |
| 1 | an artifact differs: other size or hash, or not a regular file (a symlink, for example) |
| 2 | usage error (for example, `--dir` is not a directory, or is a symlink) |
| 3 | the manifest is malformed or unreadable: invalid JSON, a duplicated key, an unknown field, an unsupported `format_version`, an artifact name with a path separator, `..` or a leading dot, or not in canonical form |
| 4 | an artifact listed in the manifest is missing |
| 5 | the directory holds a file the manifest does not list |

All problems are reported. When there is more than one kind, the exit code is the first that
applies in the order 3, 1, 4, 5.

### Check files downloaded from the public channels

> **Status: experimental**, like `verify` itself. This recipe needs a manifest made from the
> published files themselves, by someone you trust: the signed manifest attached to the GitHub
> Release ([below](#signed-manifest-on-the-github-release-experimental)) once a release has one.
>
> A manifest made from your own rebuild of the release tag does not work for every file. The
> chart `.tgz` that `helm package` writes records each file's modification time, so a chart
> packaged from a fresh checkout never matches the published chart byte-for-byte, and `verify`
> reports it as different (exit 1). Whether a rebuilt wheel or sdist matches depends on the build
> settings and is not checked by this project.

`verify` makes no network call. Download the release files first, with the tools of each channel,
into one empty directory, keeping the file names the channel gives them:

```bash
V=0.110.0
python -m pip download "novafabric==$V" --no-deps --only-binary=:all: -d downloaded/
helm pull oci://ghcr.io/mskazemi/charts/novafabric --version "$V" -d downloaded/
python3 scripts/release_manifest.py verify --manifest release-manifest.json --dir downloaded/
```

`helm pull` without `--untar` keeps the chart `.tgz`, which is the file the manifest hashes. A
file you downloaded and that differs is exit 1. A file the manifest lists and you did not download
(the sdist or the SBOM, for example) is reported as `MISSING` by name, exit 4: that
says "not checked", not "wrong". Download every listed file to get exit 0. A file in the directory
that the manifest does not list is exit 5, so start from an empty directory.

This checks the files, not who published them. To check that the wheel and the image were built
by the release workflow, use the attestation and signature checks of
[Operator playbook §2](ops/playbook.md#2-check-the-release-artifacts-before-you-install-them).

## Signed manifest on the GitHub Release (experimental)

> **Status: experimental.** The first run, on 2026-12-05 for v0.109.0
> ([run 47516600366](https://github.com/MSKazemi/novafabric/actions/runs/47516600366)), passed every check, signed the manifest and attached it. The
> values match [Operator playbook §2](ops/playbook.md#2-check-the-release-artifacts-before-you-install-them),
> and the `cosign verify-blob` command below verifies it. Releases from v0.110.0 on get theirs
> from the daily run once every channel is published.

`.github/workflows/verify-release.yml` ([ADR-0328](decisions.md)) runs daily and on demand. From a clean runner, for the
latest GitHub Release (or the version given), it:

1. downloads the wheel and the sdist from PyPI: exactly those two files, none yanked, each equal
   to the SHA-256 PyPI publishes and each carrying a GitHub attestation from `publish-pypi.yml`
   built from the release tag and the commit it points at;
2. resolves the GHCR image tag to its digest and checks the image's cosign signature and its
   attestation from the image workflow, both for that tag and commit;
3. pulls the Helm chart from the OCI registry. Every file is compared with the chart in the
   tagged source. Its `version` and `appVersion` must be the release, and every container image
   it renders from this project must be, by digest, the image checked in step 2. The published
   chart names that image by version tag and pins no digest, so this shows what the tag resolved
   to during the run; an install pins it with `image.digest`. The images are those of a render
   with the default values, and a rendered `image:` line the check cannot read fails the run.
   From v0.116.0 on, the chart
   also has to carry the keyless cosign signature and the GitHub attestation that
   `publish-chart.yml` makes for its OCI digest, both for that tag and commit
   ([below](#signed-helm-chart-experimental)); a missing or wrong one fails the run. Charts of
   earlier releases were published unsigned, cannot be signed afterwards, and keep the source
   comparison as their only check;
4. writes `release-manifest.json` from the three downloaded files and the image digest, and
   checks it with `verify`;
5. in a separate job with no token, installs the checked wheel into a fresh virtual environment
   and runs the checked image: `nova --version` must print the release in both. Downloaded code
   runs only there, after the manifest was written, so it cannot change what is signed;
6. in a job with read access only, builds the single-host Compose bundle from the release tag
   (`scripts/build_compose_bundle.py` and its template, as tagged), pinned to the image digest
   from step 2. `SOURCE_DATE_EPOCH` is set to the tag's commit time, so the same tag and digest
   rebuild the same archive. The bundle's own `check` must pass, and `bundle.json` must pin
   exactly the checked image. A release tagged before the builder existed (v0.109.0 and
   earlier) gets no bundle. From v0.110.0 on, a tag without the builder or its template fails
   the run instead of silently dropping the bundle. Before signing, the `sign` job reads the
   bundle's `compose.yaml` again from the bytes it is about to sign. Every `image:` line must
   be pinned, the set must equal `bundle.json`, and the project's image must be the checked
   one. It also refuses `build`, `include`, `extends` and `pull_policy` keys and escaped quoted
   keys. This is a line check, not a YAML parser: it guards the pins of a template written
   like the repository's, not a template written to evade it, which would need a malicious
   release tag. A failure in the Compose bundle fails the run but does not hold back the manifest;
   then, in a job with no token, deploys a bundle that is not attached yet on the runner with
   Docker Compose (`scripts/compose_bundle_smoke.py`): pull, preflight, start, no published port
   but the dashboard's on 127.0.0.1, token auth, no secret in the logs (a token in the logs is a
   warning for releases up to v0.110.0, which print it), a sealed capture that verifies, and a
   restart and a stop and start that keep the token, the capsule and the database. Then it
   upgrades to the bundle from the newest earlier release's signed bundle (none before v0.110.0;
   the job before it downloads that bundle and checks its signature against the same signer as
   this release's own bundle) and rolls back, following the new bundle's README with `--upgrade-
   from`: the token, the capsule and the database must survive the upgrade, and the roll-back
   (restoring the pre-upgrade backup when the older release does not start) must bring them
   back. A manual check-only run deploys the bundle too, without signing it. The bundle is
   signed only after both passed;
7. signs the manifest and the Compose bundle keyless with cosign (Sigstore: Fulcio certificate,
   Rekor log entry), as the image is signed, and uploads `release-manifest.json`,
   `novafabric-compose-<version>.tar.gz` and a `.sigstore.json` bundle for each to the GitHub
   Release. It never replaces an asset that is already there.

GHCR is the canonical image registry. Docker Hub is an optional mirror, checked by a job of its
own (experimental, `scripts/check_release_mirror.py`): its `X.Y.Z` tag must have the same OCI
index digest as GHCR's. It reads Docker Hub anonymously and needs no publishing credential.

| Docker Hub `X.Y.Z` | The release run for the tag | Result |
|---|---|---|
| same digest | any | pass |
| another digest | any | fail: mismatch |
| absent | used Docker Hub | fail: missing |
| absent | succeeded with every Docker Hub step skipped | pass: mirror disabled |
| absent | no such record | fail: undetermined |

A registry or API that cannot be read fails the job without any of those verdicts. A failure
fails the run but does not hold back the manifest or the Compose bundle. The manifest does not
list the mirror.

When a manifest is already attached, the run checks its signature, then checks the downloaded
files with `verify` against it and compares its version, source commit and image digest, so a
channel that later serves other files fails the run. A release that carries only one of the two
assets (an interrupted upload) also fails, with the recovery in the message: a maintainer deletes
the one asset, and the next run attaches both. The Compose bundle is handled the same way, on
its own: an attached bundle must carry a valid signature and hold the same archive as the
rebuild, and a bundle without its `.sigstore.json` (or the reverse) fails the run with the
same recovery. A channel
that is missing or wrong also fails the run, and the scheduled-run alert turns the failure into
an issue: a partial publication is visible the next day.

Check a release that carries a manifest (cosign 3.x):

```bash
V=0.110.0
gh release download "v$V" --repo MSKazemi/novafabric --dir manifest/ \
  --pattern release-manifest.json --pattern release-manifest.json.sigstore.json
cosign verify-blob manifest/release-manifest.json \
  --bundle manifest/release-manifest.json.sigstore.json \
  --certificate-identity https://github.com/MSKazemi/novafabric/.github/workflows/verify-release.yml@refs/heads/main \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
python3 scripts/release_manifest.py verify --manifest manifest/release-manifest.json --dir downloaded/
```

Pin the exact identity above, not a pattern. Then download the files into `downloaded/` as in
[Check files downloaded from the public channels](#check-files-downloaded-from-the-public-channels)
and deploy the image by the digest the manifest lists.

The signature says that this workflow, on `main`, saw these files on the public channels after
publication and that each passed the checks above. It does not replace the build attestations: the
manifest is made after publication, so it cannot detect a file that was wrong when it was first
published and has not changed since. Steps 1 and 2 check those attestations for that reason.

## Signed Helm chart (experimental)

> **Status: experimental.** From v0.116.0, `publish-chart.yml` signs the chart's OCI digest keyless
> with cosign and attests its build provenance, as `release-image.yml` does for the image, and
> `verify-release.yml` checks both. **v0.116.0 is the first tag to run these steps, and no check of its chart signature is recorded yet.** It is not yet
> shown that cosign and GitHub accept an OCI Helm chart as they accept an image, or that the
> identity below is the exact string a release carries. Until a tag run has shown both, treat the
> commands below as the intended check, not as a recorded result. The check in `verify-release.yml`
> is covered by offline tests of its decisions only.

The signature and the attestation are made for the digest `helm pull` prints (the chart's
OCI digest, the same one the manifest records in `charts`), after the workflow has checked that
the files behind that digest equal the package it built. They are not part of the manifest: it
records the digest, and the signature is on the registry. Check a chart of v0.116.0 or later
(cosign 3.x, `gh` 2.x):

```bash
V=0.116.0
DIGEST=sha256:<the chart digest in release-manifest.json>
cosign verify "ghcr.io/mskazemi/charts/novafabric@$DIGEST" \
  --certificate-identity https://github.com/MSKazemi/novafabric/.github/workflows/publish-chart.yml@refs/tags/v$V \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify "oci://ghcr.io/mskazemi/charts/novafabric@$DIGEST" --repo MSKazemi/novafabric \
  --signer-workflow MSKazemi/novafabric/.github/workflows/publish-chart.yml \
  --source-ref refs/tags/v$V
```

Pin the exact identity, not a pattern. If either command fails for a release from v0.116.0 on,
do not install that chart.

## What it does not do (yet)

- **The signature is made after publication.** It detects a file or a manifest changed after the
  manifest was signed. A manifest made before any release has one, or by hand, is unsigned and
  detects only a file that changed after it was made.
- **Images are not checked by `verify`.** `verify` checks that each image reference has the
  right form and lists it as *not checked offline*. Comparing a digest with a registry needs the
  network. [Operator playbook §2b](ops/playbook.md#2b-container-image) shows how to check an
  image signature today. When the image archives travel with the artifacts, the air-gap check
  below compares their content with the pinned digests offline.
- **A chart signature is not checked by `verify`**, and none exists for v0.115.0 and earlier.
  `verify` checks files; the signature check is the registry-facing part of the release check
  above and of the commands in
  [Signed Helm chart](#signed-helm-chart-experimental).
- **Chart digests are not checked by `verify` either.** It lists each `charts` entry as *not
  checked offline*: `helm pull oci://<repository> --version <version>` prints the chart's
  `Digest:` to compare. Manifests attached to v0.110.0 and earlier are format version 1 and carry
  no chart digest.
- **No verification commands, provenance or attestation links** in the manifest itself. The
  release check verifies the attestations; the manifest records only names, sizes and digests.
  The commands are here and in [release-process.md](release-process.md), versioned with the
  tools they call, rather than frozen into signed data.

## Check a complete air-gap directory (experimental)

> **Status: experimental.** `scripts/verify_airgap_release.py` and its offline tests are in the
> repository. No release publishes an air-gap directory, its image archives or a manifest for
> it yet, and the manifest it reads is **not signed**.

For an isolated network you carry one directory that holds everything an install needs, and
check it there before using any of it. `verify_airgap_release.py` runs the `verify` check above
and then checks what the files contain. It is standard library only, makes no network call and
runs no Docker command. It loads `release_manifest.py` and `build_compose_bundle.py` from its own
directory, so copy the three scripts together.

The directory holds, at its top level, the files the release manifest lists:

| File | Required | What is checked beyond size and SHA-256 |
|---|---|---|
| `novafabric-<version>-*.whl` or `novafabric-<version>.tar.gz` | at least one | that one of the manifest's version is listed |
| `novafabric-compose-<version>.tar.gz` | yes, unless `airgap-collection.json` says there is none | the Compose bundle's own `check` (pins, ports, credentials, `SHA256SUMS`), its version, and that `compose.yaml` and `bundle.json` name the same images; read once, from the bytes that were hashed |
| `<anything>.oci.tar` | one per image the Compose bundle pins | see below |
| `airgap-collection.json` | no | see [Collected directories](#collected-directories) |
| other artifacts (Helm chart, SBOM) | no | none |
| the release manifest | no | may sit in the directory |

An image archive is an uncompressed tar of an OCI image layout: `oci-layout`, `index.json`,
`blobs/sha256/<hex>`, and optionally `manifest.json`. `docker save` writes this layout when Docker
uses the containerd image store (seen with Docker Engine 29), and the digest in its `index.json`
is then the registry digest the Compose bundle pins. Any tool that writes an OCI layout and keeps the registry's manifest
bytes works; one that rewrites the manifest (a format conversion, for example) produces another
digest, and the check fails rather than accepting it. For each
archive the check requires that:

- every blob hashes to the digest in its name, and every entry is a regular file or one of the
  `blobs/` directories (links, devices and other names are refused);
- every image in `index.json` is one the Compose bundle pins;
- the pinned index or manifest is present with the size its descriptor gives, and so are the
  config and every layer of at least one platform. A multi-platform index usually lists more
  platforms than were saved; the report names the complete ones;
- no blob belongs to no pinned image, and `manifest.json` (what `docker load` reads on the classic
  image store), when present, names only blobs of the pinned images.

Every image the Compose bundle pins needs such an archive. A release-manifest image whose
repository the Compose bundle also pins must carry the same digest; it is then reported as
checked offline instead of *not checked offline*.

```bash
python3 verify_airgap_release.py --manifest release-manifest.json --dir novafabric-airgap/
```

Each image archive is read once, from start to end, by a strict tar reader that hashes every byte
it reads; the archive counts only if that hash and size equal the manifest's, so what was
inspected is exactly what the manifest lists, even if the file is replaced after the first check.
The Compose bundle is checked the same way, from the one read that was hashed. Reads are bounded:
at most one 512-byte tar block or 1 MiB at a time; a pax extended header or GNU long name over
64 KiB is refused unread; sparse entries, global pax headers, links, devices and other entry
types are refused before their content is read; at most 10,000 entries per archive; JSON
documents up to 4 MiB, and at most 64 MiB of them kept in memory per archive. An archive that
fails the manifest check is not opened. The exit codes are
those of `verify` above: 1 also covers a failed Compose bundle or image check, 4 a missing Compose
bundle, distribution or image archive, 5 an archive that holds an image the Compose bundle does
not pin. `--json` adds `compose_bundle`, `images_checked_offline` (reference, archive, complete
platforms) and `manifest_signature`.

### Collected directories

`scripts/collect_airgap_release.py` (**experimental**) makes such a directory from a published
release and adds `airgap-collection.json`, `requirements.txt` and the release's own
`release-manifest.json` with its `.sigstore.json`
([Air-gapped installation §9](ops/air-gapped-install.md#9-collect-a-published-release-into-one-directory-experimental)).
When the manifest lists `airgap-collection.json`, the check also requires (exit 1 unless noted):

- the other three files are listed (exit 4);
- `requirements.txt` and the wheels match one to one by SHA-256, and no wheel is for another
  architecture than the collected platform;
- `release-manifest.json` has the same version, source commit, image digests and chart digests as
  the directory's manifest, and the same size and SHA-256 for the NovaFabric wheel and chart;
- each image archive holds the collected platform.

`--manifest-sha256 <64 hex>` refuses any manifest but the one with that SHA-256 (exit 3), before
an artifact is read. Bring the value across separately from the directory.

What this does not do yet:

- **No signature.** `manifest_signature` is always *not checked*: like `verify`, this detects a
  file that changed or is missing, not a directory replaced together with its manifest, unless you
  pass `--manifest-sha256`. To carry
  the directory with a signature today, put its files in the signed air-gap tar of
  [Air-gapped installation §8](ops/air-gapped-install.md#8-signed-air-gap-bundle-with-a-complete-wheelhouse-adr-0249)
  (`build_airgap_bundle.py --member <name>=<file>` for each file, signed with your own ed25519
  key), verify and extract it with `verify_airgap_bundle.py --public-key … --extract-to <dir>`,
  then run this check on `<dir>`. A release manifest attached to a GitHub Release is signed
  keyless by the release check ([above](#signed-manifest-on-the-github-release-experimental));
  this script does not check that signature, so run `cosign verify-blob` on the manifest first.
- **No load or install.** It does not run `docker load`, `pip install` or the Compose stack.
- **No Helm OCI chart check** beyond the chart file's hash. Dependency wheels are checked only in
  a collected directory; the closure bundle of Air-gapped installation §8 carries them too.
