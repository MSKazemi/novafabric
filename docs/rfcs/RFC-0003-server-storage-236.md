# RFC-0003 — Optional durable object storage for the server's finalized capsules

**Status:** Draft
**Authors:** @MSKazemi
**Reviewers:** @MSKazemi (maintainer); sponsor: none yet
**Comment window:** not started
**Related:** issue [#236](https://github.com/MSKazemi/novafabric/issues/236) (this decision), issue [#237](https://github.com/MSKazemi/novafabric/issues/237) (implementation, blocked on this RFC), epic [#228](https://github.com/MSKazemi/novafabric/issues/228), [ADR-0022](../decisions.md)

**Implementation status of everything below: future design**, except that an **experimental**,
opt-in S3 store for upload, get and list has since been added without the Object Capsule Store
([what it does and refuses](../ops/server-deployment.md#s3-capsule-store-experimental)). No server
code uses the Object Capsule Store today. The server stores capsules on the filesystem, and that stays the default. Nothing in
this RFC is implemented, and accepting it would not by itself change a default, a schema or a CLI
flag. The whole document is a design baseline from a source review on public `main` at v0.110.0;
no part of it was executed or load-tested.

## Summary

Keep the filesystem as the default server capsule store. Add an **opt-in** object-storage mode that
reuses the existing Object Capsule Store (OCS) through one narrow server-facing adapter, instead of
building a second storage engine or putting capsule bytes in a database. The first slice covers one
configured tenant and one primary storage authority. A capsule becomes visible only after a
conditional, create-once commit that pins the exact stored bytes. Failures are explicit. Replay,
export and seal read the same immutable bytes through a verified, read-only materialization. Before
any #237 code, a bounded local spike against a real S3-compatible service must pass. This RFC does
not claim high availability, stateless server replicas, multi-tenant object storage or a legal
retention guarantee.

## Motivation

Evidence from the source review (the paths are the public ones):

- The server ingests, reads, lists, replays, exports and seals capsules through a local directory
  (`server/ingest.py`, `server/routes/capsules.py`, `replays.py`, `evidence.py`, `seal.py`). A
  second server replica, or a replaced node, cannot see a capsule another worker wrote unless they
  share a filesystem. That blocks managed-runtime and stateless deployment guides.
- `object_capsule_store/` already has a content-addressed put protocol, a hash-linked manifest
  chain, S3, MinIO, Ceph, Azure and GCS adapters, an opt-in envelope-encryption wrapper and a
  rebuild path. It is **experimental** and used by auxiliary workflows. No server route calls it.
- The OCS integration test against MinIO is a skipped placeholder. The environment-gated tests
  that exist exercise a conditional write of the chain log, not a complete server ingest or a
  retention check.
- Postgres and Helm work (#223, #224, both closed) hardened the metadata path. They do not make the
  capsule bytes durable: a Postgres-backed server with a local capsule directory is still
  single-node for evidence.

Why now: #237 and the cloud-staging guides need a decision on *what the server's capsule store
contract is* before any adapter is written, and the process in
[docs/governance/rfc-process.md](../governance/rfc-process.md) requires an accepted RFC for a
storage or backend change.

## Detailed design

All of this is **future design**. Names are proposals.

### Decision and scope

Three tiers, as in ADR-0022: bounded local staging, then filesystem **or** opt-in object storage
as the authority for finalized bytes and publication records, then rebuildable metadata, search and
lineage indexes. The local filesystem remains the default. In scope for the first slice: final
capsule ingest, get, list, read-only verified materialization and Evidence Bundle export. Server
upload stays distinct from the non-blocking workload capture path, which never does cloud IO.

Out of scope and refused in object mode until separately designed: score append, delete and
retention transitions, in-place rewrite, and any route that reads a directory path directly. These
return a typed "unsupported in object mode" error. There is no silent fallback to a directory. No
new top-level artifact is introduced: the only formats stay Run Capsule and Evidence Bundle.

### Identities

Three identities are kept apart:

1. **Logical key:** (tenant, original run id). The tenant comes from the authenticated server
   context or the single configured tenant, never from a manifest or a request URI.
2. **Content fingerprint:** SHA-256 over a versioned, deterministic inventory of every regular
   file and directory entry of the finalized capsule (sorted, normalized relative paths,
   length-delimited, with a domain separator). It excludes timestamps and ZIP metadata. Exact
   golden vectors must be published in this RFC before implementation. It does not replace or
   re-sign the capsule's own NovaSeal.
3. **Storage object digest:** the existing OCS content-address digest of the exact packed bytes,
   plus the raw transport checksum of the bytes sent (ciphertext when encrypted). These are
   different hash domains and are never conflated with a provider ETag or version id.

A published capsule is an immutable snapshot. The first object-mode slice admits only valid sealed
capsules. A storage-side signature attests the stored bytes; it never upgrades or replaces the
source capsule's seal.

### Publication, idempotency and concurrency

1. Authorize, reserve quota, spool into restricted local staging, guard the archive, validate the
   manifest, the redaction proof and the existing seal. Reject before any remote write. An already
   sealed capsule is never silently redacted, because that would change its identity.
2. Freeze the staged tree, compute the fingerprint and canonical packed bytes. If a commit for the
   key exists: same fingerprint returns the original receipt, a different fingerprint is a conflict.
3. Conditionally create the payload and its signing sibling. A duplicate is resolved by reading
   and verifying the winner's bytes, never by overwriting or deleting another writer's object.
4. Read back and verify bytes, hash, length and signer binding **before** the commit. A signer or
   policy failure means no commit and no success response.
5. The linearization point is the successful **create-once** initial commit record for the key,
   pinning exact object versions. This is not the OCS generic append, which allocates the next
   version. Timeout or conflict is resolved by an exact-key read of the primary. An unresolved
   outcome is a retryable "unavailable", never a guessed success or failure.
6. Index, audit and usage events are derived from a successful commit only, deduplicated by
   (tenant, run, fingerprint, event id), and recovered by reconciliation. An index failure does not
   undo a commit.
7. API shape (opt-in object mode only): 201 after commit and readback, 200 with the original
   receipt for a same-fingerprint retry, 409 for a different fingerprint. The default filesystem
   mode keeps today's duplicate-upload 409 unchanged. No 202 until a durable status endpoint exists.

The filesystem path keeps its existing atomic publish. A local no-replace or lock-based publish is
only claimed for a filesystem that has been tested; shared or network filesystems and object FUSE
mounts are not assumed to provide it.

### Reads, listing and indexes

- After a 201, an authorized GET on a healthy same primary returns that immutable version or an
  explicit integrity or availability failure, never a 404 caused by a lagging index. Resolution is
  by exact-key read, not by a LIST or a database row. There is no failover, async replica or
  cross-region read in the first slice.
- Reads materialize into an owner-only, request-owned temporary directory after bounded retrieval,
  integrity and decryption checks, and safe extraction. Jobs store a logical locator, not a local
  path, and no cache is keyed by run id alone. Replay safety modes are unchanged.
- Metadata, search and lineage are derived and rebuildable from committed records. The run id
  mapping to existing typed ids must be stable and tenant-qualified, not a fresh random id per
  retry. SQLite stays the single-process default; Postgres is not required for local mode.
- Listing keeps the current ordering and keyset pagination, and reports index freshness (degraded
  or lagging) instead of an empty or falsely complete page.
- A rebuild writes a separate index, compares it with an independent inventory, then publishes it.
  Without an independently held expected head or receipt, a missing tail cannot be told apart from a
  shorter history, so completeness is reported as **unknown**, not verified.

### Proposed interface (illustrative, not code)

A server-facing `CapsuleStore` protocol with `publish`, `resolve`, `materialize` (a context
manager yielding a read-only path), `scan_committed` and `reconcile` (dry-run by default). Deletion
is a separate lifecycle operation, not a generic `delete(key)`. A capability report states, per
backend, observed / unsupported / unknown for: conditional create, exact version pin and readback,
read and list consistency, lock readback, pagination, encryption and lifecycle. The adapter refuses
to start when a mandatory capability is missing; it never discovers capabilities by writing to
production. It reuses `WormAdapter` and OCS and adds only the narrow conditional-put, versioned-get
and retention-read operations, wrapped in bounded workers with timeouts and typed errors
(`InvalidCapsule`, `Conflict`, `NotFound`, `AccessDenied`, `IntegrityError`, `Unavailable`,
`OutcomeUnknown`, `PolicyViolation`, `UnsupportedOperation`).

Proposed config, opt-in only and never activated by `NOVA_S3_*` variables alone:

```yaml
capsule_storage:
  kind: filesystem        # default; "object" is explicit opt-in
  # object_backend: minio
  # profile: <operator-owned endpoint/bucket/region/key refs>
  # require_valid_seal: true
  # require_worm: true
```

Endpoints are chosen by the operator, never by a client. Credentials come from the operator's secret
mechanism. A local install imports no cloud SDK and makes no network call.

### Tenancy, encryption, retention, placement, recovery

Future design, stated as constraints on the first slice:

- **Tenancy:** one configured tenant. Object mode refuses multi-organization configurations. The
  existing shared-store acknowledgment is not treated as isolation. A multi-tenant launch needs
  isolation tests across every route, the database policies, caches and background workers.
- **Encryption:** TLS, provider encryption and the existing opt-in envelope wrapper. Key material
  never lives in a capsule or a public log. If encryption is required and unavailable, publishing
  fails; there is no plaintext fallback. An unreadable key is "undecryptable", not an invalid seal.
- **Retention:** an operator-approved policy before any remote upload, with no hard-coded retention
  period and no legal claim. Versioning alone is not WORM. The effective lock mode, until-time and
  version are read back from the backend and recorded, and `require_worm` never falls back to an
  unlocked write. The OCS chain log is not WORM today, so tamper detection is limited and is not a
  regulatory immutability claim.
- **Placement:** reuse the existing jurisdiction router. A missing mapping refuses the publish. A
  signed site declaration is not a proof of physical location.
- **Recovery:** the committed records are inventoried separately from the derived index, backups
  and keys. A lost index is rebuildable. A lost authoritative object, key, commit history or trust
  anchor may be unrecoverable. Vendor durability figures are not NovaFabric RPO or RTO.

### Failure behavior

Every failure below blocks the commit and returns a typed error: an invalid archive, redaction proof
or seal; a checksum or digest mismatch; a failed or partial upload; a signer failure; unenforced
retention; a wrong tenant, parent or region. A lost response after a commit resolves to the original
receipt on retry. An index failure after a commit leaves GET working and list degraded until
reconciliation. A row whose object is missing or corrupt is "unavailable", never "empty".

### Backend scope

| Backend | First-slice status |
|---|---|
| Local filesystem | default, unchanged |
| Local MinIO / S3-compatible | first spike target, a pinned release, after a licence and provenance check |
| AWS S3 | later; the same contract, no cloud account needed to review this RFC |
| Ceph RGW | later; separate conformance, no assumed S3 or lock equivalence |
| Azure Blob, GCS | later; an adapter exists, so each needs its own conformance first. This RFC adds no Azure activity |
| SQL BLOB, object FUSE mount | not recommended |

### Source-level gates to reproduce before the spike

These are hypotheses from reading the source, **not confirmed defects**:

1. The OCS content-address digest and the S3 native `ChecksumSHA256` are different hash domains; a
   strict backend is expected to reject the mismatch. Transport checksum must be computed
   independently without changing the existing digest identity.
2. The data put checks existence and then writes without a conditional-create header, and the GCS
   path locks in a second step. Each immutable object needs a conditional create.
3. The chain log is not WORM and hash links alone do not prove the latest tail. Tombstones must be
   resolved explicitly before an ordinary read or list.
4. Direct path consumers, unscoped listings and the score-append route are integration gates, not
   solved by adding an endpoint.

### Bounded spike (go/no-go gate for #237)

Hypothesis: one server instance can accept a valid sealed capsule and return and export the original
bytes through a real local S3-compatible service, expose no incomplete evidence, retry
deterministically and rebuild its index. A mocked test, or a conditional put of the log alone, is
not sufficient. Budget: one isolated loopback endpoint on a pinned image, one server, SQLite, two
independent writers, at most 20 small synthetic capsules, no real data or accounts, and no scale
benchmark.

| Check | Independent oracle | Pass condition |
|---|---|---|
| Filesystem baseline | independent path, size and SHA-256 inventory; offline verify | no new dependency, network call or response change |
| Endpoint preflight | raw SDK: conditional-create collision, exact-version read, checksum, retention readback | no overwrite; a missing capability blocks strict mode |
| Upload, get, export | offline verifier with a separately configured trust root | 201 only after a real commit; original bytes equal the oracle |
| Concurrency and retry | two processes, same and different content | one commit; 200 for the same content, 409 for different; provider version count checked |
| Fault injection | fail before and after each put and the commit; restart | no incomplete visible run; one receipt after retry |
| Corruption and rollback | corrupt, missing or wrong-version objects; bad sibling; omitted tail | fail closed; an unanchored rollback is reported unknown |
| Index loss | drop and rebuild the index twice | exact expected rows; no duplicates; no resurrected tombstone |
| Isolation | two scopes with distinct identities | zero cross-scope reads, lists or exports |
| Retention and encryption | wrong lock config; wrong key or binding; plaintext downgrade | strict mode rejects; no silent downgrade |
| Offline verification | clear temp and cache; re-export to an isolated verifier | needs no server, database, credentials or network |

Any failed core invariant is a NO-GO. A clean run supports only the tested single-node profile, not
HA, managed cloud, multi-tenant use or a legal WORM claim.

### Phases

1. This RFC accepted, with golden fingerprint vectors added.
2. Spike and capability preflight (above).
3. #237: the adapter behind an explicit opt-in, filesystem unchanged, with a MinIO integration test
   in `tests/integration`.
4. Later and separately: other backends, multi-tenant object mode, lifecycle and deletion, and
   `docs/architecture/deployment-topologies.md` updates once something ships.

## Drawbacks

- Large surface: ingest, read, list, replay, export, seal and index all need a verified-materialize
  path, and unsupported operations are refused in object mode.
- A create-once commit record and a new content fingerprint are new concepts that need golden
  vectors and a compatibility rule for existing OCS chains with several historical puts.
- Strict admission (sealed capsules only) excludes unsigned capsules from object mode at first.
- Without an external trust anchor, rollback or tail loss is detected only as "completeness unknown".
- Single primary, no failover: this does not deliver availability.

## Alternatives considered

- **Database BLOBs:** couples evidence to the database and its backup; rejected.
- **A new generic cloud storage engine or per-cloud forks:** duplicates OCS and its adapters;
  rejected in favor of one portable contract.
- **Object FUSE or network mounts under the existing directory code:** hides object semantics
  behind rename and fsync assumptions that are not guaranteed; rejected.
- **Dual-write with last-writer-wins:** no single authority; rejected.
- **Generic OCS append as the commit:** allocates the next version on retry, so it cannot give
  create-once identity by itself; a strict first-slot create is proposed instead.

## Prior art

ADR-0022 (object storage as raw-capsule source of truth) and ADR-0185 (opt-in envelope encryption,
experimental) are the in-repo precedent. The provider mechanisms this design leans on are S3
conditional writes, S3 strong read-after-write consistency and Object Lock, Azure conditional
headers and immutable storage, and GCS preconditions and object retention lock. Provider features
are not integration proof; each is a conformance item in the spike.

## Unresolved questions

1. The exact fingerprint encoding, and its golden vectors.
2. Where the independently held expected head or receipt lives, and who holds it.
3. Whether unsigned capsules are ever admitted in object mode.
4. The additive chain-record fields, versus a new namespace marker for strict commits.
5. Which MinIO release or alternative S3-compatible service passes the spike, after a licence check.
6. The acceptance criteria for tenant isolation before multi-tenant object mode.

## Adoption / migration plan

Nothing changes for existing users: the filesystem stays the default and no flag changes. A site
that opts in later starts a new store and copies capsules in by a separate, explicit, digest-pinned
import. There is no automatic migration, dual write or reinterpretation of existing OCS chains. The
public API and client changes are additive and opt-in, and need OpenAPI and client tests.

## Security and threat-model impact

This RFC touches the security posture (storage, keys, retention, tenant isolation, endpoints), so
the RFC process requires acceptance first. The constraints above are the public summary of the
impact: operator-chosen endpoints only, fail-closed reads, no plaintext or unlocked fallback under a
strict policy, explicit unsupported-operation errors, and no isolation claim beyond the one tested
tenant. Detailed threat analysis stays outside this document.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-11 | @MSKazemi | Initial draft from the #236 proposal packet; status Draft, window not started |
