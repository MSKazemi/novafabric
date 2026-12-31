# Air-Gapped / Offline Deployment Guide

How to install and operate NovaFabric with **no internet connectivity** —
classified networks, HPC enclaves, regulated environments. Labels follow the
[docs honesty rule](../../CONTRIBUTING.md#documentation-status-labels): **works today**, **experimental**,
**planned**, or **future design**.

The short version: NovaFabric is **self-hosted by design**. NovaFabric itself
needs no network for local capsules: validation, the capsule checks, diff and lineage work
offline. `capture`, `mocked` and `intervention` replay run your workload, which may need it. The features that *can* reach out (TSA, Sigstore,
cloud WORM/KMS, OIDC) are all opt-in, all configurable to private endpoints,
and all have documented offline modes or honest "not usable offline" answers
(§5).

---

## 1. No telemetry, no phone-home — the guarantee

**Status: contract — accepted
[ADR-0189](../decisions.md).**

- NovaFabric emits **zero unsolicited network traffic**: no telemetry, no
  update checks, no license keys, no seat/entitlement checks, no feature
  kill-switches, no phone-home — ever. This is an accepted ADR, not a
  default you must disable.
- Every feature is under the project license, with no key or entitlement
  check. A feature whose job is to talk to another service (a timestamp
  authority, a cloud KMS, a webhook, Rekor) needs that service to be
  reachable. Where a feature is withheld (e.g. SAML assertion consumption
  returns 501), the gate is a dependency-*license* question
  (ADR-0024/ADR-0138 §D5), never an entitlement check.
- Self-tracing ([ADR-0182](../decisions.md)
  D5) is opt-in, default OFF, and can only target the deployment's **own**
  OTLP ingest or an operator-configured private endpoint — spans never leave
  the deployment.

An air-gap security review can therefore be answered in one line: there is
no call-home code path to firewall.

---

## 2. Offline package install (pip / uv wheel mirroring)

**Status: works today** (standard Python packaging — nothing
NovaFabric-specific is required).

On a connected staging machine, download wheels for your Python version and
platform:

```bash
# Pick the extras you actually deploy (see the extras table below)
pip download 'novafabric[server,serve]' -d ./wheelhouse \
    --python-version 3.12 --only-binary=:all:
```

Transfer `wheelhouse/` across the boundary, then install with the index
disabled:

```bash
pip install --no-index --find-links ./wheelhouse 'novafabric[server,serve]'
# uv equivalent:
uv pip install --no-index --find-links ./wheelhouse 'novafabric[server,serve]'
```

Alternatively, host the wheels on an internal mirror (devpi, Artifactory,
Nexus, `simple/` static index) and point `PIP_INDEX_URL` /
`UV_INDEX_URL` at it — NovaFabric hardcodes no registry.

Extras you may need to include in the mirror (from `pyproject.toml`;
Tier-A/B licensing per ADR-0024):

| Extra | Brings | Air-gap note |
|---|---|---|
| `server` | FastAPI, uvicorn, psycopg, alembic, PyJWT | Needed for `nova server`, offline tokens |
| `serve` | FastAPI, uvicorn, duckdb, pyarrow, python-louvain | Local dashboard (the topology extractor needs the last three) |
| `worm-s3` / `worm-azure` / `worm-gcs` | boto3 / azure-storage-blob / google-cloud-storage | Only if you run that WORM backend; S3-compatible works against in-network endpoints (§5) |
| `seal-aws` / `seal-azure` / `seal-gcp` | Cloud KMS SDKs | **Cloud KMS profiles need the cloud** — use the `local` seal profile offline |
| `seal-postgres` | psycopg | Postgres Merkle log at >1M entries |
| `sigstore` | sigstore | **Not usable air-gapped** (§5) — omit it |
| `scale` | duckdb, pyarrow, clickhouse-connect, nats-py, fastavro, pyiceberg, blake3, boto3 | Evidence Fabric scale tier |
| `query` | duckdb | Optional `nova query` accelerator; stdlib `sqlite3` fallback is always available |
| `clickhouse` | clickhouse-connect | ClickHouse cost attribution |
| `lineage-migration` | pyarrow | Lineage migration kit |
| `all` | every non-cloud-vendor, non-agent-framework extra | Escape hatch that restores pre-v0.99.0 *importability* — but it is a **superset** of the old default (it also pulls `compliance`, `spkg`, `scale`, `sigstore`, `janusgraph`…), so it installs more, not less. **Includes `sigstore`, which is unusable air-gapped** — prefer naming the narrow extras you actually need |
| `otlp`, `spkg`, `lineage-kuzu`, … | see `pyproject.toml` | As needed |

> **Changed in v0.99.0 — re-check your wheelhouse.** `duckdb`, `pyarrow`,
> `python-louvain` and `clickhouse-connect` (and, transitively, `numpy`) are no
> longer part of the default install; they moved to the extras above (ADR-0222).
> This makes an air-gapped mirror ~299 MB smaller — but if your existing
> `pip download` line names no extras and your deployment imports any of them,
> they will now be missing from the wheelhouse. Add the extra you need, or use
> `pip download 'novafabric[all]' -d ./wheelhouse` to mirror the previous
> surface. Core commands (`capture`, `validate`, `replay`, `diff`, `lineage`,
> `insights`, `query`) need none of them.
>
> Note that `[all]` also pulls in `sigstore`, which the table above tells you to
> omit from an air-gapped mirror (§5), and several other extras you may not
> want. For an enclave, prefer downloading the narrow extras you actually use —
> e.g. `pip download 'novafabric[server,serve,query]'` — over `[all]`.

Container images and the Helm chart ship from GHCR
(`ghcr.io/mskazemi/novafabric`, `oci://ghcr.io/mskazemi/charts/novafabric`
— [Server Deployment Guide](server-deployment.md)); mirror them into your
private registry (`docker pull` → `docker push registry.internal/...`) —
nothing in the chart requires the public registry at runtime.

---

## 3. Offline identity: ed25519 tokens, no IdP

**Status: experimental**
([ADR-0018](../decisions.md);
`src/novafabric/server/offline_tokens.py`). This is the intended auth mode
for air-gapped clusters, SLURM batch jobs, and CI without an OIDC provider.

- `nova server issue-token` generates an **ed25519 keypair** on first use
  (default `~/.novafabric/keys/offline-key.pem` plus `.pub`). The server
  verifies tokens with the public key **only when started with
  `NOVAFABRIC_OFFLINE_KEY_PATH=<key-dir>/offline-key.pub`** (environment only —
  `offline_key_path` in the YAML file is ignored). JWTs are signed **and
  verified locally** — no external endpoint is ever contacted.
- Issue: `nova server issue-token --subject worker-01 --roles reader,writer
  --expires-in 30d` (prints the JWT).
- Revoke: `nova server revoke-token <jti> --server <url> --token <admin-token>`
  records the revocation in that server's registry (experimental), and the
  token gets 401 there on the next call, even on a server that holds only the
  `.pub`. Without `--server` the record lands only in the `token_audit` SQLite
  DB **adjacent to the key** (`<key-name>-tokens.db`), which a server reads only
  if its own key path points at the same file.
- Verification checks the ed25519 signature, the `exp` claim, and the
  revocation record — all local I/O.
- Keep the private key mode 0600 (it is generated that way); the server does
  not check the key file's permissions itself.

Since v0.61, local no-OIDC mode also has the auto-generated local bearer
token (`~/.novafabric/.server-token`,
[ADR-0184](../decisions.md)) —
also fully offline. Full setup:
[Server Deployment Guide — Scenario 4](server-deployment.md).

---

## 4. What works offline with zero configuration

**Status: works today** (surfaces individually labelled in their own docs;
most are experimental-maturity but network-free).

- `nova capture / validate / replay / diff / lineage` — the entire local core, by explicit
  project rule (NovaFabric's local-mode features must never require internet). `capture`,
  `mocked` and `intervention` replay run your workload, which may need it.
- NovaSeal **local profile** signing (`profile: local`, ECDSA P-256 key on
  disk) and `nova verify` — signature and Merkle-log checks are local I/O.
- Evidence Bundle verification — offline: digests and signatures with `sha256sum` + an
  ed25519 verifier, the full check with `nova verify` ([Concepts](../concepts.md)).
- `nova backup create` / `nova backup verify` / `nova restore` — backup
  verification explicitly requires "no live deployment, network, or private
  keys" ([Backup & Restore Runbook](backup-restore.md)).
- `nova support-bundle` — works in local mode and offline
  ([ADR-0187](../decisions.md)).
- Encryption at rest for the object store
  ([ADR-0185](../decisions.md))
  with a **local KEK file**:
  `NOVA_OBJECT_STORE_ENCRYPTION=1` + `NOVA_OBJECT_STORE_KEK_PATH=<256-bit
  key file>` — no KMS required (fails closed if the flag is set without a
  KEK path).

---

## 5. Features that reach the network — and their offline modes

| Feature | Needs network for | Offline mode / degradation |
|---|---|---|
| **RFC 3161 timestamps** (NovaSeal `tsa_url`) | HTTPS POST to the timestamp authority you configure — **opt-in since v0.103** (ADR-0292); no TSA is contacted unless `tsa_url`/`tsa_urls` is set | **Omit `tsa_url`** (the default; or set it `""`): NovaSeal still signs with ECDSA, just without a timestamp token and without any network call — `nova verify` then reports the timestamp check accordingly, which is expected, not tampering. Or run a **private TSA inside the enclave** and point `tsa_url` at it ([operator guide §5b](../operator-guide.md), [NovaSeal configuration](../novaseal-configuration.md)). The timestamp-verification code additionally has an explicit HPC air-gap mode (`offline_mode=True` skips nonce-store writes and all network calls — `src/novafabric/trust/novaseal/timestamp.py`) |
| **Sigstore keyless signing/verification** (`--backend sigstore`) | Fulcio + Rekor public infrastructure | **Not usable air-gapped.** Use the local ECDSA DSSE backend (the default). Don't mirror the `sigstore` extra into the enclave. With `NOVA_CAPTURE_LEVEL=air_gapped` NovaFabric makes no connection to the public Sigstore services (**experimental**): signing is refused and verification uses only an already cached trust root. Publishing to a Rekor inside your network still works when `NOVA_REKOR_URL` names it; a public or unclear URL is refused. The air-gap check matches host names; an alias or IP pointing at public Sigstore is the operator's responsibility. That level also captures payloads, as `forensic` does |
| **Cloud WORM stores** (S3/Azure/GCS) | The bucket endpoint | Any **S3-compatible store inside the network** works: every S3-family adapter takes a configurable `endpoint_url` (Ceph RGW and other S3-compatible OSS; `src/novafabric/object_capsule_store/worm/`), and the `NovaObjectStore` reads `NOVA_S3_ENDPOINT_URL` / `NOVA_S3_BUCKET` / `NOVA_S3_ACCESS_KEY` / `NOVA_S3_SECRET_KEY` (`src/novafabric/storage/nova_object_store.py`). Azure/GCS backends require their respective (possibly private/Stack) endpoints |
| **Cloud KMS seal profiles** (AWS KMS / Azure KV / GCP KMS) | The cloud KMS API | Use the **`local` seal profile** (file-based key) — the fully offline path; HSM options in [key management](../novaseal-key-management.md) |
| **OIDC login** | The IdP's issuer/JWKS endpoints | An **in-network IdP** (e.g. Keycloak inside the enclave) works — `issuer_url` is fully configurable. With no IdP at all, use **offline ed25519 tokens** (§3) |
| **Server self-tracing** (`observability.self_tracing`, `observability.self_tracing_endpoint`) | Your OTLP collector | Off by default. Point it only at an in-network collector |
| **`nova lineage emit-openlineage` HTTP mode** | Your OpenLineage endpoint | Optional; stdout/file modes are local |
| **Package/image updates** | PyPI/GHCR | Mirror per §2. There are **no runtime update checks** to disable (§1) |

Rule of thumb (and repo policy): everything callable is configurable to a
private endpoint, mirror, or proxy — no external service URL is hardcoded as
a requirement. If you find a counter-example, file it as a bug.

### What `air_gapped` does and does not block

**Status: experimental.** `NOVA_CAPTURE_LEVEL=air_gapped` is a capture level, **not a
network block**. Isolate the network with your firewall or network policy; the level does
not do it for you.

It refuses connections to the public Sigstore services (`sigstore.dev`, `sigstage.dev`):

- keyless signing, and fetching the trust root;
- publishing to Rekor, unless `NOVA_REKOR_URL` plainly names another host;
- RFC 3161 requests to a TSA URL on those domains, or one too unclear to judge. The capsule
  is still sealed, without a timestamp; `nova export-evidence --timestamp` fails unless
  `--timestamp-optional` is given. Redirects from a TSA are not followed.

The check reads host names. An alias or IP address that leads to public Sigstore is not seen.

Everything else you configure is still contacted, wherever it points, for example: any other
timestamp authority, bypass notification and alert webhooks, PagerDuty, Slack and email
(SMTP), server webhooks, OTLP and OpenLineage export, the LLM judge, the OIDC issuer, cloud
KMS and object stores, a NovaFabric server you point the CLI at, and whatever your own
workload calls (the capture proxies forward it). Leave these unset, or point them inside
your network.

An unrecognised value (a misspelt `air_gapped`) applies the same Sigstore rules and also
refuses a private Rekor. Capture runs as `standard`.

---

## 6. A minimal fully-offline server profile

**Status: experimental** (each piece labelled above).

```yaml
# /etc/novafabric/server.yaml — passed with --config; keys are top-level
backend: postgres            # in-network Postgres; or sqlite for single-host
host: "127.0.0.1"            # or your internal interface
port: 7433
# no oidc: block → OIDC off; secrets (DSN, offline key) come from the environment
```

```yaml
# ~/.novafabric/novaseal.yaml — sealing with no TSA
profile: local
key_path: ~/.novafabric/seal.key
cert_path: ~/.novafabric/seal.crt
# tsa_url omitted → ECDSA signing without RFC 3161 timestamps
merkle_db: ~/.novafabric/novaseal-merkle.db
```

```bash
export NOVAFABRIC_POSTGRES_DSN="postgresql://nova:***@pg.internal:5432/novafabric"
nova server issue-token --subject batch-runner --roles writer --expires-in 90d \
  --key-path /etc/novafabric/keys/offline-key.pem
export NOVAFABRIC_OFFLINE_KEY_PATH=/etc/novafabric/keys/offline-key.pub
nova server start --config /etc/novafabric/server.yaml --backend postgres
```

Verify the deployment end-to-end without leaving the enclave:

```bash
nova capture -- python agent.py       # capture
nova validate <capsule-dir>           # schema check
nova verify <capsule-dir>             # seal check (signature + Merkle log)
nova doctor --check-storage           # DB/migration state
nova support-bundle                   # diagnostics, offline-safe
```

---

## 7. Honest limitations in an air gap

- **No RFC 3161 trusted time** unless you operate a private TSA — sealed
  capsules then prove *integrity* and *log inclusion*, but third-party
  trusted timestamps are absent by configuration.
- **No Sigstore transparency-log evidence** — local-key DSSE only.
- **Public-CA TLS and revocation checking** are your PKI's problem, as in
  any enclave; NovaFabric's `tls:` block takes your internal cert/key paths.
- **Vulnerability-management cadence** (pip-audit/Dependabot,
  [ADR-0186](../decisions.md))
  runs in this repo's CI, not in your
  enclave — mirror updated wheels on your own schedule. Inside the enclave,
  `nova doctor --check-cves` reports known advisories only as of the date of
  the snapshot your bundle carries or you brought in (§8.6).
- Anything labelled **future design** elsewhere (federation, at-scale graph
  backends, …) is equally unimplemented offline — the air gap changes
  nothing about the honesty labels.


## 8. Signed air-gap bundle with a complete wheelhouse (ADR-0249)

**Status: experimental.** The bundle format, the closure builder and the
offline verifier work today and are exercised by the `airgap-bundle` CI job
on every pull request that touches them; no release publishes a bundle yet
(see *What is not built yet* below).

§2 is the plain-`pip` route. The bundle adds what an enclave review usually
asks for: one file that carries the NovaFabric wheel **and every pinned
dependency** (and, optionally, the Helm chart, the Linux container image and
the docs site of the same release), a signed
inventory of it, and a verifier that runs **before anything is installed** and
refuses a bundle that is corrupted, incomplete or padded.

### 8.1 Build it (connected machine)

You need a checkout of this repository, `uv`, a Python with `pip` for the
target Python version, and an ed25519 private key that stays on this machine:

```bash
# A signing key (once). Keep the private half off the transfer media.
(umask 077; openssl genpkey -algorithm ed25519 -out airgap-signing.pem)
openssl pkey -in airgap-signing.pem -pubout -out airgap-signing.pub.pem

uv build --wheel --out-dir dist
VERSION=0.110.0                          # the version of the wheel you just built
# Optional: the Helm chart, packaged the way the release packages it.
helm package deploy/helm/novafabric --version "$VERSION" --app-version "$VERSION" \
    --destination dist
# Optional: the container image, built from the same checkout, for this host's
# architecture. The builder refuses an image for another architecture than the wheels.
docker build -f deploy/docker/Dockerfile -t "novafabric:$VERSION" .
docker save --platform "linux/$(docker version -f '{{.Server.Arch}}')" -o "dist/novafabric-$VERSION.tar" "novafabric:$VERSION"
# Optional: the docs site (needs Node 22, see ui/dashboard/package.json "engines").
(cd ui/dashboard && npm ci) && make site
# Optional: an advisory snapshot of exactly the pins the builder bundles (§8.6).
# These are the builder's own export flags; add --extra <name> for each extra.
uv export --locked --no-dev --no-emit-project --format requirements-txt --no-header \
    --quiet --extra server --extra query > dist/pins.txt
uv run python scripts/build_advisory_snapshot.py \
    --requirements dist/pins.txt --out dist/osv-snapshot.json
# --pip-python: a Python with pip, matching the target.
# --helm-chart, --image-archive, --docs-site and --advisory-snapshot are optional.
uv run python scripts/build_airgap_bundle.py \
    --out dist/novafabric-airgap.tar \
    --signing-key airgap-signing.pem \
    --closure-wheel "dist/novafabric-$VERSION-py3-none-any.whl" \
    --extras server,query \
    --pip-python /usr/bin/python3.12 \
    --helm-chart "dist/novafabric-$VERSION.tgz" \
    --image-archive "dist/novafabric-$VERSION.tar" \
    --docs-site ui/dashboard/dist \
    --advisory-snapshot dist/osv-snapshot.json
```

**From a local wheelhouse (experimental).** By default `pip download` fetches the
dependency wheels from your package index. `--wheelhouse DIR` takes them from a
directory you already have instead, for a build host without an index or one
that may only use reviewed wheels. Fill it on any host that matches the target:

```bash
# Add --extra <name> for each extra you will pass to --extras.
uv export --locked --no-dev --no-emit-project --format requirements-txt --no-header \
    --quiet > dist/pins.txt
python3 -m pip download --only-binary=:all: --require-hashes --no-deps \
    -d wheelhouse -r dist/pins.txt
```

then add `--wheelhouse wheelhouse` to the builder command above. The builder runs
`uv export` with `--offline`, and pip with `--isolated --no-index` and no
configuration file, so neither contacts a package index and `PIP_*` variables and
`pip.conf` are ignored. Each pinned dependency must be in the directory with the
bytes `uv.lock` records: a missing or changed wheel fails the build and nothing is
written. Other files in the directory are not bundled.

`--helm-chart` takes the archive `helm package` wrote. The builder reads its
`Chart.yaml` from the archive without extracting anything, and refuses a chart
whose `name` is not `novafabric` or whose `version` or `appVersion` is not the
wheel's version, before it downloads a single wheel.

`--image-archive` takes a `docker save` archive of **one platform**
(`docker save --platform`; `docker save --help` lists the flag if your Docker
has it). The builder reads its
`manifest.json`, `index.json`, image manifest and image config without
extracting anything, checks that each blob it reads matches its digest, and
refuses, also before any download, an archive that:

- holds more than one image, more than one tag, or a multi-platform index (an
  attestation manifest that Docker keeps for the image itself, such as build
  provenance, is allowed);
- has a tag other than `novafabric:<wheel version>`, optionally under a registry
  and repository path (`ghcr.io/<owner>/novafabric:<version>`,
  `localhost:5000/novafabric:<version>`);
- is for an OS other than Linux;
- is for another CPU architecture than the wheelhouse: `linux/arm64` with wheels
  for x86_64, for example. The wheels' architecture comes from the `--platform`
  tags when you pass any (they must all name one architecture), else from the
  `--pip-python` interpreter's platform; `bundle-info.json` records it as
  `target.architecture` (`amd64`, `arm64`, `ppc64le` or `s390x`). An image is
  refused when that cannot be told, which includes 32-bit targets (a 32-bit
  Python on a 64-bit host downloads 32-bit wheels) and any non-Linux tag;
- has a `manifest.json` and `index.json` that name different configs or layers.

Depending on its image store and version, Docker loads the image that
`manifest.json` names or the one `index.json` names, so the two must agree, and
the name in `index.json` must be the expanded form of the tag (Docker writes
`novafabric:<version>` as `docker.io/library/novafabric:<version>` there). The builder does not
read the image's layers: their SHA-256 is covered by the signed inventory like
every other byte of the member, and `docker load` checks each layer against its
digest.

`--docs-site` takes the directory `make site` writes (`ui/dashboard/dist`): the
public website with this checkout's `docs/` tree rendered as pages. The builder
copies it into the bundle under `site/` and checks the copy, so what it checks is
what it signs. It refuses a site that:

- has a link, device or other non-regular file anywhere in it, or a name outside
  plain letters, digits and `._~+@-`;
- has no `index.html` or no `docs/index.html`;
- has more than 20,000 files or 1 GiB;
- has a UTF-16 HTML, SVG or CSS file (the check reads UTF-8);
- has an HTML, SVG or CSS file with a remote URL where a browser would fetch it:
  a `src`, `srcset`, `imagesrcset`, `poster`, `data` or `background` attribute, a
  `<link>` other than a navigation one (`canonical`, `alternate` and the like), a
  `<base>`, an SVG `<image>`, `<use>`, `<feImage>` or `<script>`, an `<iframe
  srcdoc>`, or a CSS `url()`, `image-set()` or `@import`. A URL is remote when it
  starts with `//` or names any scheme but `data:`, `javascript:`, `about:` or
  `blob:`, read the way browsers read it (surrounding controls and spaces
  stripped, tabs and newlines dropped, `\` taken as `/`, the first of a
  repeated attribute).

Links to other sites (`<a href>`) are allowed: they work again once the reader
has a network. The check is a scan, not a browser: scripts, fonts and images
are not analysed, and CSS escapes and HTML that switches parsing modes inside
`<svg>` or `<math>` are not followed. The console page under `/dashboard/`
calls the NovaFabric server address you give it; the docs pages need nothing
but the site.

The dependency set comes from `uv.lock` (`uv export --locked`, so a lock that
no longer matches `pyproject.toml` is refused), and `pip download
--only-binary=:all: --require-hashes` checks every wheel against the hash in
the lock. Omit `--extras` for the core install. Set `SOURCE_DATE_EPOCH` to pin
the manifest timestamp.

What the bundle (a tar) contains:

`--advisory-snapshot` takes the file `scripts/build_advisory_snapshot.py` wrote
(§8.6). The builder never fetches advisories itself. Before it downloads a
single wheel, it refuses a snapshot that is not a valid snapshot, or that does
not record every pin of this closure at the pinned version (it names the first
ten it misses): build the snapshot from the builder's own export, as above. The
NovaFabric wheel itself is not required, and extra packages in the snapshot do
no harm. The bundle's `INSTALL.txt` then ends with the `nova doctor --check-cves`
command and the snapshot's date.

| Member | Purpose |
|---|---|
| `wheels/` | The NovaFabric wheel and one wheel per pinned dependency |
| `requirements.txt` | Hashed pins for every dependency **and** the NovaFabric wheel itself, for `pip install --require-hashes` |
| `bundle-info.json` | NovaFabric version, extras, target Python version / platform tags, source commit, `uv.lock` SHA-256, `uv`/`pip` versions. No host name, user name or path |
| `SHA256SUMS` | The same digests in `sha256sum -c` format |
| `verify_airgap_bundle.py` | A copy of the offline verifier (standard library only); run the one you brought across yourself (§8.2) |
| `INSTALL.txt` | The commands below, for an enclave without these docs |
| `charts/novafabric-<version>.tgz` | Only with `--helm-chart`: the chart archive, byte for byte. `bundle-info.json` records its name, version, `appVersion` and SHA-256 under `chart` (`null` without one) |
| `images/novafabric-<version>-linux-<arch>.tar` | Only with `--image-archive`: the `docker save` archive, byte for byte. `bundle-info.json` records its tag, config digest, image manifest digest, OS, architecture and SHA-256 under `image` (`null` without one) |
| `site/` | Only with `--docs-site`: every file of the built site, byte for byte. `bundle-info.json` records the prefix, the entry page (`site/docs/index.html`), the file count and the total bytes under `site` (`null` without one); each file is in the signed inventory |
| `advisories/osv-snapshot.json` | Only with `--advisory-snapshot`: the snapshot, byte for byte. `bundle-info.json` records its schema, source, `snapshot_at`, how many packages it lists, how many of this closure's pins it covers, how many of those have advisories and how many distinct advisories that is, and its SHA-256 |
| `airgap-manifest.json` + `airgap-manifest.dsse.json` | The inventory (path, SHA-256, size of every member) and its DSSE ed25519 signature |

The builder refuses to add the signing key as a member, whether as the key
file itself or as the same key under another name or in another encoding
(PEM, DER, OpenSSH or raw). Every member, whatever its size, is searched for the
key's raw bytes and its PKCS#8 PEM body, so a key pasted into a log, a config
file or a JSON string is refused too; other encodings are recognised only in a
file of up to 1 MiB that parses as a key. A passphrase-encrypted copy cannot be
recognised, and compressed members (wheels, the chart, image layers) are not
unpacked, so keep key backups out of everything you bundle.

The builder also refuses a `--member` whose source is a symbolic link, or whose
in-bundle name is absolute or holds a `..`, `.` or empty component, a NUL or a
backslash: the offline verifier refuses those, so the builder never signs a
bundle it would reject. The Python `novafabric.export_blob.airgap.verify_bundle`
applies the same rules as `verify_airgap_bundle.py` (one regular-file entry per
name, the manifest's paths, sizes and payload type). Both refuse, before they read
it, an extended tar header over 1 MiB, more than 16 in a row, over 16 MiB of them
together (1 MiB for global ones), and a sparse entry (works today). The builder
writes none of these.

### 8.2 Verify and install (isolated host)

Bring two files across separately from the bundle (another medium, or compare
their SHA-256 over a second channel):

- the **public** key; a key that travels inside the bundle proves nothing;
- `scripts/verify_airgap_bundle.py` from the checkout you built with. The bundle
  holds a copy for convenience, but a substituted bundle holds a substituted
  copy that can print `OK` for anything. Do not run it before something you
  trust has verified the bundle.

**Hand over the public key (experimental).** The signature proves only that the holder of that key
signed the bundle, so whoever installs must know that the key is yours. On the build machine, print
its fingerprint and pass it on over a channel that does not carry the bundle, such as a phone call or
a signed change ticket:

```bash
openssl pkey -in airgap-signing.pem -pubout -outform DER | sha256sum
```

On the isolated host, compare it with the key that arrived, before the first use:

```bash
openssl pkey -pubin -in airgap-signing.pub.pem -outform DER | sha256sum
```

The fingerprint is of the key itself, so line endings in the PEM file do not change it. Both the verifier
and the Python `verify_bundle` refuse a key file that holds anything but one ed25519 public key, such as
a second key or a line of text. The verifier prints the fingerprint of the key it used as
`public key SHA-256: …`, also when the bundle fails. **Compare that line too:** it is about the key that
decided the result. If it differs from the one you got over the other channel, do not install, whatever
else the verifier says. Keep the checked key on the isolated side, writable by administrators only, and use
that copy for every later bundle.

A verifier that prints no such line is an older one and does not refuse such a file. Bring the current one
across; it verifies older bundles as well.

- **A new signing key** needs the same handover again. The verifier takes one key at a time, so keep
  the old one for as long as you verify bundles it signed.
- **A lost or stolen signing key:** the verifier has no revocation list and a key has no expiry date.
  Remove the public key from every isolated host yourself, and build and sign the bundles again with a new
  key. A bundle signed with the stolen key verifies wherever the old public key is still used.

```bash
python3 verify_airgap_bundle.py --bundle novafabric-airgap.tar \
    --public-key airgap-signing.pub.pem --extract-to ./nova-airgap

python3 -m venv ./nova-venv
./nova-venv/bin/python -m pip install --no-index \
    --find-links ./nova-airgap/wheels --require-hashes \
    -r ./nova-airgap/requirements.txt
./nova-venv/bin/nova --version
```

A bundle built without the image, chart or docs site is signed and verifies as
well. If the enclave needs all of them, add `--require-complete` to the verify
command (**experimental**). It also refuses a bundle whose signed manifest lacks
the NovaFabric wheel, `requirements.txt`, `bundle-info.json`, `SHA256SUMS`, an
image, a chart or the docs site, and names each one that is absent. The advisory
snapshot is not required. It checks that these members are listed, not their
contents or that the wheelhouse holds every dependency; `pip install
--require-hashes` fails on a missing wheel.

`uv pip install` with the same flags works too; the `airgap-bundle` CI job
installs that way, because this repository's CI installs with `uv`.

With an image in the bundle, load it from the verified, extracted copy and push
it to a registry your hosts or cluster can reach:

```bash
docker load -i ./nova-airgap/images/novafabric-<version>-linux-<arch>.tar
docker tag novafabric:<version> <your-registry>/novafabric:<version>
docker push <your-registry>/novafabric:<version>
```

(`docker load` restores the tag the image was saved with; `bundle-info.json`
records it under `image.tag`. The loaded image's ID, from `docker image inspect
--format '{{.Id}}'`, is `image.config_digest` on Docker's classic image store and
`image.manifest_digest` on the containerd image store.)

With a chart in the bundle, install it from the verified, extracted copy. Push
the NovaFabric image (above; without one in the bundle, mirror it per §2) and
mirror the Postgres image the chart pins (`postgres.image` in the chart's values;
keep its digest), which is never in the bundle, into a registry the cluster can
reach, and point the chart at both. The chart refuses to render the bundled
Postgres without a password; for an external database instead, see the
[chart README](../../deploy/helm/novafabric/README.md#production-external-postgres-with---set).

```bash
helm install nova ./nova-airgap/charts/novafabric-<version>.tgz \
    --set image.repository=<your-registry>/novafabric \
    --set postgres.image=<your-registry>/postgres:16-alpine@sha256:<digest> \
    --set postgres.auth.password=<password>
```

`postgres.auth.existingSecret` instead of a password on the command line keeps it
out of the Helm release record (chart README, "Database password").

With a docs site in the bundle, read this release's documentation inside the
enclave. The pages link from the site root, so serve the directory instead of
opening the files:

```bash
python3 -m http.server --bind 127.0.0.1 --directory ./nova-airgap/site 8000
```

then open `http://127.0.0.1:8000/docs/`. Links to other sites need a network.

With an advisory snapshot in the bundle, check the installed packages against
it (§8.6). The report is as of the snapshot's date, which it prints; nothing is
fetched:

```bash
./nova-venv/bin/nova doctor --check-cves \
    --advisory-snapshot ./nova-airgap/advisories/osv-snapshot.json
```

A WARN naming `novafabric` and `pip` as not covered is expected: they are not
part of the dependency closure.

If your cluster installs charts from a private OCI registry, push the verified
archive there (Helm 3.8 or later; `helm registry login` first if the registry
needs it) and install from the registry, with the same `--set` flags as above.
CI does not push to a registry:

```bash
helm push ./nova-airgap/charts/novafabric-<version>.tgz oci://<your-registry>/charts
helm install nova oci://<your-registry>/charts/novafabric --version <version> \
    --set image.repository=<your-registry>/novafabric \
    --set postgres.image=<your-registry>/postgres:16-alpine@sha256:<digest> \
    --set postgres.auth.password=<password>
```

The `airgap-bundle` CI job runs the verifier in a network namespace with no route
out, both on the good bundle and on copies with an extra, a missing and a
corrupted member and on the wrong public key; each must be refused.

The `airgap-bundle` CI job renders the bundled chart with these settings inside
the network-disabled namespace and fails if any rendered image still names a
public registry. It does not install into a cluster. It also builds the image from
the same commit (once on linux/amd64 and once on linux/arm64), bundles it, removes
it from the runner, loads the verified member with `docker load`, checks that the loaded image's ID is a digest
`bundle-info.json` records, and runs `nova --version` in it with `--pull=never`
and `--network none`. It does not push the image to a registry or start the server.
It also builds the docs site with `make site` and bundles it, and at the end
serves the extracted `site/` with the command above in a network namespace where
only loopback is up, fetching `/docs/`, every site-relative `src`, `srcset` and
`href` on it, and the `url()` assets of its stylesheets. It builds an OSV
snapshot of the core pins (the one step that reaches a service other than the
package indexes), bundles it, and runs the command above in the network-disabled
namespace. A published advisory on a core pin is printed as a warning there, not
a job failure; any other failure of the check fails the job.

The verifier needs only Python 3.12 and either the `cryptography` package or
the `openssl` command (OpenSSL 3.0 or later) for the ed25519 check; with
neither, it refuses rather than skipping the signature. It exits `0` only
when all of these hold, and otherwise names each problem and exits `1`:

- the manifest signature verifies with the key you passed, and the signed
  payload is byte-identical to the manifest in the tar;
- every listed member is present with the listed size and SHA-256;
- no member is present that the manifest does not list, no name appears twice,
  and every entry is a regular file (links and devices are refused);
- no path is absolute or contains `..`;
- nothing but zero padding follows the last entry the tar reader listed, so no
  file hides behind the end-of-archive marker or a damaged header;
- `SHA256SUMS`, when present, agrees with the signed manifest line for line.

`--extract-to` first creates the target directory exclusively (it refuses one
that already exists), writes the members into a separate staging directory
*while* hashing them, and moves the staging directory into place only after
every check passed and only if the target is still the empty directory it
created. The wheels you install are therefore the bytes that were verified.
On a failure, an interrupt or a failed move, nothing is left behind, and a
target that someone else wrote into meanwhile is left alone. `--integrity-only` (instead of `--public-key`) checks hashes
only: it catches corruption in transit, not a substituted bundle, and says so.

What verification covers, and what it does not:

| Check | Status |
|---|---|
| Manifest signature, and each member's presence, SHA-256 and size, with no network | **experimental**, works today |
| Install, `nova capture`, `nova validate` and `helm template` with networking disabled | **experimental**: the `airgap-bundle` CI job, core install, CPython 3.12, Linux x86_64 and aarch64 |
| Running the verifier with networking disabled, including its refusals | **experimental**: the `airgap-bundle` CI job, with the `openssl` signature check |
| One multi-architecture OCI image in a single bundle | **planned**; today one image per architecture, one bundle each |
| The chart as an OCI registry artifact | Not a bundle member; the bundle holds the `.tgz` that `helm package` writes, which `helm push` publishes to your registry |
| A registry push or an install into a cluster | **planned**; not tested |

### 8.3 Limits

- **One target per bundle.** A wheelhouse is specific to one Python minor
  version, one platform (OS, CPU architecture, glibc/musl) and one
  implementation; `bundle-info.json` records which. By default it targets
  the `--pip-python` interpreter's own platform. `--python-version` and
  `--platform` are passed to `pip download` as-is, but pip uses them for
  wheel-tag and `Requires-Python` checks only; environment markers in the
  pinned requirements are still evaluated against the interpreter running
  pip. **Build on a host that matches the target.** CI builds a bundle on
  Linux x86_64 and on Linux aarch64, each on a native runner, CPython 3.12,
  core install only; on each it installs from the bundle, renders the bundled
  chart with `helm template` inside the same network-disabled namespace, and
  loads and runs the bundled image (linux/amd64 and linux/arm64, the two
  platforms the release image is published for).
- **Wheels only.** A dependency that publishes no wheel cannot be bundled:
  today that is `python-louvain`, so the `serve` and `all` extras fail closed
  at build time, naming it. Mirror those per §2 or build that wheel yourself.
- **One architecture per bundle.** `--image-archive` carries the image for the
  wheelhouse's own architecture, and the builder refuses any other; build one
  bundle per CPU architecture, on a host of that architecture. The Postgres
  image the chart pins is not in the bundle; mirror it per §2. To carry the
  Compose stack's images, see §8.5.
- **Optional features that need a network stay unavailable** inside the
  enclave regardless of how NovaFabric was installed (§5).

### 8.4 Signing, and what is not built yet

The signature reuses the existing evidence signing stack (DSSE over ed25519,
`novafabric.export_blob.airgap`), so the trust anchor is whichever ed25519
key you sign with. NovaFabric's published release artifacts are signed
differently: container images with keyless cosign, PyPI distributions with
GitHub build-provenance attestations. Both are Sigstore-based and are checked
against Sigstore's online infrastructure by default (§5).

- **future design:** sign the bundle manifest in the release workflow with
  the same keyless Sigstore identity, and ship the Sigstore bundle and trusted
  root alongside it so `cosign` can check it offline. Which key or identity
  signs official bundles is an owner decision; nothing in a release workflow
  builds or signs a bundle today.
- **planned** (tracked in ADR-0249): a release job that publishes the bundles,
  one per architecture. The Helm chart
  (`--helm-chart`), the image for the bundle's architecture (`--image-archive`), the docs site
  (`--docs-site`) and an advisory snapshot (`--advisory-snapshot`, read by
  `nova doctor --check-cves`, §8.6) are members today, **experimental** like the
  rest of §8.

The slice-1 form, `make airgap-bundle` (bundles `dist/` as named members, no
dependency wheelhouse), still works, and the same verifier checks it.

### 8.5 Compose stack images (experimental)

**Status: experimental.** `scripts/verify_airgap_release.py` checks, offline, a
directory holding a release's artifacts, the Compose bundle and one image
archive (`*.oci.tar`, an OCI image layout such as `docker save` writes on the
containerd image store) per image the Compose bundle pins: every file against
an (unsigned) release manifest, and every archive's content against the
digest the Compose bundle pins. See
[Release manifest: check a complete air-gap directory](../release-manifest.md#check-a-complete-air-gap-directory-experimental).
To sign that directory with your own ed25519 key, add its files to the bundle
above as `--member <name>=<file>`, verify and extract it with §8.2, then run
the check on the extracted directory. No release publishes such a directory
yet; §9 makes one from a published release.

### 8.6 Known advisories, offline (experimental)

`nova doctor --check-cves` compares the packages installed in the current
Python environment with an *advisory snapshot*: for each pinned package, the
[OSV.dev](https://osv.dev) advisories known when the snapshot was built. It
never goes online, and it reports **as of the snapshot's date**: an advisory
published later is not shown. To learn about newer advisories, bring in a
newer snapshot.

On the connected machine, build the snapshot from the same pins you install.
For a bundle, that is the builder's own export (§8.1), with one `--extra` per
extra; the builder refuses a snapshot that misses any of its pins. A bundle's
`requirements.txt` works as well:

```bash
uv export --locked --no-dev --no-emit-project --format requirements-txt --no-header \
    --quiet --extra server > pins.txt
uv run python scripts/build_advisory_snapshot.py \
    --requirements pins.txt --out osv-snapshot.json
```

It queries OSV.dev for every exact `name==version` pin and refuses anything
else (a range, a URL, an editable). If any request fails it writes nothing, so
a snapshot never silently skips a package. `--osv-url` points it at another
OSV-compatible API.

On the isolated host, in the environment you installed:

```bash
nova doctor --check-cves --advisory-snapshot osv-snapshot.json
```

- **FAIL** (exit 1): an installed package, at the version the snapshot
  recorded, has advisories. Each is listed with its id, severity and fixed
  versions.
- **WARN** (exit 0): installed packages the snapshot does not cover were not
  checked; they are counted and the first ten named. In an environment
  installed from a bundle, expect `novafabric` itself and `pip` here: neither
  is part of the dependency closure the snapshot records.
- **PASS** (exit 0): no covered package has an advisory. A snapshot that covers
  none of the installed packages checked nothing, and is a **FAIL**.

The snapshot is plain JSON and is not signed on its own. Bundled with
`--advisory-snapshot` (§8.1), it is a signed member,
`advisories/osv-snapshot.json`, verified with the rest of the bundle; the
bundle's `INSTALL.txt` gives the command for it. A snapshot moved on its own
needs the same care as any other input. The full output is described in the
[CLI reference](../cli-reference.md).

## 9. Collect a published release into one directory (experimental)

**Status: experimental.** §8 packs files you built yourself and signs them with your key.
`scripts/collect_airgap_release.py` takes what a release already published instead, by digest,
and signs nothing. A run against v0.121.0 on Linux x86_64 collected the core install, checked
it and installed it with only a loopback interface; the signature check and the loading of the
collected images have not been run on a real host yet. CI does not run this.

### 9.1 Collect (connected machine)

You need a checkout that has the release's commit (`git fetch --tags`), `uv`, `cosign` 3.x and
a Python with `pip`. Use a machine with the isolated host's CPU architecture and Python minor
version: pip evaluates environment markers for the interpreter it runs on. A glibc newer than
the isolated host's can also select wheels that host cannot load.

```bash
uv run python scripts/collect_airgap_release.py --version 0.121.0 \
    --platform linux/amd64 --pip-python /usr/bin/python3.12 \
    --accept-licence certifi --out novafabric-airgap-0.121.0
```

`--extras server` adds an extra. `--with-images` adds the Compose release bundle and every image
it pins, for the one platform. The command prints the SHA-256 of
`airgap-release-manifest.json`: carry that value to the isolated side separately from the
directory (read it over the phone, or print it).

What it relies on, in order. Each step is checked before the next one uses it, and a failure
leaves nothing behind:

| Taken | From | Trusted because |
|---|---|---|
| `release-manifest.json` | GitHub Release | `cosign verify-blob` accepts the exact identity of `verify-release.yml` on `main` |
| Dependency versions and hashes | `uv.lock` at the source commit that manifest names, in your checkout | the commit SHA |
| NovaFabric wheel | your package index | its SHA-256 in the signed manifest |
| Dependency wheels | your package index | their SHA-256 in `uv.lock` |
| Helm chart | GHCR, by digest | its OCI digest and the `.tgz` SHA-256 in the signed manifest |
| Compose bundle (`--with-images`) | GitHub Release | its own signature, same identity |
| Images (`--with-images`) | GHCR and Docker Hub, by digest | the digests the signed Compose bundle pins |

So the trust anchor is Sigstore plus GitHub, as for any release. The release check runs
daily and attaches the signed manifest after publication. Some releases have none (v0.120.0, for
example); those cannot be collected.

An image keeps the registry's bytes, with its attestation manifests (the SBOM and build
provenance) when the registry has them. The sdist is not collected. For PostgreSQL inside a
cluster, collect with `--with-images` or mirror the image the chart pins.

### 9.2 Check and install (isolated host)

Bring your own copies of `verify_airgap_release.py`, `release_manifest.py` and
`build_compose_bundle.py`, in one directory. The collected directory has copies for
convenience, but a replaced directory has replaced copies. The check needs only Python 3:

```bash
python3 verify_airgap_release.py --manifest novafabric-airgap-0.121.0/airgap-release-manifest.json \
    --dir novafabric-airgap-0.121.0 --manifest-sha256 <the value you carried>

python3 -m venv nova-venv
nova-venv/bin/python -m pip install --no-index --find-links novafabric-airgap-0.121.0 \
    --require-hashes -r novafabric-airgap-0.121.0/requirements.txt
nova-venv/bin/nova --version
```

It refuses a missing, changed or extra file, a link, and a path that leaves the directory. It also
refuses a manifest that matches the directory but not the release: a NovaFabric wheel, chart,
image digest or source commit other than those in `release-manifest.json`, a wheel without its
pin or a pin without its wheel, or a wheel or image for another platform. Exit codes:
[Release manifest](../release-manifest.md#check-a-complete-air-gap-directory-experimental).

**Do not leave out `--manifest-sha256`.** The directory's manifest is not signed. Without that
value, a dependency replaced together with its pin and the manifest is not detected. The
Sigstore signature is checked while collecting, not on the isolated host.

With images, `docker load -i <directory>/novafabric.oci.tar` (and `postgres.oci.tar`) loads them
under their tags. `compose.yaml` names images by tag **and** digest; whether Docker finds a
loaded image by that digest depends on its image store, so push them to a registry inside your
network if it does not.

### 9.3 Licences of what you carry

`airgap-collection.json` lists every item with the licence it declares and whether it is
permissive. This is the package metadata, not a legal review, and it does not cover code
bundled inside a wheel. Handing the directory to someone else is redistribution; whether you
meet each licence's conditions is for you to check.

| Item | Licence | By default |
|---|---|---|
| NovaFabric wheel, chart, Compose bundle | Apache-2.0 | collected (the Compose bundle with `--with-images`) |
| Core dependencies, except `certifi` | MIT, BSD, Apache-2.0, ISC, PSF | collected |
| `certifi` (core, through `httpx`) | MPL-2.0 | **stops** until `--accept-licence certifi` |
| `psycopg`, `psycopg-binary`, `psycopg-pool` (`server` extra) | LGPL-3.0-only | **stops** until each is accepted |
| Container images | an operating system with GPL and LGPL packages, not inventoried | left out unless `--with-images` |

A package NovaFabric needs is never left out silently, since the install would then fail. A
licence with field-of-use terms cannot be accepted.

`scripts/smoke_airgap_release.sh X.Y.Z [--with-images]` runs all of this with the real tools:
it collects, then verifies, damages, installs, captures and validates with no network.
