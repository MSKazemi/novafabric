# RFC-0003 — Optional durable object storage for the server's finalized capsules

**Status:** Draft
**Authors:** @MSKazemi
**Reviewers:** @MSKazemi (maintainer); sponsor: none yet
**Comment window:** not started
**Related:** issue [#236](https://github.com/MSKazemi/novafabric/issues/236) (this decision), issue [#237](https://github.com/MSKazemi/novafabric/issues/237) (implementation, blocked on this RFC), epic [#228](https://github.com/MSKazemi/novafabric/issues/228), [ADR-0022](../decisions.md)

**Implementation status.** An **experimental**, opt-in S3-compatible capsule store exists
(`server/s3_capsule_store.py`, `backend: s3`): upload, get and list for one organization, sealed
capsules only, no Object Lock, no high availability; evidence export and seal verification read a checked
temporary copy
([what it does and refuses](../ops/server-deployment.md#s3-capsule-store-experimental)). It is built
on the S3 helper `storage/nova_object_store.py`, not on the Object Capsule Store (OCS). The
filesystem stays the default. **Everything else below is future design**: the capsule fingerprint,
the idempotent 200 retry, read-through for replay, Object Lock enforcement, a capability report and the other backends. Accepting this RFC would not by itself
change a default, a schema or a CLI flag. This revision (2026-12-22) re-checked each statement
against the code on `main`; nothing was executed or load-tested for it. The earlier draft was a source
review at v0.110.0.

## Summary

Keep the filesystem as the default server capsule store. Keep one **opt-in** object-storage mode, the
existing experimental `S3CapsuleStore`, behind the existing `CapsuleStore` interface, instead of
building a second storage engine, routing the server through the OCS chain, or putting capsule bytes
in a database. The first slice covers one configured tenant and one primary storage authority. A
capsule becomes visible only after a conditional, create-once commit object that pins the exact
stored bytes. Failures are explicit. Evidence export and seal verification read the same
immutable bytes through a verified temporary copy (**works today**, experimental); replay is
**future design** and refuses.
A bounded spike against a real, Apache-2.0 S3-compatible service must pass before the store is
called anything beyond experimental. This RFC does not claim high availability, stateless server
replicas, multi-tenant object storage or a legal retention guarantee.

## Motivation

Evidence from the source review (the paths are the public ones):

- The server ingests, reads, lists, replays, exports and seals capsules through a local directory
  (`server/ingest.py`, `server/routes/capsules.py`, `replays.py`, `evidence.py`, `seal.py`). A
  second server replica, or a replaced node, cannot see a capsule another worker wrote unless they
  share a filesystem. That blocks managed-runtime and stateless deployment guides.
- `object_capsule_store/` has a content-addressed put protocol, a hash-linked manifest chain, S3,
  MinIO, Ceph, Azure and GCS adapters, an opt-in envelope-encryption wrapper and a rebuild path. It
  is **experimental** and used by backup, export, import, rebuild and sovereignty checks. No server code imports it.
- The server has its own experimental store, `S3CapsuleStore`. Its tests run against an in-memory
  fake and against a real SeaweedFS S3 gateway (round trip, two concurrent writers, a changed
  object, rejected credentials). It does not set Object Lock, does not serve replay, and has no failure-injection or retention
  test. Evidence export and seal verification are tested against the in-process bucket. The OCS integration test against
  MinIO is a skipped placeholder.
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
lineage indexes. The local filesystem remains the default. **Works today (experimental):** final
capsule ingest, get, list, Evidence Bundle export and seal verification (the last two read a
temporary copy that `CapsuleStore.materialize` checks file by file and removes when the request
ends; an unreachable store is `503`, a capsule that fails a check is `500`, and no bundle is written
in either case). Server upload stays distinct from the
non-blocking workload capture path, which never does cloud IO.

Refused in object mode today with `501 unsupported_with_object_store`: governed delete and bulk
delete, score submission, replay, registration suggestions and usage reports. Replay and score append need their own design, because they write. Retention
transitions and in-place rewrite are out of scope. There is no silent fallback to a directory. No
new top-level artifact is introduced: the only formats stay Run Capsule and Evidence Bundle.

**One interface, one object backend.** The server reaches storage only through `CapsuleStore`
(`server/capsule_store.py`). `S3CapsuleStore` is the single object backend, on the S3 helper
`NovaObjectStore`. The OCS is **not** in the server's write path (see Alternatives considered).

### Identities

Three identities are kept apart. **Today** the commit object holds the run id, a random `publish_id`
(it tells one writer's commit from another writer's equal one) and a SHA-256 and size per file and
directory entry; there is no capsule-level fingerprint and no OCS digest. The capsule-level
fingerprint below is **future design**.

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

**Works today (experimental), checked against `s3_capsule_store.py`:** reject an unsafe run id, a
link, a special file or an unsealed or broken-seal capsule before any remote write; write each file
as a content-addressed blob and read it back by SHA-256 and size; create the commit object last with
`If-None-Match: *`; settle an unclear answer to the commit by reading it back (the same bytes mean
success, other bytes mean "already stored", nothing means "unavailable"); the second upload of a
stored run id is `409`, also with identical content. Start-up writes a probe key twice and refuses a
service that overwrites. The upload route does **not** check a redaction proof, and a failed upload
can leave orphan blobs under the run prefix (no commit, so no visible capsule; the store does not
remove them). The numbered design below is the target, not the current behavior.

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
7. API shape (opt-in object mode only): 201 after commit and readback (**works today**), 409 for a
   different fingerprint (today: 409 for any second upload), and **future design**: 200 with the
   original receipt for a same-fingerprint retry. The default filesystem mode keeps today's
   duplicate-upload 409 unchanged. No 202 until a durable status endpoint exists.

The filesystem path keeps its existing atomic publish. A local no-replace or lock-based publish is
only claimed for a filesystem that has been tested; shared or network filesystems and object FUSE
mounts are not assumed to provide it.

### Reads, listing and indexes

- After a 201, an authorized GET on a healthy same primary returns that immutable version or an
  explicit integrity or availability failure, never a 404 caused by a lagging index. Resolution is
  by exact-key read, not by a LIST or a database row. There is no failover, async replica or
  cross-region read in the first slice.
- Reads materialize into an owner-only, request-owned temporary directory after bounded retrieval
  and integrity checks (**works today** for get: every size and digest, the run id and the seal are
  checked, and a failure is `500 capsule_integrity_failed`; decryption is future design). Jobs store a logical locator, not a local
  path, and no cache is keyed by run id alone. Replay safety modes are unchanged.
- Metadata, search and lineage are derived and rebuildable from committed records. The run id
  mapping to existing typed ids must be stable and tenant-qualified, not a fresh random id per
  retry. SQLite stays the single-process default; Postgres is not required for local mode.
- Listing keeps the current ordering and keyset pagination. **Works today:** the index is a separate,
  derived SQLite file, rebuilt from the commit objects; a capsule whose commit cannot be read, or
  whose files are not all listed at their sizes, is listed as `unreadable`, while a change at the
  same size shows only when the capsule is read; an unreachable store is `503`, not an empty list.
  **Future design:** an explicit
  index-freshness report (degraded or lagging).
- A rebuild writes a separate index, compares it with an independent inventory, then publishes it.
  Without an independently held expected head or receipt, a missing tail cannot be told apart from a
  shorter history, so completeness is reported as **unknown**, not verified.

### Interface and configuration

**Works today.** `CapsuleStore` has `staging_dir`, `exists`, `has_capsule`, `publish`, `materialize`
(a context manager yielding a read-only path), `open_index`, `index_published`, `sync_index` and
`scan_manifests`. Its typed errors are `CapsuleAlreadyStoredError`, `CapsuleNotStoredError`,
`CapsuleNotSealedError`, `CapsuleRejectedError`, `CapsuleStoreUnavailableError` (`503`),
`CapsuleStoreIntegrityError` (`500`) and `CapsuleStoreUnsupportedError`. Any failure of the object
store becomes "unavailable", never "absent". Configuration, opt-in only and never activated by
`NOVA_S3_*` variables:

```yaml
capsule_store:
  backend: s3             # default: filesystem
  bucket: nova-capsules   # required with s3
  prefix: nova
  endpoint_url: https://s3.example.org   # omit for AWS S3
  allow_insecure_endpoint: false         # plain http is otherwise loopback only
```

**Future design.** A capability report states, per backend, observed / unsupported / unknown for:
conditional create, exact version pin and readback, read and list consistency, lock readback,
pagination, encryption and lifecycle; `resolve` and `reconcile` (dry-run by default) operations;
deletion as a separate lifecycle operation, not a generic `delete(key)`; and these proposed keys:

```yaml
capsule_storage:
  require_valid_seal: true   # today the s3 store always requires a valid seal
  require_worm: true         # not implemented: no Object Lock is set or read back
```

Endpoints are chosen by the operator, never by a client (**works today**: credentials come from the
AWS environment, files or instance role, never from the config file). A local install imports no
cloud SDK and makes no network call (**works today**: `boto3` is imported only when the store is
configured; extras `worm-s3` or `scale`).

### Tenancy, encryption, retention, placement, recovery

Future design, stated as constraints on the first slice:

- **Tenancy:** one configured tenant. **Works today:** the server refuses to start with the s3 store
  when more than one organization exists, even if the shared-store acknowledgment is given; the
  acknowledgment is not treated as isolation. A multi-tenant launch needs
  isolation tests across every route, the database policies, caches and background workers.
- **Encryption:** TLS and provider encryption are the operator's. The s3 store applies **no**
  NovaFabric envelope encryption today; the OCS has an opt-in wrapper that the server does not use,
  so wiring it in is future design. Key material never lives in a capsule or a public log. If encryption is required and unavailable, publishing
  fails; there is no plaintext fallback. An unreadable key is "undecryptable", not an invalid seal.
- **Retention:** today the s3 store sets no Object Lock and `nova backup` does not read the bucket.
  Future design: an operator-approved policy before any remote upload, with no hard-coded retention
  period and no legal claim. Versioning alone is not WORM. The effective lock mode, until-time and
  version are read back from the backend and recorded, and `require_worm` never falls back to an
  unlocked write. The OCS chain log is not WORM today, so tamper detection is limited and is not a
  regulatory immutability claim.
- **Placement:** reuse the existing jurisdiction router (future design; the s3 store does not call it). A missing mapping refuses the publish. A
  signed site declaration is not a proof of physical location.
- **Recovery:** the committed records are inventoried separately from the derived index, backups
  and keys. A lost index is rebuildable (**works today**: delete the index file and the next list
  rebuilds it from the commit objects). A lost authoritative object, key, commit history or trust
  anchor may be unrecoverable. Vendor durability figures are not NovaFabric RPO or RTO.

### Failure behavior

Every failure below blocks the commit and returns a typed error. **Works today:** an invalid archive
or seal, a link or special file, a digest or size mismatch on readback, a failed or partial upload,
an unreachable store. **Future design:** an invalid redaction proof, a signer failure, unenforced
retention, a wrong tenant, parent or region. A lost response after a commit resolves to the original
receipt on retry. An index failure after a commit leaves GET working and list degraded until
reconciliation. A row whose object is missing or corrupt is "unavailable", never "empty".

### Backend scope

| Backend | Status |
|---|---|
| Local filesystem | default, unchanged |
| SeaweedFS (Apache-2.0) | the tested S3-compatible backend: a pinned image (by digest) in the nightly scale gate and in `tests/server/test_s3_capsule_store_seaweedfs.py`; the spike target |
| AWS S3 | later; the same contract, no cloud account needed to review this RFC; the start-up check for conditional create applies to any backend |
| MinIO | not used: its AGPL-3.0 licence is outside the project's dependency policy for a default dependency or test backend. An operator's own MinIO is an ordinary S3-compatible service, untested here |
| Ceph RGW | later; separate conformance, no assumed S3 or lock equivalence |
| Azure Blob, GCS | later; OCS adapters exist, but the server store has none, so each needs its own conformance first. This RFC adds no Azure activity |
| SQL BLOB, object FUSE mount | not recommended |

### Source-level gates

The first three were hypotheses about the OCS put path. The server store does not use that path, so
they now apply to the OCS only, unless the server is ever routed through it. They are kept so that
decision stays visible:

1. The OCS content-address digest and the S3 native `ChecksumSHA256` are different hash domains. The
   server store keeps its own SHA-256 and size per file and reads each object back, so it does not
   depend on a provider checksum.
2. The OCS data put checks existence and then writes without a conditional-create header. The server
   store creates its commit object with `If-None-Match: *` and refuses to start on a service that
   ignores it. Blobs are written unconditionally under a content-addressed key inside the run
   prefix; a second writer of the same run writes the same bytes to the same key.
3. The OCS chain log is not WORM and hash links alone do not prove the latest tail. The server store
   has no chain: a deleted commit object reads as "not stored", a deleted blob as "damaged", and a
   rollback of the whole bucket cannot be told apart from a shorter history (still **unknown**, see
   below).
4. **Still open:** direct path consumers, unscoped listings and the score-append route are
   integration gates, not solved by adding an endpoint. The routes listed under Decision and scope refuse
   object mode today; each needs its own design before it can work. Evidence export and seal
   verification now read through `materialize()`, which downloads the whole capsule per request.

### Bounded spike (go/no-go gate for #237; partly covered)

Hypothesis: one server instance can accept a valid sealed capsule and return and export the original
bytes through a real local S3-compatible service, expose no incomplete evidence, retry
deterministically and rebuild its index. A mocked test is not sufficient. Budget: one isolated
loopback endpoint on a pinned SeaweedFS image, one server, SQLite, two independent writers, at most
20 small synthetic capsules, no real data or accounts, and no scale benchmark. **Already tested
against SeaweedFS:** a sealed round trip, two writers racing on one run id (one wins), a changed
object refused, rejected credentials reported as unavailable, an evidence export through the server
that returns the stored capsule file for file, and a changed object refused by export and seal
verification (`500`, no bundle). **Not yet tested:** fault injection before and after each put,
index loss, retention and lock readback, isolation, and any route beyond upload, get, list,
evidence export and seal verification.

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
3. #237: **partly done.** The adapter exists behind an explicit opt-in with the filesystem unchanged,
   and has a SeaweedFS test in `tests/server`; evidence export and seal verification read through
   `materialize()`. Remaining: Object Lock enforcement with readback, then credential-rotation and fault-injection
   tests.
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
- **Routing the server through the OCS (hash-linked chain log and WORM adapters):** rejected. Its
  generic append allocates the next version on retry, so it cannot give create-once identity by
  itself; its chain log is not WORM; and it would add a second commit protocol beside the one the
  server store already has. A per-run commit object created with `If-None-Match: *` is the
  linearization point instead.
- **MinIO as the reference backend:** rejected on licence (AGPL-3.0); SeaweedFS is the tested
  backend.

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
5. Whether Object Lock (COMPLIANCE mode, readback of mode and until-time) works on SeaweedFS, or
   needs another Apache-2.0 or cloud-provider conformance target. The spike must answer this.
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
| 2026-12-22 | @MSKazemi | Aligned with the code on `main`: the experimental `S3CapsuleStore` exists and is built on `NovaObjectStore`, not the OCS; MinIO replaced by SeaweedFS in the spike; implemented and future statements labelled. Status unchanged: Draft, window not started |
