# Release manifest (experimental)

> **Status: experimental, not yet part of a release.** `scripts/release_manifest.py` and its
> offline tests are in the repository, but no release workflow calls it, and no release
> publishes a manifest yet. The manifest is **not signed** in this version. Wiring it into
> the release workflows and signing it are later steps of issue #221. To check a release
> today, follow [Operator playbook §2](ops/playbook.md#2-check-the-release-artifacts-before-you-install-them).

## What it is

One JSON file that names every artifact of a release, so that someone who downloaded the
files can check they have exactly what was built:

- the release `version`, and the `source` commit (`git_sha`, and `tag` when given, which must
  be `v<version>`);
- each artifact file (wheel, sdist, Helm chart `.tgz`, SBOM, any other file) with its `name`,
  `kind`, `size` in bytes and `sha256`;
- each container image as `repository` plus `digest` (`sha256:…`). A tag such as `:0.110.0`
  can be moved, so it is not accepted.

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
  --out release-manifest.json
```

`generate` takes the top level of `--dir` and refuses, naming the file, rather than skipping:
a symlink, a sub-directory or a special file; a name that is not a plain file name (letters,
digits, `.`, `_`, `+`, `-`, not starting with a dot or a dash); two names that differ only in
case; an empty directory; an image given by tag; a `--tag` that is not `v<version>`. The
output file must be outside `--dir`.

Check downloaded artifacts against it:

```bash
python3 scripts/release_manifest.py verify --manifest release-manifest.json --dir downloaded/
```

Every listed file is re-hashed. The manifest itself may sit in the same directory; any other
file there that the manifest does not list is reported. `--json` prints a machine-readable
report.

| Exit code | Meaning |
|---|---|
| 0 | every listed artifact is present with the recorded size and SHA-256, and nothing else is there |
| 1 | an artifact differs: other size or hash, or not a regular file (a symlink, for example) |
| 2 | usage error (for example, `--dir` is not a directory) |
| 3 | the manifest is malformed or unreadable: invalid JSON, a duplicated key, an unknown field, an unsupported `format_version`, an artifact name with a path separator, `..` or a leading dot, or not in canonical form |
| 4 | an artifact listed in the manifest is missing |
| 5 | the directory holds a file the manifest does not list |

All problems are reported. When there is more than one kind, the exit code is the first that
applies in the order 3, 1, 4, 5.

## What it does not do (yet)

- **No signature.** An unsigned manifest detects a file that changed after the manifest was
  made. It does not detect someone who replaces the files and the manifest together.
  Signing is a later step.
- **Images are not checked.** `verify` checks that each image reference has the right form and
  lists it as *not checked offline*. Comparing a digest with a registry needs the network.
  [Operator playbook §2b](ops/playbook.md#2b-container-image) shows how to check an image
  signature today.
- **No Helm OCI digest.** The manifest hashes the chart `.tgz` file. The digest of the chart in
  the OCI registry is a different value and is not recorded yet.
- **No verification commands, provenance or attestation links** in the manifest yet.
- **Not in any workflow.** No release job writes, signs, attaches or checks a manifest.
