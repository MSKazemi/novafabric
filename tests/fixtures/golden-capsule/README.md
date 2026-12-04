# Golden-capsule compatibility fixtures (#225)

Each `<label>-evidence-lab/` directory holds evidence that an **earlier** NovaFabric captured
and sealed. `tests/test_golden_capsule_compat.py` runs the **current** `nova` on these
committed bytes, so a change that stops today's code from reading old evidence fails the suite
and the `golden-capsule` CI job.

`v0.109.0-evidence-lab/` is a capsule pair written by released NovaFabric 0.109.0: the
`novafabric==0.109.0` wheel from PyPI (its SHA-256 is in `MANIFEST.json`), installed with the
dependency versions of that tag's `uv.lock`. A label of the form `vX.Y.Z` always means that
release wrote the capsules; a build between releases is labelled by its `git describe` string
(for example `v0.109.0-59-gf83ba877`), and a test fails if a release label is not true.

## Who wrote what

| Part | Written by |
|---|---|
| `unsafe/`, `corrected/`, `trust/` | The release under test (here 0.109.0): `nova capture`, `nova seal init`, the NovaSeal seal. |
| The EvidenceLab harness that drove it | `examples/evidence_lab` of the current tree, recorded by git tree id in `MANIFEST.json` (`source.harness`). The harness only calls the `nova` CLI and the capture SDK of the installed release. |
| `expected/` | **Today's** `nova` (the tree that generated the fixture, `source.expected_written_by`). It records what the current verifier and diff report for these old bytes, so a later change to that output is caught. It is not what 0.109.0 itself printed. |

## Files

| Path | What it is |
|---|---|
| `unsafe/`, `corrected/` | Two real Run Capsules from the EvidenceLab walkthrough (`--profile signed-offline`), sealed with NovaSeal. Synthetic incident data and a loopback fixture model: no real data, no API key. |
| `trust/local-seal-ca.crt` | The **public** certificate of the disposable, self-asserted local CA that sealed them. Pinning it gives `identity_trust: local-ca-pinned`, which means continuity with that installation, not an external identity. |
| `trust/other-local-ca.crt` | The public certificate of an unrelated local CA, for the wrong-CA case. |
| `expected/` | `nova verify --json` (selected fields) and `nova diff --json`, compared as supersets: a new optional field passes, a changed or removed one fails. |
| `MANIFEST.json` | Label, the writer (version, origin, wheel name and SHA-256), the harness and reference trees, Python version, run ids, the signing chain's `signing_cert_not_after` and `expiry_notice_from`, a SHA-256 for every file, and `empty_dirs`. A harness-local diagnostic, not a NovaFabric portable format. |

No private key is in any fixture. Both local CAs' private keys live only in the generator's
`mktemp -d` work directory, which an `EXIT` trap deletes on every exit, success or failure.

## Certificate expiry

`nova verify --ca-bundle` checks the certificate chain at the current time. The
`v0.109.0-evidence-lab` signer certificate expires on **2031-12-03** (`signing_cert_not_after`;
the local CA lasts until 2036), and from that day the verify and tamper tests would fail for a
reason that has nothing to do with compatibility.
`test_fixture_signing_cert_is_not_within_a_year_of_expiry` therefore fails one year early, from
**2030-12-03**, with the message `golden fixture <dir> signing cert expires <date>: add a new
fixture directory (never rewrite this one)`. The answer is a new fixture directory beside this
one, not a regenerated one.

## Empty directories

Git stores files, not directories, so an empty directory never reaches a clone. A capsule
whose run declared no inputs has an empty `inputs/`, and `nova validate` requires that
directory. The tests therefore never run `nova` on this tree directly: they copy the fixture
to a temporary directory and recreate the directories `MANIFEST.json` lists under
`empty_dirs` (`materialise()` in `tests/_golden_capsule.py`), which gives back the capsule
exactly as the generating build wrote it. The generator records `empty_dirs` for every new
fixture.

## Rules

- **Never rewrite a fixture directory.** Compatibility means the old bytes keep passing. If an
  old fixture stops passing, fix the code or record the break as a deliberate decision. Do not
  regenerate the fixture to make the test green.
- **Add a new directory** when the capture or seal format changes (a release that changes
  `schema_version`, `evidence_digests`, the DSSE payload or the log entry), or a year before
  the signing certificate expires, and keep the old ones:

  ```sh
  scripts/gen_golden_capsule.sh --pypi 0.110.0   # capsules written by the released wheel
  scripts/gen_golden_capsule.sh --tree           # capsules written by a wheel of this tree
  ```

  `--pypi` needs the release tag in the clone (its `uv.lock` pins the dependencies) and names
  the directory `v<version>-evidence-lab`. `--tree` names it by
  `git describe --tags --exact-match` on a clean tagged commit, otherwise by
  `git describe --tags --dirty`. The script needs `uv`, `git` and unprivileged user
  namespaces (`unshare -r -u`). It copies the git-tracked files into a fresh `mktemp -d`
  directory, runs the capture under `env -i` with hostname `golden-fixture`, and refuses the
  fixture if it finds a home path, the user name, the git user name or email, the real hostname
  or its hash, the repository path, or a private-key marker. A run that fails after it started
  writing the destination removes that partial directory.
- **What is still machine-specific:** `host.cpu_count` and `host.memory_bytes` in
  `capsule.yaml`/`env.lock` describe the generating machine. They are sealed bytes, so they are
  kept as captured.

## Not covered here

- Default capture privacy (#225, acceptance criterion 2) waits on the capture-content-defaults
  work and is not tested by these fixtures.
- Mocked replay cannot run on a committed capsule, because its recorded command points at the
  generator's temporary directory. The default-level mocked-replay limitation is tested on a
  fresh capture instead (`test_mocked_replay_of_a_default_level_capsule_never_reports_success`).
