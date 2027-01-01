# RFC-0003 — Optional durable object storage for the server's finalized capsules

**Status:** Draft
**Authors:** @MSKazemi
**Reviewers:** @MSKazemi (maintainer); sponsor: none yet
**Comment window:** not started
**Related:** issue [#236](https://github.com/MSKazemi/novafabric/issues/236) (this decision), issue [#237](https://github.com/MSKazemi/novafabric/issues/237) (implementation), epic [#228](https://github.com/MSKazemi/novafabric/issues/228), [ADR-0022](../decisions.md)

**How to read this document.** Each statement about behavior carries one of three labels:

- **Works today (experimental):** in the code on `main`, off by default, and covered by a test.
- **Planned:** proposed here, not in the code.
- **Not claimed:** outside this RFC, listed so that nobody assumes it.

Accepting this RFC would not by itself change a default, a schema or a CLI flag. This revision
(2026-12-24) was checked against the source; no load test was run for it.

## Summary

Keep the filesystem as the default server capsule store. Keep one **opt-in** object-storage mode, the
existing experimental `S3CapsuleStore`, behind the existing `CapsuleStore` interface. It works with
any S3-compatible service that honours conditional create (`If-None-Match: *`). Do not build a second
storage engine, do not route the server through the Object Capsule Store (OCS), and do not put
capsule bytes in a database.

A capsule becomes visible only through a create-once commit object that pins the size and SHA-256 of
every stored file. An upload is acknowledged only after every file was read back and the commit was
confirmed. A store that does not answer is reported as unavailable, never as "not found".

This RFC does not claim high availability, stateless server replicas, multi-tenant object storage or
a legal retention guarantee.

## Motivation

- With the default store, the server keeps capsules in a local directory. A second server replica, or
  a replaced node, cannot see them unless the nodes share a filesystem.
- Postgres and Helm work (#223, #224) hardened the metadata path. It does not make capsule bytes
  durable: a Postgres-backed server with a local capsule directory is still single-node for evidence.
- An experimental object store now exists in the server. Its contract needs a decision before more
  is built on it, and [the RFC process](../governance/rfc-process.md) requires an accepted RFC for a
  storage or backend change.

## Current state

### What works, and what does not

| Operation with `backend: s3` | State |
|---|---|
| Upload, get, list | works today (experimental) |
| Evidence export, seal verification | works today (experimental), on a checked temporary copy |
| Object Lock: refuse a bucket or a write without COMPLIANCE retention | works today (experimental), opt-in with `require_object_lock` |
| A limit on concurrent downloads | works today (experimental), `max_concurrent_downloads` |
| Governed delete, bulk delete | refused with `501` |
| Score submission | refused with `501` |
| Replay: start, status, events, delete | refused with `501` |
| Registration suggestions | refused with `501` |
| Usage report and usage export | refused with `501` |
| Creating a second organization | refused with `501` |
| Storage quotas, usage metering, more than one existing organization | the server does not start |
| Migration from or to the capsule directory | not implemented |
| `nova backup` of the bucket | not implemented; back up the bucket yourself |

The error code of each `501` is `unsupported_with_object_store`. The routes are `DELETE
/v0/capsules/{run_id}`, `POST /v0/capsules/bulk-delete`, `POST /v0/capsules/{run_id}/scores`, every
`/v0/replays` route, `GET /v0/runs/suggest-register`, `GET /v0/usage`, `GET /v0/usage/export`, and
`POST /v0/orgs` once an organization exists. None of them falls back to the local capsule directory.
The operator's view is in
[server deployment](../ops/server-deployment.md#s3-capsule-store-experimental).

### Two object-storage modules, one used by the server

- `server/s3_capsule_store.py` is the server's store. It uses the S3 helper
  `storage/nova_object_store.py`.
- `object_capsule_store/` (OCS) is a separate, experimental library: a content-addressed put
  protocol, a hash-linked commit chain, optional envelope encryption, and adapters for S3, two
  S3-compatible variants (MinIO, Ceph RGW), Azure Blob and GCS. Backup, restore and rebuild use it.
  No server module imports it.

### What has been tested, and against what

| Evidence | In-process stand-in | Real SeaweedFS S3 gateway |
|---|---|---|
| Sealed round trip | yes | yes |
| Two writers for one run id | yes | yes |
| Changed or lost object | yes | yes |
| Rejected credentials | yes | yes |
| Evidence export; export and seal verification of a changed object | yes | yes |
| Failure before each store call of a publish; lost answer after each write | yes | no |
| Credential rotation | yes | no |
| Download limit | yes | no |
| Isolation between two key prefixes in one bucket | yes | no |
| Object Lock: a bucket without it is refused | yes | yes |
| Object Lock: a locked write is confirmed | yes | no |

The tests are `tests/server/test_s3_capsule_store*.py` and
`tests/server/test_object_mode_export_and_seal_verify.py`. SeaweedFS (Apache-2.0) runs from an image
pinned by digest. No other service has been tested with the server's store, AWS S3 included.

## Detailed design

### One interface, one object backend

**Works today (experimental).** `CapsuleStore` (`server/capsule_store.py`) has `staging_dir`,
`exists`, `has_capsule`, `publish`, `materialize`, `open_index`, `index_published`, `sync_index` and
`scan_manifests`. `materialize` lends a capsule as a read-only directory until its context exits.
`S3CapsuleStore` is the only object backend. A route that needs a directory uses `materialize` or
refuses with `501`.

```yaml
capsule_store:
  backend: s3                  # default: filesystem
  bucket: nova-capsules        # required with s3
  prefix: nova
  endpoint_url: https://s3.example.org   # omit for AWS S3
  allow_insecure_endpoint: false         # plain http is otherwise loopback only
  require_object_lock: false             # true: refuse without COMPLIANCE retention
  max_concurrent_downloads: 16           # per server process
```

The operator chooses the endpoint; a client cannot. `NOVA_S3_*` variables never select this store.
Credentials come from the usual AWS sources, never from the config file. `boto3` is imported only
when the store is configured (extra `worm-s3` or `scale`), so a local install loads no cloud SDK and
makes no network call for it.

### Stored layout and identity

**Works today (experimental).**

```text
<prefix>/blobs/<run_id>/<sha256>    one object per distinct file content
<prefix>/commits/<run_id>.json      names every directory and file, with size and SHA-256
```

- The key of a capsule is its run id under one configured prefix. The server serves one organization
  in this mode, so the prefix is not derived from a tenant.
- The commit also holds a random `publish_id`, which tells one writer's commit from another's equal
  one.
- The pin is on **content**, not on a provider version id or ETag.
- There is no capsule-level fingerprint. **Planned**, only if question 1 below is answered that way.
- Only a capsule whose own NovaSeal seal verifies is accepted. The store never re-signs a capsule.

### Publishing

**Works today (experimental).** At start-up the server creates a probe key twice and refuses to start
if the second create succeeds. For each upload:

1. Unpack into a local staging directory.
2. Refuse, before any write to the bucket: a run id that is taken or unsafe, a link or special file,
   a missing or broken seal, and a manifest that a later read would refuse.
3. Write each file as a blob, read it back, and compare size and SHA-256.
4. Create the commit object last, with `If-None-Match: *`. This is the point where the capsule becomes
   visible.
5. Answer `201`.

Blobs are written without a condition: their key contains their digest, so a second writer of the
same run writes the same bytes to the same key. The upload route does **not** check a redaction
proof, so redact before you upload. The index row is derived later, from the commit.

### What a partial or failed write leaves behind

**Works today (experimental).** The invariant: a capsule is visible whole or not at all, and `201`
means it was read back and committed.

| What happens | Answer | Is the capsule visible? | A retry of the same upload |
|---|---|---|---|
| Not sealed, or the seal is broken | `422 capsule_not_sealed` | no, nothing written | same answer |
| A link, a special file, or a manifest that could not be served | `400` | no, nothing written | same answer |
| The run id is already stored | `409`, also for equal content | the stored one, unchanged | same answer |
| A file write or its read-back fails | `503 capsule_store_unavailable` | no; some blobs may remain | goes through |
| A file reads back with other bytes | `500 capsule_integrity_failed` | no; some blobs may remain | writes the file again |
| The server stops before the commit | no answer | no; some blobs may remain | goes through |
| The answer to the commit is lost, and the commit reads back as ours | `201` | yes, complete | `409` |
| The answer to the commit is lost, and it cannot be read back | `503` | **unknown**; complete if visible | `409` if it was stored, otherwise goes through |
| `require_object_lock`: a file has no confirmed retention | `503` | no | depends on the bucket's retention rule |
| `require_object_lock`: only the commit has no confirmed retention | `503` | **yes**, complete | `409` |
| The client loses the `201` | none received | yes, complete | `409` |

So a `503` on upload does not prove that nothing was stored. A client settles it with
`GET /v0/capsules/{run_id}`. The store never removes the blobs of a failed upload, and no `nova` command
lists or removes them (**planned**); the server guide has
[a read-only script that lists them](../ops/server-deployment.md#files-left-by-an-interrupted-upload).
They are never served, because no commit names them.

### Reading and listing

**Works today (experimental).**

- A get, an export and a seal verification download the whole capsule into a temporary directory.
  They check every size and digest, the run id and the seal, and remove the copy when the request
  ends. A failed check is `500 capsule_integrity_failed`. No partial content is served and no bundle
  is written.
- A store that does not answer is `503 capsule_store_unavailable`, never `404` and never an empty list.
- When all download slots are taken, the answer is `503 server_busy` with `Retry-After`.
- The list reads a separate SQLite index that is rebuilt from the commit objects. It shows a capsule
  as `unreadable` when its commit cannot be read or a file is not listed at its size. It does not see
  a file changed in place at the same size, nor a broken seal: only a read does.
- Losing the index loses no evidence. The next list request rebuilds it.

### Lineage

**Works today (experimental).** Lineage is not part of the commit. An upload writes no lineage rows,
with either store. `/v0/lineage/*` reads the rows in the server's `registry.db`, written by a capture
that used the same database or by `nova lineage import`. For a run that was only uploaded, provenance
and blast radius answer `known: false` (`known: null` to a caller limited to a workspace), so an
empty list is not read as "nothing depends on it". Losing that database loses lineage rows, not
capsules, and nothing rebuilds them from the bucket. A command that does is **future design**.

### What the store cannot detect

- A deleted commit object reads as "not stored". A rollback of the whole bucket looks like a shorter
  history. Without an expected list held somewhere else, completeness is **unknown**.
- A whole capsule replaced by another validly sealed capsule with the same run id is accepted.
- A lost or overwritten blob is detected and refused, not repaired. Bucket versioning and the
  operator's own copy are the way back.

### Tenancy, encryption, retention, placement

- **Tenancy.** One organization (**works today**). Multi-tenant object mode is **not claimed**; it
  needs its own design and isolation tests on every route, cache and background task.
- **Encryption.** TLS and encryption in the bucket are the operator's. The store applies no
  NovaFabric envelope encryption. Adding it is **planned** at most, and must fail closed: no
  plaintext write when encryption is required.
- **Retention.** The server sets no lock itself. With `require_object_lock: true` it refuses to start
  unless the bucket's default retention is COMPLIANCE, and refuses to acknowledge a write that S3 does
  not report as locked (**works today**, experimental). Versioning alone is not write-once storage.
  This is not a legal retention guarantee.
- **Placement.** The operator chooses the bucket and its region. The store does not call the OCS
  jurisdiction router and records no region.

### Backends

The requirement is the behavior, not the vendor: S3 API, `If-None-Match: *` on `PutObject`, and
reads and listings that show a completed write.

| Backend | State |
|---|---|
| Local filesystem | default |
| SeaweedFS (Apache-2.0) | the reference for tests: a real gateway from a pinned image |
| Any other S3-compatible service, AWS S3 included | expected to work if it passes the start-up check; **untested** here |
| Azure Blob, GCS | the server has no store for them; each would need its own conformance test |
| Database BLOBs, a bucket mounted as a filesystem | not recommended, see Alternatives considered |

A backend that the project recommends, ships in an example or runs in its tests must have a licence
that the [dependency policy](../../CONTRIBUTING.md) allows by default. An operator can still point the
server at any service they already run.

### Remaining gate before "experimental" is dropped

**Planned.** All of it runs against a real, permissively licensed S3-compatible service, with
synthetic capsules only.

| Check | Pass condition |
|---|---|
| Failure before each store call, and a lost answer after each write | no incomplete capsule is visible; the table above holds |
| Index loss, and two list requests at once | the same rows after a rebuild; no request fails on the other |
| Object Lock, positive case | COMPLIANCE retention is read back for every file and the commit |
| Credential expiry during an upload | `503`, no commit, and recovery without wrong answers |
| Two prefixes in one bucket | no read, list or export crosses over |
| Offline verification of an exported bundle | works with no server, database, credentials or network |

A failed check stops the promotion. A pass supports only the tested single-server profile.

### Phases

1. **Done (experimental):** upload, get, list, export, seal verification, the Object Lock check and the
   download limit.
2. Decide the open questions below and accept or reject this RFC.
3. Run the remaining gate.
4. Later, each with its own design: replay, score submission and governed delete in object mode; a
   report of leftover blobs; other backends; multi-tenant object mode.

## Drawbacks

- Object mode is a reduced feature set. Operators who need delete, replay or scores must stay on the
  filesystem.
- Each get, export or seal verification downloads the whole capsule.
- Each list request lists every commit and blob under the prefix, one store request per 1,000 objects.
- Unsealed capsules, which the filesystem store accepts, are refused.
- Failed uploads can leave blobs that cost storage.
- One server and one primary store: this does not deliver availability.

## Alternatives considered

- **Database BLOBs:** couples evidence to the database and its backup.
- **A generic storage engine, or one fork per cloud:** more code for the same contract.
- **A bucket mounted as a filesystem under the existing directory code:** hides object semantics
  behind rename and fsync assumptions that may not hold.
- **Writing to both stores, last writer wins:** no single authority.
- **Routing the server through the OCS:** its append takes the next version number, so a retry is a
  second commit and not the same one; its commit log is not write-once; and it would add a second
  commit protocol.

## Prior art

ADR-0022 (object storage as the raw-capsule source of truth) and ADR-0185 (opt-in envelope
encryption, experimental) are the in-repository precedent. The design relies on two S3 mechanisms,
conditional writes and Object Lock. A provider documenting a feature is not proof that this
integration works with it; that is what the gate is for.

## Unresolved questions

Five decisions are open. The recommendations are the author's, not decisions.

1. **What should a retry of an identical upload answer?**
   - (a) `409`, as today; the client checks with a get.
   - (b) `200` with the original receipt, which needs a versioned capsule-level fingerprint with
     published test vectors.
   - *Recommendation:* (a) for acceptance. Add (b) later as an additive change if clients need it.
2. **What does a commit pin?**
   - (a) Size and SHA-256 of each file, as today.
   - (b) Those, plus the provider's version id of each object.
   - *Recommendation:* (a). It detects every change to a file and works on services without
     versioning. (b) would help recovery, not detection.
3. **How strong should the Object Lock rule be?**
   - (a) An opt-in check of the bucket's own retention, as today.
   - (b) The server sets a retention period on each object.
   - (c) Object mode always requires Object Lock.
   - *Recommendation:* (a). The operator owns the retention period, and a locked object cannot be
     removed early. Make no claim until the positive case passes on a real service.
4. **Should object mode ever accept unsealed capsules?**
   - (a) No, as today.
   - (b) Yes, marked as unsealed in every answer.
   - *Recommendation:* (a). The seal is the only check that does not depend on the bucket.
5. **When can this RFC be accepted?**
   - (a) Now, for the contract as built, with the store still labelled experimental until the
     remaining gate passes.
   - (b) Only after the remaining gate passes.
   - *Recommendation:* (a). It fixes the contract that the gate then tests.

## Adoption / migration plan

Nothing changes for existing users: the filesystem stays the default. A site that opts in starts with
an empty store. Capsules already in the capsule directory are not copied and are not listed, and
switching back does not copy bucket capsules back. An explicit import that checks digests is
**planned**, not designed. The commit object carries `format: 1`; a change to it needs a new number
and a reader for the old one.

## Security and threat-model impact

This RFC touches storage, retention, tenant isolation and endpoints, so the process requires
acceptance before the store stops being experimental. Its constraints are: endpoints chosen only by
the operator, reads that fail closed, no silent fallback to a local directory, explicit errors for
unsupported operations, and no isolation claim beyond one organization. Anyone who can write to the
bucket can delete capsules, and "What the store cannot detect" lists what would go unnoticed.

## Decision log

| Date | Author | Note |
|---|---|---|
| 2026-12-11 | @MSKazemi | Initial draft from the #236 proposal packet; status Draft, window not started |
| 2026-12-22 | @MSKazemi | Aligned with the code: the experimental `S3CapsuleStore` exists and does not use the OCS; SeaweedFS is the test backend |
| 2026-12-24 | @MSKazemi | Checked again against the code: Object Lock check, download limit, full `501` list, outcomes of a failed write, and test coverage added; backend requirement stated as behavior, not vendor; open questions reduced to five with options. Status unchanged: Draft, window not started |
