# Data residency — jurisdiction-aware capsule placement

**Status: experimental** (ADR-0247, first slice). Placement enforcement over
the object capsule store. Jurisdiction site seals, which shipped earlier
(v0.83.0), are signed jurisdiction claims.

**NovaFabric does not prove where data physically is.** A valid site seal and a
routed write can both be true while a copy of the same bytes, their ciphertext,
a backup or a replica is stored, read or processed somewhere else.

## What each level of assurance needs

| Level | What it establishes, at most | Evidence needed | What NovaFabric provides | Status |
|---|---|---|---|---|
| **Assertion** — operator-attested location | Someone states where the data belongs | A statement from an accountable operator | The tenant → jurisdiction map you write, and the jurisdiction string a signer puts in a seal. Neither is checked against infrastructure. There is no capture-time jurisdiction field on a capsule | **experimental** (map and seal); capsule field **future design** |
| **Cryptographic integrity** — jurisdiction-designated key signature (claim) | The holder of the key you registered for a jurisdiction signed this digest with that declared jurisdiction | The seal, a trusted registry of jurisdiction public keys, and your own check that the digest matches the bytes you hold. How the private key is held is your evidence to supply | `issue_site_seal` / `verify_site_seal` (Python API only; no `nova` command, and capture and `nova verify` do not use them) | **experimental** |
| **Storage control** — storage-policy enforcement | Writes and checked reads that go through the router follow the configured rules | Your router configuration, and evidence that every access path uses it | `JurisdictionRoutingAdapter` routes writes to the backend you registered and `get_object_checked` applies `ResidencyPolicy` to reads (Python API only) | **experimental** |
| **Storage control** — infrastructure access restriction | The storage and compute platform itself refuses other locations and other access paths | Platform configuration and logs: bucket or disk region, replication and backup targets, IAM and network rules, support access | Not provided. You configure and evidence this on your own platform | not provided |
| **Independent third-party audit** — independently evidenced physical residency | A party independent of the operator checked where copies are held and processed, for a stated scope and period | That party's report over the infrastructure, backups, replicas and access paths | Not provided. A seal or a capsule can be one input to such an audit, not its result | not provided |

A higher row is not implied by a lower one. Whether any of these meets a legal
or regulatory requirement is a question for legal review; NovaFabric makes no
such determination.

## What verifiable EU data-location evidence would need

**Status: future design.** NovaFabric has no command, API, capsule field or
bundle section that collects or verifies the evidence below. This is the bar a
claim such as "this data stayed in the EU" would have to meet.

A claim can be checked only if it states its **scope**: which data (by digest, or
by store and prefix), which copies, the time interval, what "EU" means (the list
of regions or sites), and what was not examined. Outside that scope the answer is
*unknown*, not *yes*.

| What could put the data, or access to it, outside the EU | Evidence that would have to cover it |
|---|---|
| Primary storage and compute | Platform records of where each disk, bucket, database and compute node is, issued by the platform or site operator |
| Backups, snapshots, replicas and failover targets | The complete list of copy targets and their locations, the replication and failover configuration, and logs for the interval |
| Logs, traces, lineage, exports and telemetry | Destinations of every log, export and support bundle, including control-plane metadata and cross-jurisdiction lineage queries |
| Reads and processing from outside | Identity, network and access policy, and access logs showing that no path bypasses them |
| Operator, vendor and support access | Who can administer the platform, from where, under which contract, and the access records |
| Encryption keys and key management | Where keys are held, who can use them, and the key-service policy and usage logs |
| A stolen or misplaced signing key | Custody, rotation and revocation records for the key behind a site seal |
| Deletion and retention | Policy and records showing what happens to every copy |

For this to be verifiable rather than asserted, each piece of evidence also needs
a named issuer, a way to authenticate the issuer, the scope and time interval it
covers, and its stated limits. Independently evidenced residency further requires
a party independent of the operator to have checked it.

A provider's region name or a "sovereign cloud" offering is one input to the
first row. It is not evidence for the others. None of this requires a cloud:
on-premises and air-gapped sites can keep the same kinds of records. Location
evidence also does not by itself answer whether a transfer, or an authority's
request for access, is lawful (in the GDPR, see Articles 44–49).

## What the router does today

A `JurisdictionRoutingAdapter` wraps your per-region WORM backends and routes
each tenant's capsules to the backend registered for that tenant's
jurisdiction:

```yaml
# jurisdictions.yaml
tenants:
  acme: EU
  globex: US
allow_cross_read:
  EU: [CH]        # directional: CH readers may read EU data; nothing else may
```

```python
from novafabric.object_capsule_store.jurisdiction_router import (
    JurisdictionRoutingAdapter, load_jurisdiction_config,
)

tenants, policy = load_jurisdiction_config(Path("jurisdictions.yaml"))
store = JurisdictionRoutingAdapter(
    routes={"EU": eu_backend, "US": us_backend},
    tenant_jurisdictions=tenants,
    default=default_backend,
    residency_policy=policy,
)
```

Three rules, enforced not documented:

- **Fail closed at write time.** A tenant mapped to a jurisdiction with no
  registered backend gets a refused write with a typed error, not a fallback to
  another backend. The router cannot tell whether the backend you registered as
  `EU` is really in the EU. A tenant name in the map must be one the router can
  read back from an object key: a letter or digit, then up to 127 letters,
  digits, `.`, `_` or `-` (no spaces, no `/`). Any other name raises
  `ValueError` when the router is built, because no key would ever match it and
  its writes would go to the default backend.
- **Unmapped tenants keep today's behavior** (the default pool). Existing
  single-store deployments observe zero change. A router built without a
  `default` backend refuses those writes too (`JurisdictionRoutingError`),
  as it does for keys outside the `capsules/{tenant}/…` and
  `_capsule_log/{tenant}/…` layouts.

  Mapping a tenant later does not move its data. Objects written to the default
  backend before the mapping stay there, and the router no longer reads them from
  it. Until you move the tenant's `capsules/{tenant}/…` and
  `_capsule_log/{tenant}/…` objects to the regional backend, reading those chains
  and appending to those runs fails. NovaFabric has no tool that moves them.
- **Cross-border reads deny by default.** `get_object_checked(key, reader)`
  runs the ADR-0077 residency gate: same-jurisdiction always passes,
  cross-jurisdiction needs a directional grant, denial carries the reason.
  The gate applies only when the router is built with a `residency_policy`
  and the caller uses `get_object_checked`; without a policy, or through plain
  `get_object`, reads are not checked. It resolves a jurisdiction for
  `capsules/{tenant}/…` and `_capsule_log/{tenant}/…` keys only, and takes the
  reader's jurisdiction from the caller without verifying it.

## What is not built yet

Per-capsule jurisdiction labels (capture-time `--jurisdiction` override of
the tenant default), the `nova lineage --jurisdiction` filter,
`nova storage relocate` with sealed relocation evidence, and wiring the
router into `make_adapter` env configuration — all **future design**: they
are the deferred slices recorded in ADR-0247, with no ROADMAP target version.
None of these flags or commands exists today; the router is reachable only
by constructing it in Python as shown above.
