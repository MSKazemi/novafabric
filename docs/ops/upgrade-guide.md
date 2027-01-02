# Upgrade Guide

How to upgrade a NovaFabric deployment from one version to the next — local
SQLite installs and Postgres server mode — and what is honestly supported
when you need to go back. Labels follow the
[docs honesty rule](../../CONTRIBUTING.md#documentation-status-labels): **works today**, **experimental**,
**planned**, or **future design**.

> **Before every upgrade: take a backup.** The
> [Backup & Restore Runbook](backup-restore.md) is the authoritative
> procedure (`nova backup create` for local installs, `nova backup create
> --profile pg` for server mode; `pg_dump` alone misses the API keys, SCIM users
> and capsules in the server's home). Its cadence table says it plainly: back up *before upgrades,
> always*. A verified backup is also the only fully supported downgrade path
> (§7).

---

## After v0.129.0: not released yet

**Status: experimental.** These changes are in the source and in no release. A release folds them into the list below.

| What is different | Check |
|---|---|
| Support bundles, `nova serve` records and log lines and SIEM exports mask more (experimental): two more forms of an `sk-` key split by an apostrophe. What was written before is not changed. | make a support bundle again before you share it; a consumer that matches `redaction_ruleset` accepts `adr0187-v32` |
| **Current LangSmith keys (`lsv2_pt_`, `lsv2_sk_`, `lsv2_tr_`) and GitHub installation tokens of the `ghs_<app id>_<JSON Web Token>` form are now masked** (rule pack 0.15.11, bundle ruleset `v32`). Earlier releases kept such a value readable where no name such as `api_key=` or `Bearer` covered it. Capsules written before are not changed. | search earlier capsules, support bundles and exports for `lsv2_` and `ghs_`; revoke any key you find; a consumer that matches `redaction_ruleset` accepts `adr0187-v32` |
| **More credential shapes are masked** (same pack and ruleset): npm, PyPI, Databricks, SendGrid, Google OAuth, Vault, age, xAI and `sk-None-` keys, Telegram bot tokens (in Bot API URLs, or on their own when the secret starts with `AA`), the secret path of Slack, Discord and Teams webhook URLs, `Authorization: Basic` credentials, `Cookie` headers, `curl` and `mysql` passwords, `.pgpass` lines, `…_PASS`, `…_PWD`, `…SIGNING_KEY` and `AccountKey` values, Docker `auth` and npmrc `_auth` entries. A file in a capsule that is not text and holds one of these values is now dropped, except that the `…_PASS`, `…_PWD`, `…SIGNING_KEY`, `AccountKey`, Docker `auth` and npmrc `_auth` rules do not drop such a file. | a replay or a comparison of an earlier capsule leaves out the newer rules, and for a rule pack older than 0.15.10 (releases before v0.129.0) the old masking cannot be repeated exactly, so a kept digest may differ; search earlier capsules for the prefixes listed and revoke what you find |
| **`nova diff --media --assert-no-regressions` now gates** (experimental). It exited 0 whatever the media showed; it now exits 1 when a media part differs and 2 when that cannot be established. | a pipeline that passed the flag with `--media` may now fail |
| **Lineage blast radius** stated its direction the wrong way round for captured lineage. In the console, "What it affects" now asks upstream. The `nova kg blast-radius` flags and default are unchanged: on captured lineage `--upstream` lists what depends on the entity. | check any conclusion drawn from the console panel, and scripts that run the command without `--upstream` |
| **`GET /api/holds` and the erasure receipts of `GET /api/compliance/erasure/status` clean hold reasons below `admin`** (experimental), with the rules of the other record views: known secrets, e-mail addresses and absolute paths are not shown as stored. | scripts that read a reason with a `read` or `operate` token |
| **Dashboards and widgets are cleaned below `admin`** (experimental): the list, the detail and the widget data. A `read` or `audit` token is answered 403 for the export of a file that the cleaning would change; `operate` gets the stored file. | scripts that export or read dashboards with a token below `admin` |
| **A password or cookie given to `curl`, `mysql` or `sshpass` on the command line is masked in the recorded command**, so `nova replay` in mocked mode refuses such a new capsule (exit 1, `argv_redacted`); v0.129.0 replayed it. Capsules captured before are not changed. Pass the value in a file the tool reads, or in an environment variable that you also set for the replay. | `nova capture` prints `strict mocked replay would refuse` |
| **Below `admin`, the run detail names a hidden input or output file `(hidden file N)`** (experimental). `GET /api/runs/{run_id}` keeps the size. | scripts that match `inputs` or `outputs` names with a `read` or `audit` token need an `admin` token |
| **The ISO 42001 audit-period export no longer stops at a `capsule.yaml` it cannot read as YAML** (experimental). It builds the package from the other capsules and names this one under `omitted_capsules`. | jobs that relied on the export failing check `omitted_capsules` in `iso42001-evidence.json` |

## This release: before, during, after, going back

**Status: works today** for the upgrade itself; a feature marked experimental elsewhere stays experimental. This release
is v0.129.0 and the one before it is v0.128.0. From v0.128.0 this list is enough. From v0.127.0, also work through
[From v0.127.0 to v0.128.0](#from-v01270-to-v01280). From v0.126.0, also work through that list and
[From v0.126.0 to v0.127.0](#from-v01260-to-v01270). From v0.125.0, also work through those two and
[From v0.125.0 to v0.126.0](#from-v01250-to-v01260). From v0.124.0, also work through those three and
[From v0.124.0 to v0.125.0](#from-v01240-to-v01250). From v0.122.0 or older, also work through those four,
[From v0.122.0 to v0.124.0](#from-v01220-to-v01240) and
[From v0.122.0](#from-v01220-before-during-after-going-back), which has the steps of that upgrade and its database
migration.

### Dashboard and server versions

*Experimental.* The wheel ships the dashboard it serves, so a normal upgrade moves both together. Reload
pages that were open during the upgrade. Check the release on the server host with `nova --version`,
and both sides under **About this console** (press **?**). The dashboard API contract is not the release
number:

| Server release | Dashboard API contract |
|---|---|
| v0.119.0 | 1.6 |
| v0.120.0 to v0.122.0 | 1.7 |
| v0.124.0 | 1.9 |
| v0.125.0 | 1.10 |
| v0.126.0 | 1.10 |
| v0.127.0 | 1.11 |
| v0.128.0 | 1.12 |
| v0.129.0 | 1.13 |

No `nova` command prints the contract; `GET /api/version` returns it as `api_contract`. The contract
says what the dashboard can expect of this API. It does not promise that a dashboard of one release
works with a server of another, and it does not change the Run Capsule or Evidence Bundle formats.
See [Version diagnostics](../dashboard.md#version-diagnostics-and-about-this-console-experimental--issues-263-283-first-slice).

### Before

| Do this | Check |
|---|---|
| Take a backup with the **old** release. | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`) exits 0 |
| **Kubernetes runner** (experimental): an option name it does not know now fails the run before anything is submitted (exit 127). It was ignored before. | compare the `--runner-option` names of your invocations with the table in the [operator guide](../operator-guide.md#34-kubernetes-kubernetesrunner) |
| **Gates on `nova diff --cycles --assert-no-regressions`** (experimental): a run whose capsule names no system is now listed as unknown, so the gate exits 2, not 0, also when nothing else differs. A run that names another system than the cycle has its bundle refused. | capture the runs of the next cycle with `nova capture --system-id <system_id of the cycle file>` ([how](../assessment-cycle-diff.md)) |
| **A capsule with `system_id`** (experimental) is refused by `nova validate` of v0.128.0 and earlier. | upgrade every host that validates capsules before you start to set `--system-id` or `NOVAFABRIC_SYSTEM_ID` |
| **`nova diff` gates over imported records** (OTLP ingest and the trace importers): a provider, model, request or reply that a source did not report is no longer treated as equal. With no other difference, `nova diff --assert-no-regressions` now exits 2 (cannot compare), not 0. | run the gate on two imports of your own; report the missing field at the source if it must pass |
| **Replay gates outside Linux** (experimental), macOS among them: a mocked replay of a workload that loads a compiled module outside the standard library and a short list of known ones, or opens a library by a path outside the system's directories, now reads `network_observation_coverage: partial` there, so `--require-faithful` exits 4. | run those gates on Linux, or stop requiring a faithful result for that workload on the other system ([details](../architecture/replay-modes.md#unlisted-compiled-libraries)) |
| **Replay gates of MCP workloads** (experimental): `--require-faithful` can now exit 4 when two MCP servers of one name that report different versions are connected to in another order than at capture, and when records without a connection number (an earlier release, or `nova mcp-proxy`) come from two sessions to one server name that are open at once with different results. | give different MCP servers different names; capture the run again with this release |
| **A linked `.novafabric` or `.novafabric/views` directory** in a project: saving and removing views now refuses it. A link at `~/.novafabric` still works. | name the target with `--views-dir` or `NOVAFABRIC_VIEWS_DIR` |
| **Programs that read the MLflow comparison** (experimental): its `schema_version` is now `0.3.0` and it has new fields. | a program that refuses unknown fields or versions needs updating |
| **Programs that read reports**: the run-history, executive-summary and cost-burn reports have a `capture_gaps` column where a run has such a gap (experimental). The streamed run-history CSV (`GET /api/reports/run-history?format=csv`) always has it, last, after `seal_invalid`. | a program that expects a fixed set of columns needs updating |
| **Programs that call the content search**: the server now stops the database query after 10 seconds and answers 504, with no partial result. | monitoring of 504 answers on `GET /api/runs/search` |

### During

Stop every server, capture, proxy and retention sweep, install the new release, start one server, check `/readyz`
and reload open dashboard pages. No database migration is new. The dashboard API contract is now 1.13. The package
now allows Typer 0.30.

### After

| What is different | Check |
|---|---|
| **A secret after `password:`, `api_key =` and the like is now masked when up to 64 spaces or tabs align it** (rule pack 0.15.10). Capsules written before are not changed. A replay cannot reproduce the argument digests of an earlier rule pack and says so. | if a config, log or output of an earlier run aligns such columns, check that capsule and rotate the value |
| The secret scan reads UTF-16 text that has no byte-order mark. Capsules written before are not changed, and [some forms stay unread](../releases/v0.129.0.md#known-issues). | check earlier capsules that may hold such text |
| `nova incident handover` (experimental) refuses more telephone formats, among them a bare run of 7 to 15 digits written after a telephone word, also as a JSON value. | run your handover once; remove the number it names |
| `nova capture --runner lsf` (experimental) creates the job's error log, and marks the capsule incomplete when that file is not there after the job. | a site that removes or cannot keep `-e` files will see the mark |
| **Kubernetes runner** (experimental): a command that the image cannot start is recorded as not started (exit 127), not as a workload that exited 128. A status that was never read, a Job with no pod, a refused pod lookup and output of one of several pods are now told apart. `capsule.yaml` says `in_pod_capsule_sync: damaged` when the copy back holds an unreadable record. | jobs that match on exit 128 or on the old messages |
| A `record.tool` function that is not `async` but returns a coroutine or a future is recorded when that has been awaited or has finished, not as `success` at once. A call that a decorator completes, which was not recorded, is now recorded. Replay does not serve these records. A coroutine that is never awaited leaves no record. | replay gates of such tools |
| `nova export html` has an Origin column in its score table and marks imported scores. | programs that parse the HTML |
| `nova export-adverse-action` and `nova export-cat` report `partial` for a model call whose record lacks the model (adverse action: also the request or the reply). A replay attestation names the responding model `unknown` when the record names none. | jobs that require `complete` |
| `nova drift collect` counts an imported call that reports no model or usage as a call, not as zero calls. The query index is rebuilt on first use, so that run takes longer. | compare the counts with your expectations |
| A second upload of one capsule to `nova server` while the first is still being stored answers 409 ("already exists"), not 500 (experimental). | upload clients handle 409 as for any stored run id |
| When a legal-hold lock cannot be taken, the answer of placing or releasing a hold, deleting or redacting a run and erasing a data subject names the lock file, relative to the data folder, and what to change. A delete that fails on such a lock answers 503 (507 when the volume is full) and removes nothing. | clients retry after the named cause is repaired; do not remove lock files |
| `nova redact` and the dashboard's redact action keep the media references of a capsule true. A capsule that an earlier rescan left with a stale SHA-256 is **not** repaired. | `nova validate` on redacted capsules with media |
| **Console** (experimental): at most 50,000 records of each kind of one run are held in the Runs view. While the server is unreachable, views show values as unknown, "(last known)" or `stale`, and sidebar counts are removed. The open-incident number of a capped list reads as "at least", for example `3+`. | reload open pages; read the run's files for the rest of a long run |

Then run the general checks in [§8](#8-post-upgrade-verification).

### Going back

No database migration has to be undone. Install v0.128.0 again. These differences remain:

| What to know | Check |
|---|---|
| **It ignores `--runner-option security_profile=restricted`**, so a Kubernetes Job runs without that hardening and without an error. | do not rely on the option after going back |
| Its `nova validate` refuses a capsule that carries `system_id`. | keep this release to validate such capsules |
| It does not read MLflow score receipts of `schema_version` `0.2.0`, which this release writes (experimental). | keep this release for the drift trigger |
| `record.external_prompt`, the `model_files=`, `model_revision=` and `image_digest=` options of the Ray Serve decorator, and the Langfuse import do not exist in it. | remove those calls from your code first |
| It passes `nova diff` gates over fields that nobody reported and over runs of unknown systems, masks fewer forms of a secret, and writes and deletes through a linked views directory. | do not rely on those gates |

---

## From v0.127.0 to v0.128.0

**Status: works today.** The changes of v0.128.0, for an installation that is still on v0.127.0 or older. "This
release" in it means v0.128.0 and every later one. From v0.126.0 or older, work through it together with the lists
below.

### Before (to v0.128.0)

`<store>` is your capsule store, `$NOVAFABRIC_HOME/capsules` unless `NOVAFABRIC_CAPSULE_DIR` names another.

| Do this | Check |
|---|---|
| Take a backup with the **old** release. | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`) exits 0 |
| Find protected labels whose stored policy path is relative or blank. They refuse every move after the upgrade; [the repair](#repair-a-protected-label-v01280) is below. | `nova label status <asset> --json`: each `policy_ref` under `protections`, and of a move in state `pending`, is `null` or an absolute path |
| Scripts that export capsules (`session export`, `export-rocrate`, `export-rocrate-science`, `audit bundle`, `export-examiner bagit`, and the RO-Crate, audit-bundle and BagIt routes): these now refuse a capsule without a clean redaction proof. | `find <store> -mindepth 1 -maxdepth 1 -type d ! -exec test -f '{}/redaction-proof.json' \; -print` lists capsules without a proof; `grep -l '"unsafe_skips": \[$' <store>/*/redaction-proof.json` lists proofs that record skips |
| Scripts that walk the whole capsule store (`export-blob`, `lineage import`, `lineage emit-openlineage`, `aibom generate --all`, `annotate queue populate`): a folder without `capsule.yaml` now makes them exit 1. Keep such a folder, it is evidence: move it out of the store. | `find <store> -mindepth 1 -maxdepth 1 -type d ! -exec test -f '{}/capsule.yaml' \; -print` lists the folders to look at |
| Jobs that pass a config, token, key or dataset through a pipe or `<(…)`: write it to a file first. Pipes, sockets and devices are refused. A dataset may be at most 256 MiB, each of the other files 4 MiB. | search the jobs for `<(` and `/dev/` |
| Scripts that run `nova rollback` on a name that is in production under several asset types: add `--type`. | `nova list --status production` shows the name once per type |
| Jobs that run `nova verify` on an `export-manifest.json` that has no `objects/` folder beside it (an `export-blob --out` copy, or a manifest fetched alone from S3): add `--dest <the export destination>`. Without it the run is now `INCOMPLETE` (exit 1); before, it read the destination recorded in the manifest, also when it was pointed at a damaged copy. | the run prints `blobs read from:` with the place it checked |
| Jobs that gate on `nova seal verify` or the seal verify routes: run it once for each approved capsule with the new release. It now reads the evidence files. A never-sealed capsule that an old command rewrote, not only `nova redact`, fails: [see what to do](#capsules-that-an-earlier-releases-commands-rewrote-v01280). | exit 10 names files that are not those of the approved `capsule.yaml` |
| Erasure of a data subject (experimental): set `NOVA_PII_PEPPER`, the one the captures used, wherever erasures run, and note where captures wrote capsules outside the capsule store (`nova capture --output-dir`). [Older keys](#erasure-window-v01280) need both. | the pepper is set; the list of other folders |
| CI gates on `nova diff --assert-no-regressions`: [give every job the key of the baseline](../cli-reference.md#nova-diff-capsule-a-capsule-b) ("Comparing request settings in CI"), and plan to capture the baseline again with the new release. | run the gate once on a known good pair |

### During (to v0.128.0)

Stop every server, capture, proxy and retention sweep, install the new release, start one server, check `/readyz`
and reload open dashboard pages. An older process does not take the new delete lock, so do not run both releases
on one store. There is no database migration to run; `dek.db` gets one table, `dek_last_used`, the first time the
new release opens it, and the content-search index gains one column and one small table, which earlier releases
ignore. The dashboard API contract is now 1.12.

### After (to v0.128.0)

| What is different | Check |
|---|---|
| **A protected label with a relative or blank stored `--policy-ref` refuses every move.** A new blank value is refused; a relative one is stored as absolute. `nova label approve-move` still exits 0 for a refused move and leaves it `pending`. | [repair](#repair-a-protected-label-v01280); scripts read the state, not only the exit code |
| Every allow and deny of `nova label approve-move` is written to the audit log. When it cannot be written, the command exits 1 and changes nothing. `nova policy sign` (exit 1) and `POST /api/policy/sign` store nothing for a key that does not match the certificate, or for an expired or not yet valid certificate. | the audit log can be written; signing certificates are current |
| **Exports refuse a capsule** whose `redaction-proof.json` is missing, unusable, records `unsafe_skips`, or is not covered by its seal. Nothing is written; commands exit 1, routes answer 409. For an unsealed capsule with no proof, `nova redact <store>/<run_id>` writes one. Otherwise pass `--allow-unsafe-skips` (`"allow_unsafe_skips": true`) if the capsule may leave as it is. Over `nova serve` that field needs the `operate` scope (403 for `read` or `audit`). The console cannot send it. | run each export job once |
| **`nova serve` answers by scope** (experimental). Below `admin`, the download of an Evidence Bundle that holds hidden files or a recorded reason for a missing seal, or that cannot be looked into, answers 403, and so does its download ticket. The bundle detail, audit bundle and RO-Crate leave hidden files out and say so. | jobs that need the full files use an `admin` token or the CLI |
| **`nova seal verify` fails (exit 10) when an evidence file was changed or removed**, and `nova seal propose` refuses such a capsule. `nova redact` on a never-sealed capsule now updates `evidence_digests` for what it rewrote, so propose and approve the capsule again after it. `nova verify` fails a sealed manifest that repeats a key or holds a merge key. | the run from "Before" |
| `nova export-c2pa` no longer overwrites a file that `evidence_digests` lists, such as the marker of `nova capture --mark-provenance`: it exits 1. | give such jobs `--output` outside the capsule |
| `nova audit-log export` says when there is no log file, and exits 3 when this host holds a seal bypass made by v0.111.0 or later, or a legal hold, which shows that there was one. | export jobs on hosts where the log was moved |
| `nova rollback` changes one asset type only. When the name is in production under several, it writes nothing and exits 1 (HTTP 409): pass `--type`, or `asset_type` in the body. | `nova rollback <name> --type model` |
| Another spelling of a registered or ever-production version (`v1.0.0` or `1.0` for `1.0.0`) cannot be registered. Versions already stored twice stay. | register the content as a new version |
| **`nova replay --mode intervention` refuses to start** (exit 3) when `replay.yaml` says `allow: false`; before, the call ran. An override that cannot be read exits 2. `--permissive` starts anyway, and the tool runs. | `grep -l 'allow: false' <store>/*/replay.yaml` |
| **`nova replay --mode semantic` can give no `similarity_score`.** With no response text it was `1.0`. Past 50,000 pairs or 180 s, or with a response over 10,000 characters, it fails (exit 1). `nova session replay` marks a turn without a score `skipped`, so the session is `partial` (exit 1). | gates that read `similarity_score` |
| **`nova diff` finds more.** Changed request settings, refusal texts and custom tool calls are differences. When capture lost a call, or a tool call was not recorded, and nothing else differs, `--assert-no-regressions` exits 2. A baseline with an OpenAI custom tool or legacy `function_call` can exit 1 or 2 against an identical run: capture it again. | the gate run from "Before" |
| A scan of the capsule store names folders without `capsule.yaml` or that cannot be read, and exits 1. `POST /api/lineage/import` answers `"ok": false` and lists them. `aibom status` no longer says `complete`. | the `find` command from "Before" |
| A recorded score that is not a finite number counts as 0.0 in the promote gate, and never toward a pass elsewhere. `nova validate --schemas --fail-on-schema-violation` exits 1 for a recorded violation it cannot check again. | run each gate once on known good input |
| `nova serve` and `nova server start` exit 2, and `nova server usage reconcile` exits 1, when the capture folder cannot be listed. A NUL byte in `db_path` exits 2. | the service starts |
| `nova list` exits 2 for an unknown `--type` or `--status`. `nova comment add` on `asset://…` exits 2 for an asset that is not registered with that type. | run the scripts once |
| **Delete and hold placement lock each other.** New files `.delete.lock` and `.delete-gate.lock` appear beside the holds. A delete that cannot take the lock removes nothing; a hold that cannot fails (CLI exit 1, API 503) and the message names the file. `nova hold create` can now wait for a delete. | every user that deletes or places holds can open the lock files |
| Deleting or purging a run also removes its linked OTLP log records; if a file cannot be removed, the capsule stays. Files of runs deleted before remain. | remove them by hand from `$NOVAFABRIC_HOME/otlp-logs/runs` (or `$NOVAFABRIC_OTLP_LOG_DIR/runs`) |
| **A timestamp authority URL with a password or key may be in an old Evidence Bundle.** New bundles leave it out; old ones are not changed. | if `timestamp_tsa_url` in a bundle's `manifest.json` holds a credential, rotate it and export again |
| `nova server` (experimental) writes membership, service-account and offline-token changes to the hash-chained audit log, and names the whole subject, not 8 characters. A grant or new service account answers 503 when the log cannot be written. | update SIEM filters for `membership.*`, `service_account.*`, `offline_token.revoke` and the longer actor; review `GET /v0/service-accounts` and `GET /v0/api-keys` for leftovers of failed calls |
| `nova lineage-store migrate` can print `incomplete` (exit 0) instead of `ok`, and exits 2 when the target holds another record under the same `edge_id`. | migrate into a new `--db` file |
| Lineage refuses an edge with an empty endpoint id; `nova lineage import` skips that capsule with a warning. `replay-chain` returns at most 10,000 rows and says when it cut. | jobs that read the warnings or the row count |
| `nova mcp-proxy` requests `--upstream-url` with its trailing `/` kept, and waits one hour, not 60 seconds, on a silent upstream (`--upstream-timeout`). | if the server answers only without the `/`, remove it |
| `nova eval import-inspect` names the scores of a scorer with several entries apart, such as `match[max]/accuracy`. `nova suggest-register` counts calls across capsules, so it can list more tools. `nova export-blob` fails if a capsule changes while it runs. | programs that match these names; run an export again |
| More `nova serve` and `nova server` reads run one at a time off the event loop, and registry writes wait for them. | client time limits |
| Object-store library (experimental): capsules that a storage outage dead-lettered before stay so. | call `requeue_dead_lettered()`, then `drain_wal()`, once on your `ObjectCapsuleStore` |
| **The role and API key commands of `nova server` use the config's `db_path`** (`--config`, the default `server.yaml`, or `NOVAFABRIC_SERVER_DB_PATH`). Before, they used the default registry unless `--db-path` was given. Rows written there stay there and the server does not read them; `revoke-role` and `api-key list`, `revoke` and `rotate` exit 2 when the configured file is missing. | `nova server api-key list --db-path "$NOVAFABRIC_HOME/registry.db"` and compare with the list without `--db-path`; repeat any revoke that went to the other file |
| **Erasing a data subject can now be deferred** (experimental): the Art.17(3)(b) window runs from the newest use of the key, not from its creation. `nova pii erase` exits 0 and writes a deferred receipt; the erasure routes answer `"erased": false`. [Details](#erasure-window-v01280). | scripts read the receipt, not only the exit code; read its `reason` |
| `nova retention plan` and `apply --dry-run` show `deferred` for such a crypto-shred, and `retention status` counts it under `refused`. `nova pii dek-rows remove` (experimental) refuses by the same rule. | `nova retention apply --dry-run -r <registry>` |
| These commands now print `Registry: <path> (from <source>)` on stderr. stdout and `--json` output are unchanged. | a script that reads `2>&1` must skip that line |
| `nova serve --db-path`: the dashboard role list, assign and revoke now use that file. Before, they used the default registry, so a revoke answered 200 while the named file still held the role. | open the role list, and revoke again what should be gone |
| Rotating an expired API key is refused (exit 1, or a 400). Before, it returned a key that never worked. | create a new key with `nova server api-key create` |
| **Text that `nova redact` removed could stay in the content-search index** of earlier releases. The first ingest or `nova search --reindex` reads every indexed capsule once more. | run `nova redact <capsule>` again on each capsule you redacted with an earlier release; then, with every server, capture and sweep stopped, run `nova search --reindex --all`; then delete old backups of `registry.db`. The first rewrites the run's entries in the search index, runs list, lineage and `nova query` cache even when it finds nothing new (`nova search --reindex --all` alone keeps the old lineage rows). The second rebuilds the search index, so that removed text is gone from it, also that of deleted runs, and compacts the local databases. A sealed capsule is refused with the command to use, which removes its seal. [What it does not reach](../cli-reference.md#nova-redact-capsule) |

Then run the general checks in [§8](#8-post-upgrade-verification).

<a id="erasure-window-v01280"></a>
#### Erasure and the retention window (v0.128.0, experimental)

The window keeps logs, so it now runs from the newest capsule that uses a subject's key, or from the last time a capture
was given the key ([rule](../cli-reference.md#pii-erase-window)). What can surprise after the upgrade:

- **A key made by an earlier release has no record of its use.** Only the capsules that are found date it. Its erasure is
  deferred when none is found, when a store that should be there is not, or without `NOVA_PII_PEPPER`.
- **Capsules of such a key that lie outside the searched stores are not seen.** If some are found inside, the key can be
  destroyed although a newer one is elsewhere. For a folder captures wrote to, pass `--capsule-dir`, or wait until the
  window has passed since the last capture there.
- **A link that leads out of a store is not followed.** For such a key it defers the erasure of every subject: pass the
  folder it leads to as `--capsule-dir`, or move it into the store.
- **One capsule that cannot be read defers every subject**, because it may be anyone's. The receipt names the folder and
  its store. Repair or restore it. `--retention-months 0` ends every check, so use it only when no window applies to any
  of the subject's data.

#### Repair a protected label (v0.128.0)

Reject the pending move if there is one, propose the absolute path, have another identity approve it, then propose the move
again. Keep `--required-approvals` at its current number: left out, it proposes 1. A change that needs several
approvals needs each of them.

```bash
nova label status prompt:triage --label production --json
nova label approve-move prompt:triage production <move-id> --reject --identity bob
nova label protect prompt:triage production \
  --policy-ref /etc/nova/policies/triage.rego --required-approvals 1 --identity alice
nova label approve-move prompt:triage production <change-id> --identity bob
nova label propose-move prompt:triage production --to 8 --identity alice
```

A named policy needs `opa` on `PATH`, as before.

#### Capsules that an earlier release's commands rewrote (v0.128.0)

This applies to capsules that were **never sealed**. Releases up to v0.127.0 had commands of their own
that rewrote files which `capsule.yaml` lists in `evidence_digests`, and left the old digests in place.
`nova seal verify` did not read the files then. It does now, so such a capsule exits 10, and
`nova seal propose` refuses it, naming the files. Nobody tampered with it, but the capsule cannot show
that.

| What rewrote it | What to do |
|---|---|
| `nova redact`, or the redact button of `nova serve` | Run `nova redact <capsule>` with the new release, read the files and `unsafe_skips` it names, then propose and approve again. [When this does not work](../cli-reference.md#nova-redact-capsule): capture the run again. |
| The copy that `nova migrate` wrote | The source capsule is unchanged. Move the copy aside, run `nova migrate` again with the new release, then propose and approve the new copy. |
| `nova validate --schemas --write`; `nova export-c2pa` over the marker of `nova capture --mark-provenance`; `nova energy attest`; writers of scores, asset records, facets or lineage on a finished capsule | **`nova redact` does not repair these, and no other command does.** Put back the capsule directory from a copy or backup made before that command ran, or capture the run again. A seal bypass does not pass it either. |

Do not edit `evidence_digests` by hand to make a capsule pass: an approval would then cover files that
nothing vouches for.

### Going back (to v0.128.0)

No database migration has to be undone. Install v0.127.0 again. A repaired protection keeps working. These
differences remain:

| What to know | Check |
|---|---|
| It cannot read the new audit event types: its audit queries report those lines as unreadable, although the chain verifies, and it then treats its record of past erasures as incomplete (experimental). | keep this release to query such a log |
| Its `nova backup create` reports `legacy-holds: skipped` for a `registries/` folder that holds only the two new lock files. | the folder holds nothing but `.delete.lock` and `.delete-gate.lock` |
| It exports capsules without a redaction proof, runs tools that `replay.yaml` denies in an intervention, scores a run with no response text `1.0`, and passes a `nova diff` gate on lost or uncompared calls. | do not rely on those gates |
| It accepts a second spelling of a version, a blank `--policy-ref`, and reads a relative one from the approver's directory. | protected labels and versions added after you went back |
| It takes no delete lock. | stop every process of this release first |
| It counts the retention window of an erasure from the day the key was made, so it can destroy a key whose capsules are new (experimental). | do not erase subjects captured with `--pii-subject` with it |
| It does not record the use of a key. After you upgrade again, the record is as old as the last use by this release: what the earlier one captured into a folder that is not searched is not seen. | if it captured with `--pii-subject` into such a folder, do not erase that subject until the window has passed |

---

## From v0.126.0 to v0.127.0

**Status: works today.** The changes of v0.127.0, for an installation that is still on v0.126.0 or older. "This
release" in it means v0.127.0 and every later one. From v0.125.0 or older, work through it together with the lists
below.

### Before (to v0.127.0)

| Do this | Check |
|---|---|
| Take a backup with the **old** release. No database migration is new, but a backup is still the only fully supported way back. | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`) exits 0 |
| Clients of the capsule reads in the table below: let them retry a 503 that has `Retry-After`. | the retry settings of those clients |

### During (to v0.127.0)

Stop every server, capture and proxy, install the new release, start one server, check `/readyz` and reload open
dashboard pages. There is no database migration. The dashboard API contract is now 1.11.

### After (to v0.127.0)

| What is different | Check |
|---|---|
| **Some capsule reads can answer 503 with `Retry-After` when busy**: `GET /v0/capsules/{run_id}` of `nova server`, and the run detail, run children, failure diagnosis, forensics timeline, safety case, trust radar and OpenLineage events of `nova serve`, when 8 requests already wait to read a capsule manifest. See [the API reference](../api-reference.md). | monitoring of 503 answers |
| **CI replay gates: capture the recorded run again.** The secret rules changed (rule pack 0.15.7). When anything was masked in the output of the recorded run or of the replay, a replay of an older capsule can read `not_compared`, and `--require-faithful` then exits 4 ([details](../architecture/replay-modes.md#masked-values)). | `grep -l 'REDACTED:' <capsule store>/*/outputs/stdout.txt` lists the capsules |
| **A `crypto-shred` can be `skipped`** (experimental) with `subject_in_retained_capsule` or `inventory_incomplete`, because it now also looks at the text of capsules captured under another `NOVA_PII_PEPPER`. See [`nova retention`](../cli-reference.md). | run `nova retention plan` and read the skipped items |
| **A successful raw HTTP reply that states an error is recorded as a failed call** (`status: error`). Capsules captured earlier are not changed. | gates and reports that count failed model calls |
| Capture records more of a model reply: model, usage and finish reason of Responses API and legacy completion replies over raw HTTP, the usage of a Groq stream, and Perplexity and OpenRouter counts as `reasoning_tokens` and `cache_write_tokens` instead of under `extra`. A token total can read "contradictory token counts" for a Perplexity call made through the OpenAI SDK. | programs that read these fields |
| The finish reasons `model_length`, `eos`, `insufficient_system_resource` and `aborted` are recorded as a value the schema allows, with the provider's own value beside it. A cut Anthropic SDK stream records no output count. | programs that match these values |
| Support bundles, `nova serve` records and log lines and SIEM exports mask more (ruleset `v30`, experimental). A line holding an `sk-` key split by an apostrophe is replaced whole. What was written before is not changed. | make a support bundle again before you share it; a consumer that matches `redaction_ruleset` accepts `adr0187-v30` |
| The MCP evidence server can answer `<unnamed field>` or `<unnamed file>` in `verify_capsule` errors (experimental). | programs that read names from those errors; `nova verify` names them all |
| `nova server` audit records and a knowledge-graph recovery log line quote a word a shell would act on. | programs that match these lines |
| Console (experimental): starting views, a partial notice for a cut list with nothing to show, and **Disconnect** also asks the browser to empty its cache for the server. | reload open pages |

Then run the general checks in [§8](#8-post-upgrade-verification).

### Going back (to v0.127.0)

No database migration has to be undone. Install v0.126.0 again. These differences remain:

| What to know | Check |
|---|---|
| Its `crypto-shred` does not recognise a capsule captured under another `NOVA_PII_PEPPER` and can destroy a key that such a capsule needs (experimental). | if the pepper ever changed, remove the `crypto-shred` bindings first |
| A replay by v0.126.0 of a capsule captured by v0.127.0 can read `not_compared` when output was masked, because the rule packs differ. | capture the recorded run again |
| It masks with ruleset `v29` and rule pack 0.15.6 again, and parses capsule manifests where large ones hold up other requests. | support bundles before you share them |

---

## From v0.125.0 to v0.126.0

**Status: works today.** The changes of v0.126.0, for an installation that is still on v0.125.0 or older. "This
release" in it means v0.126.0 and every later one. From v0.124.0 or older, work through it together with the lists
below.

### Before (to v0.126.0)

| Do this | Check |
|---|---|
| Take a backup with the **old** release. No database migration is new, but a backup is still the only fully supported way back. | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`) exits 0 |
| Jobs that compare a run with MLflow, read its model registry, import its feedback, take or check score receipts, or look up a run (experimental): give them an address that is not a Databricks one. A `databricks` or `databricks-uc` address is now refused, see the table below. | search the jobs for `--mlflow-uri`, `registry_uri=` and `tracking_uri=` |

### During (to v0.126.0)

Stop every server, capture and proxy, install the new release, start one server, check `/readyz` and reload open
dashboard pages. There is no database migration, and the dashboard API contract stays 1.10.

### After (to v0.126.0)

| What is different | Check |
|---|---|
| **Comparing a run and the MLflow model registry calls refuse a Databricks address** (experimental). `nova evidence completeness --coverage --mlflow-run` exits 2. `compare_run`, `read_registered_model`, `check_registered_model` and `attest_model_version` raise `MlflowLinkError`, also for a client of such an address. So a model version that an earlier release read from a Databricks registry can no longer be checked against it. See [redirects](../integrations/mlflow.md#redirects-are-not-followed). | run those jobs once and read the exit code |
| **The MLflow feedback import, score receipts and run lookup refuse a Databricks address too** (experimental), also for a client of such an address. `import_feedback`, `score_receipt` and `check_score_receipt` raise `MlflowLinkError`; `lookup_run` asks nothing and answers `unavailable`. | jobs that call these from Python |
| **The MLflow run lookup, feedback import and score receipts follow no redirect** (experimental). Where a server or proxy answers with a redirect, `lookup_run` answers `unavailable`, and `import_feedback`, `score_receipt` and `check_score_receipt` raise `MlflowLinkError`. See [redirects](../integrations/mlflow.md#redirects-are-not-followed). | give the final address as `tracking_uri` |
| **A new SCIM `userName` or group `displayName`, or a role `subject` in `POST /api/admin/roles` of `nova serve`, of more than 1,024 characters is refused** (400 for SCIM, 422 for the role; experimental). `nova serve` refuses such a subject also when it already holds a role. Stored names can still be read and removed. The `/v0` routes of `nova server` refuse an organization or workspace name, role `subject`, membership `principal` or API key `owner` of more than 256 characters, as before. | the logs of your identity provider for refused users or groups |
| Asset specs are parsed one at a time, off the event loop: `POST /api/validate-spec`, `POST /api/assets` and `POST /api/assets/register-from-yaml` of `nova serve`, and `POST /v0/assets` of `nova server`; so are the query documents of `POST /api/query`. One of these now waits for a large one that is being parsed. The registry write of a large registration still holds other requests. | time limits of clients that register or validate many specs |
| A capsule whose manifest holds a password or token that only its key names is now sealed, with the whole value masked. Before, such a capsule could be left unsealed. Capsules that are already unsealed are not changed. | runs that printed `was NOT sealed` with `manifest gate refused to seal`: capture them again if you need a seal |
| **More shapes of a password in `capsule.yaml` are masked**: one in a list or a `value` field under a password key, the `value` beside a `name` or `key` such as `DB_PASSWORD`, and one that starts with a space, a quote, a backtick or `{`. See [the run capsule](../architecture/run-capsule.md). Capsules sealed earlier are not changed. | if a manifest held a password, look at the `capsule.yaml` of those capsules |
| Support bundles, `nova serve` records and log lines and SIEM exports mask more forms of a secret (rulesets `v28` and `v29`, experimental): a quoted password that starts with `;` also without a digit, a short rest of an `sk-` key that an apostrophe splits (one that holds a digit or starts with `-` or `_`), and a `Bearer` credential with two to four apostrophes in a row. What was written before is not changed. | make a support bundle again before you share it; a consumer that matches `redaction_ruleset` accepts `adr0187-v29` |
| **CI replay gates: capture the recorded run again.** The secret rules changed (rule pack 0.15.6). When anything was masked in the output of the recorded run or of the replay, a replay of an older capsule can read `not_compared`, and `--require-faithful` then exits 4 ([details](../architecture/replay-modes.md#masked-values)). | `grep -l 'REDACTED:' <capsule store>/*/outputs/stdout.txt` lists the capsules |
| In `capsule.yaml`, every string in a list or object under a secret's name is masked, also one that is no secret, such as `secret.secretName`. A capsule whose finalization fails is masked the same way (experimental). | tools that read such fields of the manifest |
| A legal hold whose line reached the hold ledger is recorded in the audit log also when the ledger then cannot be flushed to disk. The call still fails and the hold is in effect. So is a partly written ledger line that could not be removed, which reads as a hold: its entry has `ledger_line: incomplete`. | `nova hold list` before you place a failed hold again |
| The console's Holds tab says when a hold was placed or released and its audit record was not written. It showed plain success. | do not repeat such a change; note it by hand |
| **A command that the dashboard audit log records names the run's directory** where the command takes one, such as `nova export-aibom` and `nova kg ingest`, not the run id; `<capsule_dir>` stands where the server finds no directory. The console's export panels show that gap to fill in, and `nova scan-secrets` names the directory in its `nova redact` hint. A reader without the admin role sees a directory outside the home folder by its last part only, so such a command needs the full path added. | programs that read the command of an audit entry |
| An OTLP import where a later model turn reuses a tool call id no longer counts the earlier turn's tool span for it, so such a run can read `partial` where it read `success` (experimental). Capsules imported earlier are not changed. | gates that require `success` for imported traces |
| The console's `ledger status` read refuses a run over 200,000 ledger records with 413, the limit of `ledger verify` (experimental). | run `nova ledger status` on the server host for such a run |
| A tool call imported over OTLP has the `arguments` and `result` its span reports, when each is an object or the JSON text of one, at the capture levels that store content (experimental). Capsules imported earlier are not changed. | import the trace again if you need the fields |
| On a server started with `--console-read`, the Commands tab can [run the checks of a file you hold](../dashboard.md#checks-of-a-file-you-hold-experimental) (experimental): the browser sends the chosen files to the server, which stores none of them. | decide whether users of that server may upload such documents |
| The console shows empty, failed and partly shown data the same way on its screens. On the Alerts screen, "no alert endpoint is configured" is now shown as a feature that is not available, with a variable that enables it. | reload open pages |

Then run the general checks in [§8](#8-post-upgrade-verification).

### Going back (to v0.126.0)

No database migration has to be undone. Install v0.125.0 again. These differences remain:

| What to know | Check |
|---|---|
| It sends the requests of a run comparison, the model registry calls, the feedback import, score receipts and run lookup to a Databricks address again, where a redirect may be followed (experimental). | give it addresses that are not Databricks ones |
| It follows redirects again in the MLflow run lookup, feedback import and score receipts (experimental). | give them final addresses only |
| It accepts names over 1,024 characters again on the SCIM routes and on `POST /api/admin/roles`, and parses asset specs where they hold up other requests. | your identity provider |
| It can leave a capsule with a secret that only its key names unsealed, and writes no audit entry for a hold whose ledger flush fails or whose line is only partly written. | `nova hold list` after a failed `nova hold create` |
| It seals the other shapes of a password in `capsule.yaml` as written, and masks with ruleset `v27` and rule pack 0.15.5 again. | manifests that hold passwords; support bundles before you share them |

---

## From v0.124.0 to v0.125.0

**Status: works today.** The changes of v0.125.0, for an installation that is still on v0.124.0 or older. "This
release" in it means v0.125.0 and every later one. From v0.122.0 or older, work through it together with
[From v0.122.0 to v0.124.0](#from-v01220-to-v01240) and
[From v0.122.0](#from-v01220-before-during-after-going-back).

### Before (to v0.125.0)

| Do this | Check |
|---|---|
| Take a backup with the **old** release. No database migration is new, but a backup is still the only fully supported way back. | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`) exits 0 |
| `nova serve` behind a reverse proxy: name the proxy in `FORWARDED_ALLOW_IPS`. After 10 refused sign-ins within 60 seconds from one address, `POST /api/session` answers 429; without the setting all clients share that limit. | `env \| grep FORWARDED_ALLOW_IPS` in the environment of `nova serve` |
| Make sure that the audit log can be written. A legal hold is now placed or released only when the log can take the record. | `nova audit-log export --source audit > /dev/null` exits 0 |
| MLflow publish and link (experimental): give an `https://` address as `tracking_uri` where a proxy redirects to it, and no `databricks` address. | run one publish or link job against your server |
| Airflow (experimental): `NovaVerifyOperator` with `require_archived=True` now needs `durable_capsule_root=True` on the `NovaCaptureOperator`. Set it only where the capsule root outlives the worker. | run one DAG |
| `nova eval evidence-gate` in CI (experimental): pin the score config on both sides, and pass `--accept-imported-capsules` only where an imported capsule may pass. | run the gate once on a known good pair |
| A job that reads `nova lineage export-prov --format prov-n` as text: update it, see the table below. | compare the output of one run |
| `nova redact` on very large runs: it now stops after 600 seconds. Pass `--time-limit SECONDS` or set `NOVAFABRIC_REDACT_TIME_LIMIT` (at most 86400). | the command exits 0 |

### During (to v0.125.0)

Stop every server, capture and proxy, install the new release, start one server, check `/readyz` and reload open
dashboard pages. There is no database migration. The query index is rebuilt once. If you serve the dashboard from
somewhere other than this `nova serve` (experimental, not supported across releases), plan to rebuild it from this
release.

### After (to v0.125.0)

| What is different | Check |
|---|---|
| **PROV-N output has another form.** `used` and `wasGeneratedBy` lines end in the `-` time marker, the `prov` prefix is no longer declared, a name that starts with `-` or `.` or ends with `.` has that character escaped with a backslash, and an activity time that is not a valid `xsd:dateTime` is `-`. PROV-JSON is unchanged. | programs that match these lines |
| **`nova redact` and the redact route of `nova serve` stop after 600 seconds.** Nothing is rewritten then: the command exits 2, the route answers 413, and the run counts as not redacted. A redaction now also reads `tool-permission-events.jsonl`, and a folder that cannot be read stops it (exit 2, or 409). | scripts that redact large runs read the exit code |
| The checks of an uploaded file (experimental) answer 413 for a list or object of more than 10,000 items. | clients of `POST /api/console/read/…` |
| **MLflow publish, link and link check (experimental) follow no redirect and refuse Databricks.** See [redirects](../integrations/mlflow.md#redirects-are-not-followed). A comparison with a capsule that may be missing calls now says `inconclusive`, and its `schema_version` is `0.2.0`. | programs that switch on the comparison state |
| Support bundles, `nova serve` records and log lines and SIEM exports mask more (ruleset `v27`, experimental), and the dashboard audit log masks the value under a key such as `accessToken`. What was written before is not changed. | make a support bundle again before you share it |
| Evidence Bundle verification, `nova verify-envelope` and signed approvals refuse a JSON object that names a key twice. | `nova verify <bundle>.zip` for the bundles you rely on |
| `nova safety-case verify` exits 7 for a replay claim whose attestation file cannot be read as one, or whose `capsule.yaml` is absent or blank. | run it once on the cases you rely on |
| `nova hold` exits 1, and the dashboard API answers 503, when the audit log cannot take the record. No hold is placed or released then. | monitoring of the disk and permissions of the audit log |
| A delete of a run by `nova serve`, `nova capsule delete` or the retention purge erases nothing when the directory changed after the checks (409 `run_changed`, exit 1), and refuses a link in the capsule store. | run failed deletes again after a look |
| `nova serve` answers 409 for a run that changes while it is read. | clients retry |
| `--runner kubernetes`: when no pod can say how the workload ended, the capsule says `status: aborted`, `error.type: OutcomeUnknown`, and exit code 1 is a placeholder. | pipelines that read the status |
| The Art. 12 report gives `requirements[].basis` the new value `not_stated` unless a remote biometric identification system is declared. | a consumer that validates `basis` accepts it |
| A PROV export of a capsule whose lineage `artifact_ref` is not an object is refused (422 on the route), with the line named. | correct or leave out that capsule |
| Scores (experimental): in a score window (Python only), listed runs that hold the same recording are `recording_reused`, not separate passes. A second writer of one capsule's scores waits, and over HTTP gets 503 with `Retry-After` after 3 seconds. | clients retry a 503 |
| `nova kg audit` also counts the `USES_SERVER` and `ATTRIBUTED_TOOL` edges, so an edge of these two with a call count of zero now shows. | run it once |
| `nova incident handover` (experimental) refuses a text that holds a telephone number in a written form that it knows. | run one handover |
| The MCP tool `replay_support` (experimental) answers `unknown` for a very large capsule file. | see the CHANGELOG for the limits |

Then run the general checks in [§8](#8-post-upgrade-verification).

### Going back (to v0.125.0)

No database migration has to be undone. Install v0.124.0 again. These differences remain:

| What to know | Check |
|---|---|
| Before you go back, run `nova retention apply` or a new erasure with this release, so that the note of an erasure that was cut off is written to the audit log: v0.124.0 does not write that entry (experimental). | the audit log has the `erasure.request` entry |
| Its `nova restore` reads only `dek_fingerprint` of an erasure receipt, not `other_dek_fingerprints`, so it can bring back one of those further keys (experimental). | restore with this release |
| It follows redirects and writes to Databricks again from the MLflow publish and link functions (experimental). | give it final addresses only |
| It verifies a bundle or an envelope that names a key twice again, and masks less. | check such files with this release |
| It places and releases a legal hold also when the audit log cannot take the record. | look at the audit log after each hold |

---

## From v0.122.0 to v0.124.0

**Status: works today.** The changes of v0.124.0, for an installation that is still on v0.122.0 or older. "This
release" in it means v0.124.0 and every later one. Work through it together with
[the next list](#from-v01220-before-during-after-going-back), which has the steps of that upgrade, with its
**database migration**.

### Before (to v0.124.0)

Install this release in a second virtualenv (here `new/`), so that you can run its checks while the old release serves.

| Do this | Check |
|---|---|
| Take a backup with the **old** release. It leaves out files that you must copy yourself: see [the second list](#before-from-v01220). | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`) exits 0 |
| Repair every `retention-policy.yaml`, of every registry, that does not load (experimental). A file that does not parse, or a binding that could hold (`legal_hold` not false, not disabled) and is wrong, now blocks **every** delete, redaction and other change of a capsule file, whichever registry it is in. The refusal names the registry, the binding and the problem. | `nova retention plan --registry <name>` exits 0 for each registry. It does not read every copy of a policy: a broken copy in another location still blocks, and the refusal names its path |
| `nova api-proxy` in a systemd unit of your own: add `SuccessExitStatus=143` to its `[Service]` section. Stopped by SIGTERM it now exits 143, and by SIGHUP 129, after it has recorded the calls still open. Without the line a normal stop is shown as failed. | after the upgrade: `systemctl stop <unit>`, then `systemctl status <unit>` does not say `failed` |
| Verify the Evidence Bundles you rely on with the new release. It also checks the parts of `manifest.json` that no signature covers, and fails a bundle in which one was edited or added, or whose `signed_at` is not a UTC time such as `2026-01-31T10:11:12Z`. The API, the MCP evidence server and the browser verifier do the same. | `new/bin/nova verify <bundle>.zip` exits 0 |
| OTLP/JSON that you write by hand (experimental): add a `service.name` to the resource. When a span names no service, no instrumentation scope and no NovaFabric mark, the run is now `partial`, not `success`. Exports written by an OpenTelemetry SDK name a scope. | `source_missing` in `metadata.otlp.status_reasons` of the capsule |
| Your own Python programs that use `KGStore`: close a store before you open the same file again. The second open in one process now raises `StoreAlreadyOpenError`; before, it could damage the file. | your tests |
| Repair or remove a `novaseal.yaml` that cannot be read, is not valid YAML, is empty or is not a mapping. It was read as "no file" when the log was looked up; now it is an error. `nova verify` exits 1, as in v0.122.0, and the commands that need the log, such as `nova seal log verify` and `nova policy list`, exit 2; v0.122.0 used the default log and exited 0. `nova seal init` exits 1 and changes nothing, and so does `nova init --force` when a signing key exists. The [exports that check it](../novaseal-configuration.md#when-the-config-does-not-load) refuse (`seal_config_unusable`). Captures go on **unsealed**, and `nova backup create` writes an unsigned set. `nova assure` exits 1 (`unverifiable`) for **every capsule without a seal**, also one that was **never sealed**, because a removed seal cannot be ruled out; before, it did so only when the default log recorded the run. | `new/bin/nova doctor --check-server` prints no `FAIL  seal-key` |
| Correct or unset a `NOVAFABRIC_SEAL_CONFIG` that names a missing file. Captures were already unsealed with a warning, but the lookup of the log read it as "no file" and used the default log. Now commands that need the log, such as `nova seal log verify` and `nova policy list`, exit 2, the [exports that check it](../novaseal-configuration.md#when-the-config-does-not-load) refuse (`seal_config_unusable`), and `nova assure` exits 1 for every capsule without a seal, as in the row above. `nova seal init` only warns about the variable: it works on the default file, and captures stay unsealed until you correct the variable. With `NOVAFABRIC_SEAL_DB_PATH` set, the log is still found. | the same command, in the environment of the service or job |
| Before you export from a host with a `novaseal.yaml`, make sure that it loads. If it does not, for example because of an unknown key such as `merkel_db`, a missing key file or a log listed under `previous_merkle_dbs` that is not there, `nova export-evidence` and the other [exports that check it](../novaseal-configuration.md#when-the-config-does-not-load) now refuse **every capsule without a seal**, also one that was **never sealed** (`seal_config_unusable`): nothing there tells it from a capsule whose seal was removed. `nova eval run` does not pass such a capsule. For a missing previous log, `nova assure` exits 1 too. Before, a capsule that was never sealed was exported. Hosts without a NovaSeal config are not affected. | the same command |
| The same host, before you replay or score: while `novaseal.yaml` cannot be used, a `mocked` or `intervention` replay refuses **every capsule without a seal**, no score is added to one, and `nova energy verify` (exit 3), `nova eval contamination-check` (exit 4) and `nova provenance verify --strict` (exit 1) fail it, also one that was **never sealed**. `sign_reperformance` (Python API) does not sign a comparison with an unsealed replay capsule there. Captures on such a host are unsealed, so correct the file first. Hosts without a NovaSeal config are not affected. | the same command |
| Check that the hash-chained audit log verifies. With one unreadable line or a broken chain, **no seal bypass counts any more**, also one that is in force now, and `nova seal bypass` stores nothing (exit 1; the route answers 503). `nova seal verify` then runs the normal checks. If the log is damaged, [keep it, start a new one and create the bypass again](../novaseal-configuration.md#recover-from-a-damaged-audit-log). | `nova audit-log export --source audit > /dev/null` exits 0; exit 3 names the lines |
| Your own Python programs that call `DEKStore.erase_subject` or start a retention sweep without `retention_months` (experimental): they now follow `NOVA_AI_ACT_RETENTION_MONTHS`, else 6 months. With `0` the key is destroyed at once, which **cannot be undone**. A value that is not a whole number from 0 to 1200 raises `ValueError`. | `env \| grep RETENTION_MONTHS` |
| `nova serve` with the knowledge graph on Linux: a graph worker that uses more than 4096 MiB is now stopped. For another limit set `NOVAFABRIC_KG_WORKER_MAX_MB` to a whole number of at least 512. With any other value `nova serve` does not start (exit 2). | `env \| grep KG_WORKER_MAX_MB` |
| `nova server` with webhooks (experimental) and a SQLite registry: close the registry database to other users, `chmod 600` on `registry.db` and, where they exist, `registry.db-wal` and `registry.db-shm`. It holds webhook URLs and can hold their signing secrets. Until then the server warns at each start, and `nova doctor --check-server` prints `FAIL secret-files` and exits 1. Creating a webhook or changing its URL now also closes the file, so a group that reads it loses access. Close the copies that an earlier `nova restore --force` moved aside too: `chmod 600` on each `.pre-restore-*/registry.db*` in the NovaFabric home. Neither the server nor `nova doctor` looks at them. | `nova doctor --check-server` with the new release and the server's own settings shows no `FAIL secret-files`; `ls -l "$NOVAFABRIC_HOME"/.pre-restore-*/registry.db*` shows `-rw-------` for each copy, or finds none |

### During (to v0.124.0)

Follow [During (from v0.122.0)](#during-from-v01220). It has **one database migration**. Two things are added to it:

| Step | Check |
|---|---|
| With step 3, stop the proxies too. | `pgrep -af 'nova (server\|serve\|capture\|api-proxy\|mcp-proxy)'` prints nothing |
| If you serve the dashboard from somewhere other than this `nova serve` (experimental, not supported across releases), plan to rebuild it from this release. The dashboard API contract goes from 1.7 (v0.122.0) to 1.9. | the **Dashboard** and **Server** lines under **About this console** show the same contract |
| At the end, replace saved copies of the offline browser verifier. An older copy does not check the unsigned parts of `manifest.json`. | open a known good bundle with the new page |

### After (to v0.124.0)

| What is different | Check |
|---|---|
| **CI replay gates: capture the recorded run again.** The secret rules changed (rule pack 0.15.5, which also masks a password under a quoted JSON key and a value with characters written as `\uXXXX`). When anything was masked in the output of the recorded run or of the replay, a mocked replay of an older capsule reads `not_compared`, and `--require-faithful` exits 4. In an older capsule, a value that only the new reading of a rule masks, such as `?auth=…`, is masked on both sides, and a change of it is not reported ([details](../architecture/replay-modes.md#masked-values)). | `grep -l 'REDACTED:' <capsule store>/*/outputs/stdout.txt` lists the capsules |
| **A refused tool call can give another reason.** A capsule of rule pack 0.15.0 or older that keeps only a digest of a tool call's arguments (`record.tool` below the `forensic` capture level) cannot serve that call, before and after the upgrade. When a rule now masks something in the live arguments, such as `?auth=…` or `%2FAKIA…`, the refusal says that they *could not be compared*, not that they are others. `nova replay` exits 1, and 4 with `--require-faithful`. To compare them, capture the run again. | `nova replay <capsule>` prints `these arguments could not be compared` |
| **Capture again a `forensic` run whose tool call has a known kind of key in a URL**, such as `?token=ghp_…`. A mocked replay refuses the unchanged call as one *not with these arguments*, before and after the upgrade, because the older capsule names the masked key differently. A capsule made by this release is served. | `nova replay <run_id> --mode mocked` serves the call |
| **`nova capture` masks a value directly after a name** such as `API_KEY=…` or `password=…`, also in the recorded command. A value after `==`, `:=`, `=>` or `->` counts too, so a command with a comparison such as `token == 'abc12345678'` is concerned. `nova replay` in mocked mode refuses such a new capsule (exit 1, `argv_redacted`). Pass the value in a file, or in an environment variable that you also set for the replay. | `nova capture` prints `strict mocked replay would refuse` |
| **`nova capture` also masks a secret in JSON inside an `sh -c` command** (experimental), for example `sh -c "agent --conf '{\"password\": \"…\"}'"`. The command still gets the real value, but `nova replay` in mocked mode refuses the new capsule (exit 1, `argv_redacted`), also with `--permissive`. Pass the JSON in a file, or write only a `$VAR` as the value and set that variable for the replay too. JSON with spaces in a here-document or in `python -c` code, and JSON right after a short option (`curl -d'{…}'`), are still recorded as typed. Older capsules are not changed. | `nova capture` prints `strict mocked replay would refuse`; `grep -liE '(password\|secret\|token\|api_?key)[\\]*"' <capsule store>/*/capsule.yaml` lists capsules to look at |
| Capsules that exist are not changed and can still hold such a value in clear text. Look before you share them, and change a credential you find. The command lists the files and prints no value. | `grep -rliE '(api_?key\|password\|secret\|token)[=:]' <capsule store>` |
| **CI replay gates on Linux: a workload that loads a compiled library that can open connections** (`pyarrow`, `duckdb`, `psycopg`, `awscrt`, a library opened with `ctypes`) now has `network_observation_coverage: partial` in a mocked replay, whether or not the library connected. The verdict is `not_compared` where it was `faithful`, and `--require-faithful` exits 4. See [compiled libraries in no list](../architecture/replay-modes.md#unlisted-compiled-libraries). | the reason `nova replay` prints names the library |
| Redaction masks more URL passwords. A few URLs that hold none are masked too, such as `http://api:v1/users/a@b.example/x`; the [Run Capsule reference](../architecture/run-capsule.md) says when. | `grep -rl 'REDACTED:url-password' <capsule>` |
| A recorded call line that cannot be read, or a lost tool call, counts. A mocked replay of a capsule with an unreadable line reads `not_compared` (check `recorded_calls_read`), `--mode exact` is not eligible, `replayability.json` says `partial`, and `nova capture --require-replayable` exits 4. Such capsules could read `faithful` or `full` before. | `fidelity.checks` in `replay_result.yaml`; `reasons` in `replayability.json` |
| A mocked replay diverges with `tool_result_not_servable` when a recorded tool result has no `value`. Before, the program got `None`. Capture the run again. | `nova replay <run_id> --mode mocked --require-faithful` |
| A time limit that your program sets with a signal, for example `signal.setitimer`, now also works while capture or replay notes a file, a connection or a started program. A program that ran past its limit under `nova capture` can now stop at it. | run one job that has a limit |
| A model call through `nova api-proxy` whose stream delivers an `error` event is recorded with `status: error`. Counts of failed calls can go up. | `grep -c '"status": *"error"' <capsule>/model-calls.jsonl` |
| Parallel tool calls that a gateway streams without an `index` are recorded as separate calls, by `nova api-proxy` and the OpenAI SDK hook. They were merged into one. Counts of tool calls can go up. | capture one run and compare its tool calls |
| A delete is refused, with the capsule whole, when the volume of the audit log has no room for the entry. `nova capsule delete` and `nova retention apply` exit 1; the delete routes answer 507 `storage_full`. See [Deleting on a full volume](incident-runbook.md#deleting-on-a-full-volume). | `df -h` on the volume of the audit log |
| The same check now also refuses a delete, a redaction or another change of a stored capsule when the audit log is a directory, a pipe or a device such as `/dev/null`, or a file that the user cannot read and write. Before, the change was made and its entry was lost. All actions of `nova retention apply` follow this, not only deletes. The delete routes use the dashboard's own audit file, `dashboard-audit.jsonl` in `$NOVAFABRIC_HOME` or `NOVAFABRIC_DASHBOARD_AUDIT_FILE`. When they cannot open it, for example because it is a directory, they answer 503 before doing anything (`audit_unavailable` from `nova server`). | for each log that exists: `test -f <audit log> -a -r <audit log> -a -w <audit log>`, as the user that runs NovaFabric. The first entry creates a missing log |
| `nova redact`, `POST /api/runs/{run_id}/redact` and `nova migrate-schema` change nothing while a legal hold is active in any registry or a WORM lock is on the run. `nova migrate-schema` exits 1 for such a capsule: run it before you place a hold. | `nova migrate-schema --dry-run` lists what would be left as it is |
| `nova doctor --recover` is new and follows the same holds and locks (experimental). It leaves a held capsule as the killed run left it, **secrets included**, prints `held` and exits 1. It also exits 1 when the audit log cannot take its entry. A retention binding with `legal_hold: true` holds every killed capture, however narrow its `match`: follow [these steps](../cli-reference.md#binding-recover). v0.122.0 has no `--recover`, so you cannot do this before the upgrade. | `nova doctor --recover` prints no `held` line |
| `nova consent record` and `withdraw`, and the `--write` of `nova insurance`, `nova provenance` and `nova science`, are refused under a hold or a WORM lock, and when the audit log cannot take the entry (experimental): exit 1 for `consent` and `provenance`, 2 for `insurance` and `science`. No flag overrides it. The Python call `record_registered_model` raises `MlflowLinkError`, and `nova serve` no longer counts a repeated OTLP request in such a capsule; its answer stays the same. | scripts that run these commands read the exit code |
| Commands that replace a file of a capsule are refused under a hold or a WORM lock (experimental): `nova validate --schemas --write` and a second `nova ledger anchor` or `attest-replay --anchor` (exit 1); an export or `nova energy attest` whose default file is already there, `--output` on an existing file of the capsule, and `nova eval import-inspect` over a dataset facet (exit 2). `POST /api/aibom/generate` with `force` answers 409. Comments, scores and files that are not there yet are still added. `nova validate --schemas --write` also adds an entry to the audit log, and exits 1 when the log cannot take it. | scripts that run these commands on held capsules: give exports an `--output` outside the capsule |
| `nova seal verify` prints a `replaced approval` line for each earlier approval of a proposal, with the proposal, the signer and the time below it (experimental). The exit code is the same. `nova seal approve` keeps the approval it replaces, and exits 1 with nothing approved when it cannot. | scripts that parse the output of `nova seal verify` |
| **A proposal that is signed but cannot be read blocks its capsule** in `nova seal verify`, also when another proposal is approved: exit 3 when it is not a JSON object; exit 7, or that of an earlier failed check such as 8, when its `timestamp` is missing or cannot be read. A new proposal does not help. The message names the proposal: find out where it came from, then [restore its file or move it out of the store](../cli-reference.md#nova-seal-verify-capsule-id---offline). When two proposals have the same signed time, the one without an approval now decides (exit 8). Before, their random ids did, so the check could pass. | `nova seal verify <capsule>` for the capsules with more than one proposal |
| `nova seal approve` exits 1 and stores nothing when the signed proposal is not a JSON object or its envelope has no canonical JSON. | the text on stderr |
| `GET /api/seal/policy` (`nova serve`) and `GET /v0/seal/policy` (`nova server`) answer 422 when the stored promotion policy is not a JSON object or cannot be read. Before, they answered 500, and `/api` answered 200 for a list. | the route answers 200; if not, find the reason in the server log by the error reference |
| With the NovaSeal log in Postgres, `GET /v0/seal/policy` and `POST /v0/seal/{capsule_id}/verify` of `nova server` answer 422, no longer 500. The promotion policy is stored in a SQLite log only, so there is none to read there. | alerts and clients that wait for a 500 |
| Names and signed text are printed as written, with line breaks, control, invisible and blank-looking characters as escapes such as `\n`: by `nova seal approve`, `nova seal verify` and `nova suggest-register`, and in the questions of `nova unregister`, `nova jobs cancel`, `nova support-bundle --confirm`, `nova promote direct --force` and `nova prompt promote --force`. In all but the two `seal` commands, runs of spaces are escapes too (`\x20`). Stored values are not changed. | scripts that parse this output |
| A signing-key ratchet rotation, by `nova seal ratchet rotate`, the dashboard or `nova restore`, needs an audit log that can take its entry (experimental). Otherwise nothing is rotated, and `nova seal ratchet rotate` exits 1. | the audit log has a `seal.ratchet.rotate` entry after a rotation |
| The audit log has three new event types, `capsule.rewrite`, `seal.ratchet.rotate` and `tenant_key.revoke`, and `run.index_delete_refused` now also records a delete that the retention window refused. The actor of a new entry is `cli-user` for a command, `nova restore` for a rotation during a restore, `serve:<token fingerprint>` for a rotation or a repeated OTLP request in `nova serve`, and `python-api` for a Python call that names none. See [the export reference](../cli-reference.md#nova-audit-log-export-experimental-adr-0191). | your SIEM filters and alert rules |
| `nova audit-log export` says on stderr how many lines it could not read, and which. With `--source audit` it exits 3, as before. The dashboard log has no chain, so with `--source dashboard` the exit code stays 0 and the message is the only sign. | the text on stderr of scheduled exports |
| A `nova capture` capsule names the active hooks in `metadata.wire_capture_hooks` (experimental), or says `wire_capture: not-reported` or `none-active`. A call count of `0` with one of these two does not mean that no call was made. | `grep -A3 '^metadata:' <capsule>/capsule.yaml` |
| `nova verify --json` prints a result with `valid: false` for a `.seal` that cannot be read; v0.122.0 ended with a traceback. The exit code is 1, as before. | `nova verify <capsule> --json` |
| Commands that do not check the seal themselves now refuse a capsule whose `.seal` is a file, a link or cannot be read, or whose `.seal/manifest.dsse` is damaged. Most read past it with exit 0. `nova cost estimate`, `nova graph agent`, `nova lineage import`, `nova lineage emit-openlineage` and `nova pii status` exit 1; `nova media list`, `nova energy`, `nova eval contamination-check`, `nova eval inter-rater`, `nova eval offline`, `nova comment list` and `thread`, `nova provenance show`, `verify`, `output`, `watermark show` and `bind`, and `nova kg ingest`, `build-provenance`, `build`, `detect`, `attack-path` and `blast-radius` exit 2. `nova kg ingest --all` counts such a capsule as failed, ingests the others and exits 0. `nova seal sign`, in-toto statements and a key rotation in the accountability ledger refuse it too, and `list_capsules` of the MCP evidence server says `sealed: true`. | `find <capsule store> -maxdepth 2 -name .seal ! -type d` lists such files and links, not damaged manifests; `nova verify <capsule>` finds both and gives the reason |
| More commands refuse a capsule **file** that is a link or a special file, among them the ledger commands, `nova pii status`, the safety case compiler, `nova migrate-schema`, the framework adapters and the finance exports. The capsule directory itself may still be a link. | `find <capsule store>/*/ -mindepth 1 \( -type l -o -type p \)` lists none; else put a real file in place of each |
| An entry of the capsule store that is a symbolic link is not deleted: `nova capsule delete` exits 1, `DELETE /api/runs/{run_id}` of `nova serve` answers 400, and `nova retention apply` does not purge it. Remove the link yourself if the run should leave the store. | `find <capsule store> -maxdepth 1 -type l` |
| **`nova lineage emit-openlineage` and `nova energy attest` refuse a capsule whose seal was removed or does not verify** (exit 2; it was 0). One such capsule in a folder stops the whole `emit-openlineage` batch before anything is sent. While `novaseal.yaml` cannot be used they refuse every capsule without a seal too. Find out why the seal fails, and move the capsule out of the folder to send the others. `GET /api/lineage/{run_id}/emit-openlineage` still answers, with `seal_status` and `seal_reason`. | `nova verify <capsule>` for each capsule of the batch; the command names the ones it refuses |
| **Three checks no longer pass a capsule whose seal was removed or does not verify**, for example because a file was edited after sealing: `nova energy verify` exits 3, `nova eval contamination-check` exits 4 and `nova provenance verify --strict` exits 1. Reports such as `nova cost estimate`, `nova media list`, `nova memory`, `nova lineage import` and `nova kg ingest` keep their exit code and print a `Finding:` line on stderr. They now read every sealed file, so they take longer on a large capsule. | `nova verify <capsule>` gives the reasons; jobs that treat any text on stderr as a failure |
| A file added to a capsule after sealing, such as a later `lineage.jsonl`, `eval_result.json` or `energy-receipts.jsonl`, is no longer in what `nova lineage emit-openlineage` and `nova energy attest` put out, nor in `nova lineage export-prov` and `nova export --html` when the capsule is named through a link. A `note:` on stderr names the file. The capsule hash that `emit-openlineage --with-facets` sends can differ from the one sent before. | tools that match this hash; to include the file, capture the run again |
| Exports and reports print a `note:` on stderr for a capsule without a seal when a removed one could not be looked for: the NovaSeal log is in Postgres or cannot be read, or, for a report, `novaseal.yaml` cannot be used. A `.seal/` without its signed manifest gives a warning. The output is the same. | jobs that treat any text on stderr as a failure |
| `nova evidence completeness` still exits 0 for a capsule whose seal does not verify, but says so on stderr and adds `seal_status` and `seal_reason` to the JSON. Exit 0 is not a verdict: use `nova verify` for that. | jobs that validate this JSON or treat text on stderr as a failure |
| Text in an audit entry that UTF-8 cannot hold, such as an odd file name, is stored escaped (`\udcff`). Before, the entry could fail after the change was made. | tools that match file names in the audit log |
| Airflow task loops (Airflow 3.4, experimental): `NovaVerifyOperator` in a loop accepts only a capsule of its own iteration, and never one whose loop position could not be read. v0.122.0 did not read the loop position. The [DAG run completeness gate](../../integrations/airflow/README.md#dag-run-completeness-gate) is new, so no verdict that you have changes with it. | run one DAG with a task loop |
| If you copied `nova_task.py` from the `airflow-dag` example (experimental): take `dag.py` with the new one. `Outcome.reference` now needs the attempt, and `check` takes that reference with `dag_id`, `dag_run_id`, `task_id` and `map_index`. The gate answers `INVALID` for a capsule of another DAG run, task or try, and `UNAVAILABLE` when `NOVA_DEMO_CA_BUNDLE` is set but empty. Unset it to accept any signer. | `env \| grep NOVA_DEMO_CA_BUNDLE`; run the DAG once |
| `cli_cmd` of `GET /api/admin/new-run-id` now suggests `nova capture --emit-spool` (experimental). | scripts that run or parse this text |
| An unknown top-level key in `novaseal.yaml`, such as `merkel_db`, is named in a warning on stderr by each command that looks up the log, once per process. The key is ignored there, as before. The new `nova doctor --troubleshoot` says `FAILED` and exits 1 for it. For a capsule without a seal, `nova verify` says that a removed seal was not checked (exit 1, as before), `nova assure` exits 1 (`unverifiable`), and the [exports that check it](../novaseal-configuration.md#when-the-config-does-not-load) refuse it, also if it was never sealed, and also when `merkle_db` or `NOVAFABRIC_SEAL_DB_PATH` names the log. With any unknown key, `nova verify` and `nova assure` also exit 1 for a capsule whose seal is **intact**; v0.122.0 exited 0. Captures stay unsealed until you correct the key. | `nova doctor --troubleshoot` does not say `FAILED` for sealing |
| Log watchers: `nova server start` logs the missing migration stamp of its own SQLite registry as information, no longer as a warning, and a first `nova serve` in a new home prints a hint instead of a warning. | your alert rules |
| Seal, approval and Sigstore checks, OTLP import and the audit report check answer a fixed text with an error reference, not a server path, a library error or unverified envelope text. Exit codes are unchanged, except that a signed `policy_version` of `true` or `1.5` is now refused. | programs that match the old message texts or `finalization_error`: find the reason in the server log by the error reference |
| `nova verify` also takes a run id (experimental). v0.122.0 answered `capsule directory not found` (exit 1) for one unless a folder of that name was in the working directory. Now it checks the stored capsule and names it in a `note:` on stderr, so the exit code can be 0. | `nova verify <run id> --json` gives the folder as `capsule_path` |
| `nova diff` reports more differences: the `status` and `exit_code` of the run, and the response model, finish reason and error message of a model call. The counts go up. With `--assert-no-regressions`, a pair that passed before can exit 1, and an unfinished capture without another difference exits 2. | run the gate once on a known good pair |
| A mocked replay below capture level `forensic` does not name the files it compared, also for older capsules. In `replay_result.yaml`, `excluded[].path` and `differences[].path` are `(withheld)`, with a `path_digest` ([details](../architecture/replay-modes.md#what-the-result-keeps-of-content)). The verdict does not change because of this. | scripts that read these paths; `NOVA_CAPTURE_LEVEL=forensic` keeps the names |
| `nova eval export-inspect` (experimental) writes a captured run as one sample, with its outcome, model and token usage. v0.122.0 wrote no sample and the model `novafabric/unknown` for a run without scores. | export again the logs you use |
| `nova eval export-inspect -o <name>.eval` (experimental) writes an `.eval` archive, not JSON under that name, and exits 2 if the file exists. A log with no recorded status says `started`, not `success`. Notes on what the log leaves out are printed on stderr. | scripts that write a `.eval` name or expect an empty stderr |
| The Seal tab of the dashboard and `GET /api/seal/{capsule_id}/proposals` (experimental) say `unreadable` for an approval whose signer cannot be checked. `nova serve` without `NOVAFABRIC_PROMOTE_CA_BUNDLE` says so for **every** approval; v0.122.0 showed the proposal as not approved. The stored approval is not changed. | set the variable for `nova serve`; the approval reads `approved` |
| Printed text has changed: `nova seal verify` adds a line `signed for environment: <name>` when it passes, `nova backup create` lists more stores that are not in the set, `nova support-bundle` lists `Files in the bundle` with sizes instead of `Members`, `nova seal log verify` adds the backend, and a missing `opa` gives one `warning:` line. | scripts that parse this output |
| Some JSON answers have new fields, such as `unreadable_counts` in `nova evidence completeness`, and `known`, `truncated` or a total in lineage, asset and cost answers of `nova serve`. | clients that refuse unknown fields |
| `nova audit-log tail` names on stderr the lines that it skips. | scripts that treat any output on stderr as a failure |
| Support bundles, `nova serve` logs and SIEM exports mask more (ruleset `v26`), such as the value of a name ending `_pass`, the value in `Bearer password: …`, after an arrow (`password => …`), in a flag after a written line break (`\n--token …`) or in text that holds invisible characters. Files written before are not changed. Make a support bundle again before you share it. | `nova support-bundle` |
| An approval note may be at most 4,000 characters. `nova approve` exits 1 for a longer one, the dashboard's approve route answers 400, and `approve_asset` raises `ApprovalNoteTooLongError`. No approval is recorded then. | scripts that write long approval notes |
| Text that looks like a credential gives a warning on stderr when you store it: in an asset spec, a prompt, a hold reason, an approval or annotation note, a queue description, or the rationale of `nova redact --mark-unsafe-skip`. The text is stored as before and the exit code is the same. The dashboard's register and approve routes can answer an extra `warnings` list. | clients that refuse unknown fields in these answers |
| `nova evidence bind-custody` binds only audit entries known to be about the run. Entries that name no run, such as rewrites of a renamed capsule recorded by an earlier release, go to the new optional field `unattributed_events`. A new block of such a capsule can read `requires-foundation` where the old one read `self-authenticating`. `nova evidence check-admissibility` no longer passes an older block that holds an event of another run: bind that capsule again. | `nova evidence bind-custody` prints a note with the number |
| `nova lineage import` files a capsule under the `run_id` of `capsule.yaml`, not under its folder name. Run it again on capsules in a renamed folder; this replaces the old rows. The output then reads `<run id> from <folder>`. A copy in another folder that lacks an edge indexed for its run is skipped (exit 1). A folder named after the run replaces what is indexed, and a warning on stderr gives the number of edges removed. | the graph shows the run id |
| Binding MCP tool calls to a Kubernetes audit log (experimental, Python API `bind_tool_calls_to_k8s_audit`): some calls that were `allowed` are now `unknown`, also for evidence you already have. The new reasons are `request_without_audit_id` (an HTTP span below the call has no audit ID, also one to another backend), `request_not_placed` (a request of the trace has lost its place, for example because its parent span is not in the export), `namespace_not_stated` and `audit_id_outside_call`. [The guide](k8s-tool-call-binding.md#results) says how to record every audit ID. | run your report again and look at `reasons` |
| `nova evidence completeness` and `nova evidence bind --key` also name the run by the `run_id` of `capsule.yaml`. | scripts that compare it with the folder name |
| More wrong input exits 2: a damaged SQLite database (it was a traceback and exit 1), an unknown `--kind` of `nova lineage`, a wrong `--type`, `--confidence` or empty name in `nova kg alias register`, and an output path of `nova promote direct --slsa-provenance` that cannot be written. Nothing is written or promoted then. | scripts that read the exit code |
| Exit 2 and one `error:` or usage line, where it was a traceback, also for: an argument that is not UTF-8, an unknown `--format` of `nova kg build-provenance`, an empty `--run` of `nova assure-baseline pin`, and an `--expires-in` of thousands of digits. | scripts that read the exit code |
| `nova export-blob --dest ""` exits 2 and writes nothing. Before, it wrote the blobs into the working directory and then crashed. An unset variable in a job can cause this (`--dest "$DEST"`). | in the working directory of such a job, look for an `objects` folder without an `export-manifest.json` beside it |
| **NATS (experimental): a URL that cannot work ends the command at once**, exit 1. `nova lineage consume` and `nova kg ingest --source nats` retried it for about two minutes. This is a host name that does not exist (yet) or is not valid, `ws://` without the `aiohttp` package, or a TLS certificate that cannot be verified; the message says which. A server that refuses the connection is retried as before. | in a container or unit that can start before the broker's name exists, set a restart policy; run the command once against your broker |
| JSON that is nested too deeply, or holds a number of more than 4,300 digits, gives one `error:` line and exit 2 (it was a traceback and exit 1). So does a damaged signing key in the keyring: restore it from a backup, it is never replaced. `nova aibom validate` lists a part of the wrong type as a validation error (exit 1), and `nova kg build --path` names a folder or file that is not its graph store (exit 1). | scripts that read the exit code |
| OTLP export of a capsule (experimental; `export_capsule`, `export_to_mlflow`, `deliver_capsule`): it raises `OtlpExportError` and sends nothing when `model-calls.jsonl`, `tool-calls.jsonl` or `trace.jsonl` is a link, a special file or has no read permission. Such a stream was sent as empty, with status `accepted`. It also refuses a capsule whose records need more than 128 MiB of memory, about 290,000 plain trace spans. A line over 16 MiB is left out and counted in `skipped_lines`. | `find <capsule> -maxdepth 1 -name '*.jsonl' ! -type f` prints nothing; handle `OtlpExportError` in your own programs |
| OTLP trace ingest (experimental) no longer stores short strings, numbers and booleans from tool arguments and results, only their type, size and a keyed digest, under `otlp.content_withheld`. The input and output of a Langfuse SDK `tool` observation, which were lost, are now kept in the same way. To store the content, set `NOVA_CAPTURE_LEVEL=forensic`. Capsules that exist do not change and can still hold such values. | readers of these fields; one new import |
| The MCP evidence server (experimental) answers `capsule_unreadable`, not `internal_error`, for a capsule whose seal it has no permission to read, and `verify_capsule` answers `valid: false`. | clients that match the error code |
| `revoke_tenant_kek` (experimental, Python API) raises `TenantKeyHeldError` while a legal hold is active in any registry, or one cannot be read, if the tenant has a key file. An enabled [retention binding](../cli-reference.md#binding-legal-hold) with `legal_hold: true` counts as one. | your own programs that revoke tenant keys |
| **`legal_hold: true` on a retention binding holds on every path** (experimental): delete, redaction and the other commands that replace a file, PII erasure, restore replay and tenant revocation, not only the sweep of its own registry. An erasure also keeps the key while `NOVA_PII_PEPPER` is unset or not the capture pepper and a matching capsule names a subject, and while the capsule store is not there. No hold stops `nova restore --force`: it moves the live files aside and writes the backup's copy. | list the bindings with `legal_hold: true` in your `retention-policy.yaml` files; set `enabled: false` on those that should not hold |
| A capsule that crashes, hangs or overfills the worker of the knowledge graph is left out of the graph, and the ingest goes on. | `nova kg status` lists it; to try again: `nova kg ingest <capsule> --path <store>` |
| Mocked replay with the MCP Python SDK 2.x refuses a `tools/call` sent with `ClientSession.send_request` or `ClientSession.request`. Such a call could run the real tool before. A recorded JSON-RPC error comes back as `MCPError`. | replay one run of each such program |
| Reports and lineage exports say how many unreadable lines they left out: a warning on stderr, and `skipped_lines` in the API answers. The exit code is the same. The OpenLineage export adds the `version` facet to a dataset recorded as `name@version`. | jobs that treat any text on stderr as a failure |
| The logs of `nova serve` and `nova server` mask the URL parameters `auth`, `key` (from 8 characters) and `code` (from 16), also in a percent-encoded URL. Logs written before are not changed. | look at old logs before you share them |
| The first start of `nova serve` reads every capsule manifest once more; later starts read only new and changed ones. | the first start can take longer on a large store |
| **A SCIM group `PATCH` now removes a member in the form Entra ID sends** (experimental): `remove` with path `members` and the members in `value`. v0.122.0 answered 400, so a person removed from a group in the identity provider kept the group's role. Without a `value` it empties the group. A `value` of `null`, a member entry without a `value`, an `add` without a `value`, or a `remove` with an unknown key in place of `value` (`Value`) is a 400. | compare the members of each group in `GET /scim/v2/Groups` with your identity provider, and remove who should not be there |
| **SCIM reads the names of attributes in any letter case** (experimental). v0.122.0 created an **active** user for `"Active": false` or `"isActive": false`. The first now creates an inactive user; the second, an unknown name that ends in `active`, is a 400. So is an attribute given in two spellings. | compare `active` of each user in `GET /scim/v2/Users` with your identity provider, page by page (at most 200 per page), and deactivate who should not be active |
| **SCIM `active: false` also revokes the roles of a user who is already inactive** (experimental). Roles and memberships given after the first deactivation stayed in v0.122.0, and worked again after a reactivation. Without OIDC, the `admin` role of such a user no longer counts for the last-admin guard: removing the last admin who can log in is refused (409; `nova server revoke-role`: exit 2). | send `active: false` again for each inactive user; keep a second active admin |
| **A SCIM group `PUT` with `Members` keeps its members** (experimental). v0.122.0 answered 200, emptied the group and took the group's role from everyone in it. An unknown name that ends in `members`, such as `groupMembers`, is a 400 when `members` is missing. | compare the groups as in the row above; send the group again where members are missing |
| **`PUT /scim/v2/Users/{id}` works** (experimental). An Okta custom app sends every user update this way. v0.122.0 answered 405, so a person who was deactivated there stayed active and kept the roles. Another `userName` is a 400, except with `active: false`. | send the deactivations that failed again, then compare `GET /scim/v2/Users` with your identity provider |
| **A blank name is refused for a new SCIM user or group (400) and a new organization or workspace (422)** (experimental), and so is a new SCIM `userName` with a space at its start or end. v0.122.0 stored them. Those that are stored can still be read, updated and deleted. A user with such a `userName` who is deleted cannot be created again as an active user: the name stays blocked. A create with `active: false` under such a name is a 400 and stores no user, but it still revokes the roles and blocks the tokens and API keys of that name; other requests that take access away are not refused for a name. Setting `active: true` later on a stored user with such a name is not refused, because users stored earlier must stay able to come back: `"bob "` is then an active account next to `bob`. | look for such names in `GET /scim/v2/Users`, active and inactive, and correct them in your identity provider |
| **A new name that shows nothing, or holds a control character, a hidden or bidirectional character, a line or paragraph separator, a space other than the ASCII one, a zero-width space or a byte order mark, is refused** (experimental): SCIM users and groups (400), and organizations, workspaces, membership principals, role subjects and API key owners (422). The joiners U+200C and U+200D stay accepted inside a visible name. v0.122.0 stored such names. Those that are stored can still be read and removed, and a refused name does not keep access that a request takes away. | if your identity provider or a script sends such a name, correct it there; find stored ones in `GET /scim/v2/Users`, `GET /scim/v2/Groups`, `GET /v0/admin/roles` and `GET /v0/api-keys` |
| **Creating a SCIM user with `active: false` revokes the roles and memberships that the `userName` already has** (experimental), for example from `nova server assign-role`. v0.122.0 kept the roles, and refused the login. Without OIDC, for the last `admin` who can log in the create is a 409 and changes nothing; v0.122.0 created the user and so locked that admin out. | after a 409, give another active user the `admin` role, then send the create again |
| **An erasure first rewrites `dek.db`** to clear older copies of keys (experimental): `nova pii erase`, both REST erasures, a `crypto-shred` of `nova retention apply` and the key replay of `nova restore`. When another program uses the file for more than 30 seconds, or the disk is full, the key is **kept** and the erasure fails: `nova pii erase` exits 1. | give the file system free space for a copy of `dek.db`; run a failed erasure again |
| **A new conversation turn id that holds an `@` or whitespace, or is longer than 256 characters, is refused** (experimental, Python API): `novafabric.hitl` raises `TurnIdError`. Threads already stored read as before. | use a counter or a random id for `turn_id` and `parent_turn_id` |
| An audited action of the dashboard answers `503` and does nothing when the dashboard audit log cannot be written. Revoking a token or a role and signing out still work: see [What is recorded](../dashboard.md#what-is-recorded). | monitoring of the disk and permissions of `$NOVAFABRIC_HOME/dashboard-audit.jsonl` |
| `nova server` routes that change something (experimental), such as capsule upload, asset registration and promotion, evidence export and replay scheduling, answer `503 audit_unavailable` and do nothing when their audit log cannot be written. Revocations and SCIM changes still go ahead: see [Audit records of `nova server` routes](../api-reference.md#audit-records-of-nova-server-routes-experimental). | the service user can write `$NOVAFABRIC_HOME/dashboard-audit.jsonl` and the hash-chained audit log; watch the disk they are on |
| **ZIP archives with a bzip2 or LZMA member are refused**: an upload to `POST /v0/capsules` (400) and a session bundle in `nova session verify-bundle` and `import` (exit 1). The Python readers refuse an Inspect `.eval` log and skip a capsule archive for the knowledge graph. NovaFabric never wrote such members, so this concerns only archives that another tool packed. | `unzip -v <archive>` shows a method other than `Stored` or `Defl`: unpack it and pack it again with deflate |
| **A `capsule.yaml` or `capsule.json` over 16 MiB is refused by every reader**, with a message that names the file and the limit (`validate`, `diff`, `replay`, `export-blob`, `migrate` and others). `nova import` still imports such a capsule byte for byte and says that it did not read the manifest. Seal checks already had this limit. `nova retention` read a manifest of up to 32 MiB: one over 16 MiB is now listed as unreadable, is not planned, and while it exists no crypto-shred is done for any capsule that names a PII subject (`inventory_incomplete`). | `find "$NOVAFABRIC_HOME/capsules" -name 'capsule.*' -size +16M` prints nothing; read such a capsule with the release that wrote it |
| **`nova backup verify`, `nova restore` and the list of sets bound what they read of a set's `manifest.json`** to 64 MiB, or 256 times the size of the set's file where that is more, and refuse a manifest object of more than 1,000 keys. `object_store_manifest.json` is read within the same limits. `nova backup create` writes no set over them: it exits 1 with `No set was written` for a store with very many files that have long names and little content. | if `create` says so, shorten or move those files and create the set again |
| The knowledge graph's reader of capsule ZIPs (`CapsuleEventConsumer.iter_from_directory`, Python only) leaves out a line over 16 MiB, and a whole event file of more than 100,000 lines, or of more than one line for every 8 bytes of the ZIP file where that is more. It reads nothing of a capsule ZIP whose event files unpack to more than 1 GiB together. Each is named in a warning. `nova kg ingest` reads capsule directories and is not affected. | read the warnings of the first ingest; unpack a capsule that is named and ingest its directory |
| The final event of `GET /v0/replays/{replay_id}/events` (experimental) has the `id` `end`; in v0.122.0 it had none. | a client that reads every `id` as a number must allow for `end` |
| OTLP ingest (experimental) writes an e-mail address, a UUID or a run of 16 or more hex digits with letters and digits in an attribute **name** as `[REDACTED:email]`, `[REDACTED:uuid]` or `[REDACTED:hex]`. Capsules already written do not change. | change filters that match such a name |
| OTLP ingest (experimental) answers 400, and writes nothing, for a JSON body of more than 1,250,000 objects and arrays, on the trace and the log route, and for a protobuf log export of more than 1,000,000 list items. No setting changes these limits. | an exporter that logs a 400 must send smaller batches |
| **Tar archives with sparse entries or very large extended headers are refused**: `nova import` (exit 3), `nova backup verify` and `nova restore` (exit 1), and `verify_airgap_bundle.py` (exit 1). The limits are 1 MiB for one extended header, 16 in a row, and 16 MiB for all together; for a large backup set, 128 times the size of the file. Archives that NovaFabric wrote pass; one that was unpacked and packed again by hand may not. | verify the archives you keep with the new release. If one is refused, use the original that NovaFabric wrote. Without it, unpack the backup set or export with `tar` and pack it again without `--sparse`, with the same file names: hashes and signatures are about the files inside |
| **`nova retention apply` skips a crypto-shred when it cannot look into every capsule folder** (experimental): one that its user may not enter, or a link whose target is missing. v0.122.0 did not notice such a folder, and destroyed a key that the capsule in it may share. The record is now `skipped` with `inventory_incomplete: <capsules>`. The key stays and the data is **not** erased, but the exit code is still 0, so a scheduled job does not fail. | `nova retention plan -r <registry> --json` as the user of the job: `unreadable_capsules` under `unknown_subjects` is empty. If not, give that user access to each folder it names. Replace a link with the real folder; mounting its target is not enough, because links are never followed. Then run `apply` again |
| The air-gap bundle verifier (experimental) refuses a key file that holds anything but one ed25519 public key, such as a comment or a second key, and prints `public key SHA-256`. Take the new `verify_airgap_bundle.py` to your isolated hosts; it verifies older bundles too. | the printed value is the one from the build machine: see [Verify and install](air-gapped-install.md#82-verify-and-install-isolated-host) |
| `nova backup create --profile pg` and `nova restore` (experimental) refuse a DSN whose password cannot be located, with exit 1: for example one with an unescaped `/` in the password, an upper-case key such as `PASSWORD=`, or a `host` or `dbname` that is itself a DSN. v0.122.0 passed such a DSN on to `pg_dump`. [Percent-encode](backup-restore.md#12-server-mode-postgres) the special characters. | run the scheduled backup once with the new release |
| Commands wait 30 seconds, not about 130, for each address of a Postgres host that does not answer. For a database that needs longer, set `connect_timeout` in the DSN or `PGCONNECT_TIMEOUT`. | jobs that start before their database |
| `nova audit-log tail --syslog` stops with exit 2 when the receiver takes no message for 30 seconds; it waited without a limit. | run it under a supervisor that restarts it and reports the exit |
| An API key with an empty workspace name cannot be created any more (exit 1, or a 400). With `api_keys.enforce_workspace_binding` on (experimental), an existing one gets `403 workspace_binding_invalid`; v0.122.0 treated it as a key without a workspace. An unset variable in a script can cause this (`--workspace "$WS"`). | `nova server api-key list --json` shows no key with `"workspace": ""` or only spaces (the table shows such a name in quotes); replace one that it shows |
| `nova restore` writes `registry.db` with mode 0600, also from an older backup set. It was 0644. With `--force`, the old file that it moves into `.pre-restore-…/` loses its group and other permissions too. If another user or a group reads the file, give access again after a restore. | `stat -c %a "$NOVAFABRIC_HOME/registry.db"` prints `600` after a restore |
| The audit log has one more event type, `restore.key_replay`: `nova restore` writes one entry for each key in the restored `dek.db` that a crypto-shred or an erasure on record names, destroyed again or kept (experimental). A restore that cannot write it fails. See [Backup and restore](backup-restore.md). | your SIEM filters and alert rules |
| `nova diff --cycles --assert-no-regressions` (experimental) exits 1 for more earlier failures that are not resolved: a case that goes from `fail` to `error` or back, one that is `not_run` in the later cycle, and one that is missing because the later cycle declares no evaluation results. v0.122.0 has no `--cycles` option (the comparison was Python only) and left them out of the gaps. | run the gate once on a known good pair of cycles |
| `nova serve` (experimental): where the name of a saved view is cleaned for a role below `admin`, its id is shown as a stand-in, `view-withheld-…`, which works in requests only until the server restarts. Stored ids do not change. | scripts with a `read` or `operate` token that keep an id from a listing: `GET /api/views` |
| `nova embodied sim2real verify` (experimental) exits 2 and prints `NOT CHECKED` when it compared nothing: no `run_id`, no matching checkpoint and no file given. It exited 0. | scripts that read the exit code pass `--policy`, `--env` or `--randomization` with the local file |
| `nova provenance show`, `verify`, `output` and `watermark show` (experimental) exit 2 for a `media_provenance` or `watermark_presence` facet that is malformed. They exited 0 and reported no facet. | scripts that read the exit code |
| `nova serve` does not start when it cannot read its token file (`.serve-token` in `$NOVAFABRIC_HOME`). It used to make a new token. | `test -r` on the file, as the user that runs `nova serve` |
| `nova restore` (experimental) fails in more cases, for example when the restored home holds a key and a `dek.db` that it reads for notes of a shred cannot be read, or when an audit log or the erasure queue cannot be read. See [Backup and restore](backup-restore.md#a-shred-that-is-not-on-record-yet). | read the restore report; do not use a home whose restore failed |

Then run the general checks in [§8](#8-post-upgrade-verification).

### Going back (to v0.124.0)

Follow [Going back (from v0.122.0)](#going-back-from-v01220). It undoes the **database migration** and names the capsules
that v0.122.0 does not read. These differences remain as well:

| What to know | Check |
|---|---|
| Its mocked replay of a capsule made by this release reads `not_compared` when anything in the output was masked. Capture again for a CI gate. | `fidelity.verdict` in `replay_result.yaml` |
| It does not mask a value after a name, or a secret in JSON in the command, so new captures can hold one again. | keep credentials out of commands and output |
| It does not accept a custody block with `unattributed_events`: its `nova evidence check-admissibility` answers `incomplete` and exits 3, and its `evidence-bundle` schema does not allow the field. v0.122.0 has the same rule. Check such a block with this release. | `grep -l unattributed_events <custody files>` |
| It reads an unusable `novaseal.yaml`, or a `NOVAFABRIC_SEAL_CONFIG` that names a missing file, as "no file" again, and ignores an unknown key such as `merkel_db` when it looks up the log, so a capsule whose seal was removed can read as never sealed. | repair the file or the variable first |
| It honours a seal bypass again while the audit log is damaged, also one that was withdrawn if the damaged line is its `seal.bypass.abort`. It puts out OpenLineage events and energy receipts of a capsule whose seal does not verify, and stores short values from OTLP tool arguments and results. | `nova audit-log export --source audit > /dev/null` exits 0; `nova verify <capsule>` before you send |
| Its `nova seal verify` can pass on an approved proposal when another one has no readable `timestamp`, or has the same signed time. | verify such a capsule with this release |
| It looks up a capsule in a renamed folder by the folder name again in `nova lineage import`. | import such capsules with this release |
| Its `nova restore` writes `registry.db` with mode 0644 again. | run `chmod 600` on the file after a restore |
| It refuses a SCIM group `remove` with path `members` again (400), so a person removed in the identity provider keeps the role. | remove the person with `PUT /scim/v2/Groups/{id}`, with `members` in lower case |
| It answers 405 to `PUT /scim/v2/Users/{id}` again, creates an active user for `"Active": false`, and empties a group for a `PUT` with `Members`. | deactivate a person with `PATCH /scim/v2/Users/{id}` and `active` in lower case |
| It ignores the approvals that `nova seal approve` kept as replaced, the list of capsules left out of the graph, and the `manifest_stamp` column, which it lists as one more field of a run in `GET /api/runs`. None of them does harm. | nothing to do |

---

## From v0.122.0: before, during, after, going back

**Status: works today** for the upgrade itself; a feature marked experimental elsewhere stays experimental. This list is
for a working v0.122.0 installation. "This release" in it means the first release after v0.122.0 and every later one.
0.123.0 was never published, so its [release note](../releases/v0.123.0.md#behaviour-changes-and-upgrade-notes) applies as well. From an older release, read
the entries in [§6](#6-version-specific-upgrade-notes) between yours and this one first.

### Before (from v0.122.0)

Install this release in a second virtualenv (here `new/`) and run its checks against your current configuration, while
the old release still serves. If you never run `nova server`, `--check-server` still checks your seal key; without the
`server` extra it also prints `FAIL server-extra` and exits 1, which you can ignore.

| Do this | Check |
|---|---|
| Take a backup with the **old** release. | `nova backup create -o pre-upgrade.tar.gz` (server mode: add `--profile pg`; `pg_dump` alone misses the keys, SCIM users and workspaces in `registry.db`) exits 0 |
| Copy what that backup leaves out **without saying so**: `registries/` (legal holds, retention policies), `sessions/`, `replays/`, `evidence/` (the signed bundles exported from the dashboard), `promote/` (signed proposals and approvals; `~/.local/share/novafabric/promote/` when `NOVAFABRIC_HOME` is not set), `erasure.db` (the queue of erasure requests, also those still pending), `import-receipts/`, `jobs.db`, `dashboards/`, `compliance/`, `exports/`, `policy/`, `object_store/`, `otlp-logs/`, `legal_hold/`, `novaseal.yaml`, `url_registry.yaml`, `promote-signers.yaml` and `evidence-trusted-keys.pem` in `$NOVAFABRIC_HOME`, where they exist. Stop NovaFabric before you copy a `.db` file. `tokens.jsonl`, the list of issued tokens, is left out as well: copy it, protected, or issue new tokens on a new host. Private keys are left out too, unless you pass `--include-keys`. A restore over the same directory keeps them; one on another host has **no legal holds**, and `nova restore` of this release warns about it. | `tar tzf pre-upgrade.tar.gz \| grep -c registries/` prints 0 |
| **Look at `NOVA_AI_ACT_RETENTION_MONTHS` before you upgrade.** v0.122.0 read it only for the erasure queue of the server. Now `nova pii erase`, the crypto-shred action of `nova retention apply`, and `POST /api/compliance/pii/erase` of `nova serve` without `retention_months` follow it as well. A value below 6 shortens the wait: with `0` they destroy the key at once, which **cannot be undone**. Remove the variable to keep 6 months. Any value that is not a whole number from 0 to 1200 stops all three. | `env \| grep RETENTION_MONTHS`, also in cron jobs and service files; both commands print the window and its source first, and the route names them in `retention_window` |
| Correct settings that now stop `nova server start` (exit 2): TLS paths without `tls.enabled`, a step-up age without `step_up.enabled`, an unknown key in a `tls`, `step_up` or `api_keys` block, a second such block, a misspelt TLS, step-up or API-key variable, a switch that is not `1/true/yes/on` or `0/false/no/off`, the `postgres` backend without `NOVAFABRIC_POSTGRES_DSN`. | `new/bin/nova doctor --check-server` prints no FAIL, except `listen-port` while the old server runs |
| Correct unknown keys in `novaseal.yaml`. Captures still run, but are **not sealed**. | the same command, line `seal-key` |
| Correct unknown keys in `retention-policy.yaml`. Every delete is refused until then; `--check-server` does not read this file. | `new/bin/nova retention plan -r <registry>` exits 0 |
| Correct a masking file that cannot be read: `nova capture` now exits 2. | `env -u NOVAFABRIC_CAPSULE_DIR NOVAFABRIC_HOME="$(mktemp -d)" new/bin/nova capture -- true` in the project directory exits 0; the temporary home keeps this test run out of your store |
| Set `NOVA_API_KEY_ROTATE_OVERLAP_S` to whole seconds. | `env \| grep ROTATE_OVERLAP` |
| Server run with `--insecure-no-auth`: list every name clients use in `NOVAFABRIC_SERVER_ALLOWED_HOSTS`. An IP address, `localhost` and the bind host need no entry; other names get 403. | after the start: `curl -i http://<name>:7433/livez` is not 403 |
| `nova api-proxy` and `nova mcp-proxy --listen`: add `--allowed-host <name>` for each other name. | a request to that name is not 403 |
| `nova server` with the S3 capsule store: give it normal AWS credentials. It no longer reads `NOVA_S3_ACCESS_KEY` and `NOVA_S3_SECRET_KEY`. | `aws sts get-caller-identity` as the service user |
| Go collector with `local_wal: true` and `NOVAFABRIC_ENV=prod` or `production` does not start. To forward unsigned, set `local_wal: false` and `fail_open: true`. | `grep -n -E 'local_wal\|fail_open' <collector config>` |
| Building the collector from source needs Go 1.27.0. | `go version` |
| Helm: remove unknown keys from `networkPolicy` and `externalDatabase`, and keep `upgradeAcknowledged: true`. | `helm upgrade nova <chart> -f <values> --dry-run` renders |
| Ansible: remove or rename every `novafabric_` variable the role does not have, your own helpers included. The play stops on them before it changes the host. | compare your inventory with `roles/novafabric/defaults/main.yml` |
| Docker: move a volume mounted on `/home/nova/.novafabric` to `/data/nova`, and use the compose file of this release. A backup made inside an older container may hold no capsules, so copy the data volume too. | `docker compose config \| grep -E '/data\|CAPSULE_DIR'` |
| Compose: look for `NOVA_MODE`, `NOVA_PORT`, `NOVA_WORKERS` and `NOVA_DB_REVISION` in `.env`. They did not reach the container before; now they do. | `docker compose config \| grep -E 'NOVA_(MODE\|PORT\|WORKERS\|DB_REVISION)'` |
| Postgres: count signatures without a tenant, as a superuser or a role with `BYPASSRLS`. The migration stops on them and changes nothing ([§4c](#4c-metadatastore-tables-in-server-mode)). | `SELECT count(*) FROM signatures WHERE tenant_id IS NULL;` returns 0 |
| ClickHouse cost store: the user of `nova serve` must be allowed to create a table and add a column in `nova`. | `SHOW GRANTS` lists `CREATE TABLE` and `ALTER ADD COLUMN` |
| Correct a misspelt `NOVAFABRIC_FAIL_MODE` (it now means `fail-closed`) or `NOVAFABRIC_CAPTURE_WIRE_RESPONSES` (no wire response body is recorded). | `env \| grep -E 'NOVAFABRIC_(FAIL_MODE\|CAPTURE_WIRE)'` |
| A Merkle log location written `user:password@host`, without a scheme, is refused. Write `postgresql://user:password@host/dbname`; a file of that name is written `./name`. | `env \| grep SEAL_DB_PATH` and `merkle_db` in `novaseal.yaml` |
| OpenLineage delivery and the TypeScript SDK no longer follow redirects. Set `OPENLINEAGE_URL` and `baseUrl` to the final URL. | `curl -sI <url>` shows no 301, 302, 303, 307 or 308 |
| Slurm (experimental): the default spool base is now `/var/spool/novafabric-jobs`, not `/tmp/novafabric`. Change job scripts that name the old path, install the prolog, the epilog and the forwarder together, and keep `EpilogTimeout` above 133 s. Old spools are kept but not drained: read "Moving an existing install out of `/tmp`" in [`deploy/hpc/README.md`](../../deploy/hpc/README.md). | `grep -rn /tmp/novafabric <job scripts>` prints nothing |
| `--runner pbs` and `--runner lsf`: the job's working directory is no longer on `sys.path`. A job that imports from it needs `--runner-option extra_env=PYTHONPATH=<dir>`. Slurm, PBS and LSF jobs are no longer requeued: submit a preempted run again. | run one job |
| The `docker`, `kubernetes`, `slurm` and `lsf` runners no longer forward a `NOVAFABRIC_*` variable named like a passphrase, `PWD` or access key. Name it with `extra_env`, or `secret_env` on Kubernetes. | `env \| grep -iE 'NOVAFABRIC_.*(PASSPHRASE\|PWD\|ACCESS_?KEY)'` |
| The reference policy `budget_gate.rego` now counts cache tokens, and denies a call without usage under `require_measured`. Raise the ceiling if you need to. An asset release process that archives the old version before it promotes the new one: `nova rollback` then needs `--to`. | run the policy on a known good run |

### During (from v0.122.0)

One database migration is new: MetadataStore `v006` on Postgres and `v002` on SQLite. The registry track has none.
**Stop every old server before you migrate**: on Postgres, a server on v0.122.0 cannot store signatures in the migrated
table. Nothing warns you: on a migrated SQLite home `nova server start` of v0.122.0 still starts, and only its
`nova db upgrade` stops.
Helm (`Recreate`) and the Ansible role already stop, migrate and start in this order; for Compose, run
`docker compose down` first.

**Installed without the `server` extra** (plain `pip install novafabric`): skip steps 5 and 6, and step 7 if
you run no server. `nova db upgrade` exits 2 there and changes nothing; the local SQLite stores need no command.

| Step | Check |
|---|---|
| 1. HPC: on each node stop the old spool forwarder, then start the new one. Do this before you upgrade the programs that write to the spool, because the old forwarder leaves their `*.jsonl.staged` files unsent. The old one ignores `forwarder.lock`, so never run both on one spool. | `pgrep -a novafabric-spool` shows one process per spool |
| 2. If you use `libnovaspool.so`, rebuild it. With an old copy the slower Python writer is used. | the build in the [collector reference](../collector-reference.md) exits 0 |
| 3. Stop all old servers and captures. | `pgrep -af 'nova (server\|serve\|capture)'` prints nothing |
| 4. Install the new release. Never replace the package under a running server. | `nova --version` |
| 5. Migrate the MetadataStore track, as the owner of the tables. Postgres needs `NOVAFABRIC_METADATA_DSN`; with `NOVAFABRIC_METADATA_BACKEND` unset the store is SQLite. | `nova db upgrade --backend postgres` (or `sqlite`) exits 0 |
| 6. Migrate the registry track. | `nova db upgrade --track registry --backend postgres` (or `sqlite`) exits 0 |
| 7. Start one server. | `curl -fsS http://127.0.0.1:7433/readyz` |
| 8. Use the dashboard that ships with this server, and reload open pages. | the page loads without a version warning |
| 9. NovaSeal log on Postgres: open it once as the owner of its tables, which adds the triggers that refuse changes. | `nova seal log verify` prints no trigger warning |

### After (from v0.122.0)

| What is different | Check |
|---|---|
| `nova server` over TLS on a real host name tells browsers to use HTTPS only, for one year. Do not go back to plain HTTP on that name. | `curl -sI https://<name>/livez \| grep -i strict-transport` |
| `nova capsule delete` and `nova retention apply` exit 4 when another configured store may still hold the data. The capsule itself is deleted. A `crypto-shred` of `nova retention apply` that destroys a key is reported the same way, **once**: by that run, or by the next run when that one could not record it. Its capsule stays; later runs record `already_shredded`, name no store and do not exit 4 for it, so keep the first record. A shred already on record before the upgrade is not reported again (experimental). For a purge, set `NOVAFABRIC_METADATA_TENANT_ID` to also clear that tenant's rows in a Postgres metadata store. Set `NOVAFABRIC_PURGE_SHARED_LINEAGE=1` to also remove the run's lineage from the databases in `NOVAFABRIC_POSTGRES_DSN` and `NOVA_DSN` and from the graph at `NOVA_JANUSGRAPH_URL`, but not where you delete a staging copy of a production run. A `NOVA_KG_PATH` or `NOVA_KUZU_PATH` that names a file which is not on this host, such as an unmounted or never built one, counts too, and so does lineage of the run in the Postgres metadata database that neither `NOVAFABRIC_POSTGRES_DSN` nor `NOVA_DSN` names (experimental). | the output lists the stores as `not_erased` |
| `nova retention apply` exits 1 when any action failed, and the longest retention of any registry now applies to every delete. It also exits 1 for an item with both a purge and a crypto-shred binding due (nothing is done to it), for a destroyed key that could not be recorded, and for an unfinished delete. `nova capsule delete --force` skips the retention window only: holds, WORM locks, seals and `deletion_mode: prohibited` still refuse. | `nova retention plan -r <registry>` |
| `nova backup create` writes the set file with mode `0600`, whatever the umask. A job that reads sets as another user needs access granted to it. | `ls -l <set>` |
| `nova replay`, `diff` and `diagnose` refuse a record file of more than 1,000,000 records. Set `NOVAFABRIC_MAX_STREAM_RECORDS` to read a longer one. | `wc -l <capsule>/*.jsonl` |
| An active legal hold on **any** registry now stops the purge of `nova retention apply` for every registry. v0.122.0 looked only at the registry it was given and deleted the other runs. | `nova retention plan -r <registry>` shows `legal_hold_active` |
| A WORM lock or an active legal hold in **any** registry now stops the `crypto-shred` of `nova retention apply`. v0.122.0 read only the locks of the registry it was given and could destroy the key of a capsule locked in another one. | `nova retention plan -r <registry>` shows `worm_hold` or `legal_hold_active` |
| Runs ended by a signal or a deadline have `status: aborted`, not `failure`. Change alerts and queries that count failures. | `grep '^status:' <capsule>/capsule.yaml` |
| Spool forwarder: exit 3 means events are left in the spool, exit 4 means another forwarder holds it. | `echo $?` after a drain |
| A spool stops accepting events at `NOVAFABRIC_SPOOL_MAX_MB` (default 256, minimum 16). | `du -sm <spool>` |
| `nova server` answers 413 for a capsule over 100,000 calls, 60 MB or a 4 MB manifest. Limits: `NOVA_SERVE_MAX_DIFF_CALLS`, `_BYTES`, `_MANIFEST_BYTES`. | search client logs for `capsule_file_too_large` |
| Lists on `nova server` stop at 10,000 rows and say so; SCIM lists return at most 200 per page. | page through long lists |
| `/api/reports/release-comparison` answers 404 for a version without eval results, not an empty table. Results recorded before this release carry no version, so they do not count. | run your evals again, then `curl -i` the report |
| Exporting a run again gives a new `bundle_id`; the earlier one answers 404. | use the id of the last export |
| Step-up, when on, also covers workspace members, API keys and service accounts. The API key of a disabled `svc:` account is refused. | issue a test key |
| `mocked` server replay needs `bwrap`, which the published image does not have. Of the server's environment the command gets only the program and library paths, the locale and the time zone. Of the host's files it can read only the server's Python installation, system programs and libraries, and the job's own directories. A refused job ends as `failed`. | `bwrap --version` on the server |
| With `api_keys.enforce_workspace_binding` on (experimental), a workspace-bound key is refused with 403 on stored data (capsules, assets, lineage, evidence, seals, replays and registration suggestions: reading and changing them), on `/metrics` and on organization-wide administration. It can still upload capsules, read its own usage, manage the API keys and webhooks of its workspace and read that workspace. Give other jobs an unbound key. | `curl -H "Authorization: Bearer <key>" http://<host>:7433/metrics` |
| A dashboard on another origin needs `NOVAFABRIC_SERVE_DEV_CORS=1` on the `nova serve` it connects to. | open it |
| `nova verify` exits 2 for an option it would not read and 1 for an unfinished capture. | run your verify scripts once |
| CI gates that can now fail: `nova assure --strict` (needs a seal and a `ca_bundle`), `nova diff --assert-no-regressions`, `nova eval` over nothing, `nova replay` of a run with unrecorded model calls (`--permissive` allows them), `nova capture --require-asset-status` without `--asset`. | run each gate once on a known good run |
| Below capture level `forensic`, A2A content and the error messages of failed runs are not kept. | `NOVA_CAPTURE_LEVEL=forensic` keeps them |
| A capture that was killed can hold secrets that were not masked. Recover it before you share or copy the store. For a run started by v0.122.0 add `--legacy`, once nothing writes to it any more. The capsule stays incomplete: evidence export, verify and replay still refuse it. | `nova doctor --recover --legacy` lists each run; the refusal of an export names the command for that run |
| Ansible with nginx: the access log has no query string and no Referer. Adapt log parsers. | `tail` the access log |
| Helm: the application pod has a new label, `novafabric.ai/component: app`. | `kubectl get pods -l novafabric.ai/component=app` |
| Slurm: `prolog.sh` and `epilog.sh` read `/etc/novafabric/env`, which every user of the node can read. Keep secrets out of it. | `ls -l /etc/novafabric/env` |
| `nova replay --require-faithful` exits 4 when the workload ran a tool for which the capsule holds no result; v0.122.0 called such a replay `faithful`. Record the tool with `record.tool` or `wrap_tools` and capture again with `NOVA_CAPTURE_LEVEL=forensic`, or stop before it runs with `--refuse-undeclared`. | the output names the tool as `[LIVE]` or `[LIVE?]` |
| A run with a record line that is not valid JSON is no longer called complete. Its safety case is contested, its EU AI Act, NIS2, GDPR and NIST AI RMF reports say `partial`, and `event_counts` of `nova evidence completeness` leaves the line out. `nova validate` still exits 0. | `nova validate <capsule>` names the file and the lines |
| The OTLP import reads the Langfuse SDK's own spans, which it skipped before. New imports can show more model and tool calls, tokens and cost than earlier ones of the same program. | import one trace and compare its call counts |
| MCP tool calls carry the server's name in more cases (MCP 2026-07-28, `mcp` 2.x). Change filters that look for `mcp://unknown`. | `grep -o '"tool_provider": *"[^"]*"' <capsule>/tool-calls.jsonl` |
| The first query with a time window on a shared `nova serve` is slower, because it checks every manifest once. A run whose `capsule.yaml` is not valid is now listed whatever its date. | `unusable_capsules` in the answer; `nova validate` on each |
| If you ever ran `nova restore --force` with an earlier release over a home whose `capsules` or `runs` was a link: the legal holds and WORM locks kept beside the link target stopped applying, without a warning. Place the holds again, and add the locks as in [WORM locks beside a linked capsule store](backup-restore.md#worm-locks-beside-a-linked-capsule-store). | `ls <old link target>/../registries/*/` lists the files; `nova retention plan --registry <r>` shows the holds that apply |
| Redaction knows more secret formats. Make support bundles again before you share them. | `nova support-bundle` |
| Redaction does not change capsules that exist. An AWS secret key in XML, Markdown or after `=>`, or a private key inside a binary file, can still be in them. Look before you share them, and replace a key you find. `nova scan-secrets` only reads the findings of the capture, so it does not show these. | `grep -raliE 'secret_?access_?key\|PRIVATE KEY-----' <capsule store>` lists files to look at |
| Credentials in URLs were kept in more places than now: in `network_events.jsonl` of old capsules, in access logs, and in SIEM exports. Look before you pass them on, and replace a credential you find. | `grep -rliE '[?&;][^"=]*(password\|token\|secret\|sig\|key)[^"=]*=' <capsule store> <log folder>` lists files to look at; a masked value is listed too |
| A saved copy of the offline browser verifier from an earlier release can answer PASSED for a bundle that `nova verify` fails. Replace the copy, and check again the bundles you accepted with it. | `nova verify <bundle>.zip` |
| A Caddy site copied from our example compressed API answers. Limit `encode` as the example of this release does. | `grep -n encode <your Caddyfile>` |
| Two organizations that use the same workspace slug: only administrators and auditors still see its usage. Give the workspaces distinct slugs. | `GET /v0/usage` as a member shows the rows |
| `nova capture --require-replayable` exits 4 when a model call went to a host that is not in your URL registry. v0.122.0 did not notice the call. Add the host to the registry. | `grep -l '"model-calls.jsonl"' <capsule store>/*/capture-health.json` lists new captures with a call that was not recorded |
| `.novafabric/masking.yaml` now also applies to replays, `nova experiment run` and `novacap`. A masker that cannot be loaded stops them (exit 2); a masked output is not compared and not scored. Framework adapters, `@agent` and the OTLP import still run no masker. | `ls .novafabric/masking.yaml` in each project |
| A masking step that failed left files with only the built-in rules applied (v0.59.0 to v0.122.0). Look at those captures before you share them. | `grep -l novafabric.masking.pipeline <capsule store>/*/redaction-proof.json`, and `masking pipeline failed` in the capture logs |
| Commands no longer create a path you name, and exit 2 when it is missing: `nova policy list --bundle`, `experiment list`, `view list`, `insights`, `drift collect`, `suggest-register`, `export-model-independence`, `server api-key list`, `server list-scim-events`, `server usage export` and `reconcile`. Create the path first. | run them once with the options of your scripts |
| More values are refused: `nan` or infinity for a decimal option, an empty `--masker`, `--host`, `--home` or `--output-dir`, a proxy `--span-id` that is not 16 hex characters, an API key overlap over 100 years, and a `nova doctor` option without its check. | exit 2 with the reason; `nova server start` only warns about the overlap |
| `nova doctor --recover` and `--check-tokens` exit 1 for something they cannot read, and `nova init` exits 1 for a key pair that does not work. Before, all three could report that all was well. | run each once and look at `echo $?` |
| On a shared `nova serve`, `/api/query` and dashboard widgets answer 422 over 10,000 runs or 200,000 model calls and scores, not a total over part of them. `/api/holds` and `/v0/usage` answer 413 over [their limits](server-admin-guide.md). | `ls <capsule store> \| wc -l`; narrow the query, for example by time |
| Below capture level `forensic`, `network_events.jsonl` (experimental) keeps the URL without its query. | `grep -rn network_events <your scripts>` |
| DuckDB cost report (experimental): after you set `NOVA_COLLECTOR_TENANT`, calls stored by v0.122.0 stay under the tenant `default` and are not in the total. | `aggregate.notes.default_tenant_calls` in `GET /api/cost/report` |
| `nova unregister` refuses a version that a protected label (experimental) points at, also with `--force`. Move the label first, with `nova label propose-move` and `approve-move`. | `nova label status <asset>` |
| Maker-checker (experimental): `nova seal verify` exits 6 when one key signed both the proposal and the approval. A stored policy is refused when its key ids are one string, its `approval_threshold` is not 1 or it has an unknown key, and a bypass needs a numeric `bypass_valid_duration_hours`. | `nova seal verify <capsule>` on a capsule you approved before |
| `nova assure-case` and `nova assure-coverage` (experimental) exit 2 for a misspelt document key such as `defeater`. `nova diagnose` (experimental) answers `INCONCLUSIVE` in more cases, for example when a model call was refused. | run your documents and scripts once |
| Stored evidence that was accepted before can be refused: a bundle that lists more than 20,000 attestations or one path twice; an object store commit without its hash link (a writer older than 0.64 could leave one); a ledger key rotation line without `prior_sha256`, which only the Python library could write. | `nova verify <bundle>.zip`; `Hash-chain link missing` in the error; `nova ledger verify --root-pubkey <key>` exits 3 |
| Python and HTTP callers: `started_at` of an event must be an RFC 3339 time with a zone, and `POST /api/assets/{name}/rollback` answers 422 for a body field it does not know. | your tests; search client logs for 422 |
| A new capsule leaves out a binary file that holds such a key. Do not rely on finding that file in `outputs/`. | `redaction-proof.json` lists it with the strategy `drop` |
| A mocked replay with a gap in its network observation reads `not_compared`, not `faithful`. A script that treats every verdict but `diverged` as a pass must check for `faithful`. | `fidelity.verdict` in `replay_result.yaml` |
| `nova capture` now masks a secret inside a JSON argument, for example `agent '{"password": "…"}'`, so `nova replay` in mocked mode **refuses the new capsule** (exit 1, `argv_redacted`), and `--permissive` does not help. It goes by the name of the key, so a JSON schema such as `{"password":{"type":"string"}}` is masked too. Capsules captured by v0.122.0 still replay, and still hold the secret in clear text. For a CI replay gate, capture again with the JSON in a file, or in an environment variable that you also set for the replay. | `nova capture` prints `strict mocked replay would refuse`; `grep -lE '"(password\|token\|api_key)"' <capsule store>/*/capsule.yaml` lists old capsules to look at |
| `nova replay --hermetic` works on a private copy of the directory and discards what the command writes. To keep the outputs, run it without `--hermetic`. | `working_directory_mode` in the result |
| More commands exit non-zero on a missing, empty or damaged input, where they printed a traceback or an empty result and could exit 0. `nova serve` and `nova server start` exit 3 when the port is in use, and an option that takes a path refuses a URL (exit 2). | run your scripts once and look at the exit codes |
| `nova asset diff` exits 2 for an unregistered ref, no longer 1. `1` means only that the specs differ. | `nova asset diff <name@version> <missing ref>; echo $?` |
| A typed path (`./<id>` or `<id>/`) is never taken for a run id, and `nova ingest-capsule ./<path>` is relative to the working directory. | give the run id alone |
| `nova experiment run` exits 2 when no item was scored, or when any item errored without `--baseline`; `compare` exits 3 when an item of the baseline has no score. | run one experiment |
| `nova experiment compare` and `nova experiment run --baseline` exit 2 when an item has more than one effective score for the metric, for example one score corrected twice. v0.122.0 compared them all the same and could exit 0. Another correction does not help, because each one replaces a single score: run the experiment again. | the message names the item and its `scores.jsonl` |
| `nova eval compare` exits 2 for two results of the same suite whose `suite_version` or `oci_digest` differ. v0.122.0 compared them. Run the baseline again with the suite build you use now. | `nova eval compare <baseline.json> <candidate.json>; echo $?` |
| `nova eval import-inspect` exits 2 and writes nothing when the capsule already holds an Inspect import. Import each log into its own capsule. | `ls <capsule>/extensions/org.inspect/` shows an earlier import |
| An agent is promoted only when the latest result of **every** eval suite passed. | `nova eval agent <name@version>` |
| `--runner kubernetes` and `--runner lsf` return the exit code of the workload, not 1. A submission that times out is recorded as `timeout` (exit 124). | run one job that exits 3 |
| `--runner kubernetes` (experimental): a workload that was killed or whose pod was evicted can be recorded as `aborted` (`KilledBySignal`), not `failure`. When the Job failed and no pod says how, the capsule says `aborted` with `OutcomeUnknown`, and exit code 1 is a placeholder ([cases](../operator-guide.md#34-kubernetes-kubernetesrunner)). | scripts and policies that read `status` or `error.type` of these capsules |
| `nova import` reports a member with a broken seal, or without `capsule.yaml`, as `failed` (exit 6). Export it again from an unaltered copy. | `nova import --dry-run` gives the same exit code |
| `nova seal log verify` fails when entries are missing from the end of the log, `nova ledger verify` exits 9 for a wrong local anchor, and a ledger whose key was rotated accepts only the current key. | run both once on stored evidence |
| `nova api-proxy` and `nova mcp-proxy` answer 411 to a chunked request body. | the client sends `Content-Length` |
| `POST /api/evidence/{run_id}` with a `key_path` needs an `admin` token. | leave `key_path` out to use the default key |
| `nova serve` answers 503 with `Retry-After` while it indexes a shared store, and `nova server` answers 507 or 503 to an upload it cannot store. An unsupported SCIM filter is a 400. | clients retry a 503 |
| `/readyz` has two new checks, `disk_space` and `storage_writable`. They read `degraded` with status 200. | alert on `nova_readyz_check_status` too |
| An MCP call answered `input_required`, or with a task handle, is recorded as `error`, not `success`. | filter on `error.type` (`McpInputRequired`, `McpTaskCreated`) |
| Exported texts changed: the AI-BOM follows CycloneDX 1.7 (`modelCard.considerations`, `externalReferences` for `--citations`), and the Annex IV export has new titles for its elements 10 to 15 (NovaFabric's own, beyond the nine points of the law). | read `element_id`, not `element_title` |
| Go callers: numbers in `CloudEventsExtensions` decode as `json.Number`, and CloudEvents readers accept version 1.0 only. | your build and tests |

Then run the general checks in [§8](#8-post-upgrade-verification).

### Going back (from v0.122.0)

`nova db upgrade` of v0.122.0 stops on the migrated database (`Can't locate revision identified by 'v006'`, or `'v002'`
on SQLite). The image, the chart and the systemd unit run it first, so they do not start. A local SQLite installation that
does not run `nova db upgrade` needs only steps 1 and 2, then `pip install 'novafabric==0.122.0'`: v0.122.0 captures,
lists and verifies on the upgraded home.

| Do this | Check |
|---|---|
| 1. Drain the spools with the **new** forwarder; the old one leaves `*.jsonl.staged` files. | `novafabric-spool-forwarder --spool <dir> --drain-until-empty` exits 0 |
| 2. Finish interrupted deletes with the new release; v0.122.0 does not know this folder. | `ls <capsule store>/.novafabric/deleting` is empty or absent |
| 3. Stop every server, then follow [Back to v0.122.0](#back-to-v01220-from-metadatastore-v006): restore the backup, or undo the one migration by hand. That section also explains a false `Restore FAILED` of v0.122.0. | `nova db upgrade` of v0.122.0 exits 0 |
| 4. Keep HTTPS on names that used it (see After). | `curl -I https://<name>/livez` |

v0.122.0 reads the capsules written by this release, with three exceptions; keep this release installed for them:

- Its `nova validate` rejects the capsule of a requeued Slurm job (`'restart_count' was unexpected`). The capsule is not
  damaged.
- It cannot read a `scores.jsonl` that holds feedback imported from MLflow (`external_ref`: `Extra inputs are not
  permitted`).
- Its `nova replay` refuses a generic HTTP model call (experimental) whose URL query held a credential
  (`wire_request_mismatch`). `grep -lE '"v": ?2' <capsule store>/*/model-calls.jsonl` lists the capsules to look at.

v0.122.0 also verifies an Evidence Bundle from `nova evidence export-selection` without saying that it holds only some of
the runs. Tell a reviewer who uses it to read the bundle's `README.md`. The extra ClickHouse table and column do no harm.

The extra column `manifest_stamp` in the `runs_cache` table of `registry.db` does no harm either: v0.122.0 lists it as one
more field of a run in `GET /api/runs` and clears it when it indexes the store. The next start of this release then reads
every manifest once.

---

## 1. The compatibility contract: expand-contract, N/N+1

**Status: contract — accepted
[ADR-0180](../decisions.md)
(D4); enforced as release gate §0 in
[`docs/release-process.md`](../release-process.md).**

Every Alembic migration shipped in a release MUST be backward-compatible for
**one minor version** (the N/N+1 window): code at version N must run
correctly against the schema after version N+1's migrations have been
applied.

- **Expand first** — additive changes only: new nullable/defaulted columns,
  new tables, new indexes.
- **Contract later** — destructive changes (drops, renames, tightened
  constraints) only after one full minor cycle in which no supported code
  version reads the old shape.
- **Violations are release blockers** — a migration that breaks the N/N+1
  window does not ship.

What this buys you as an operator:

1. The standard upgrade (§3) is safe, with a bounded write-unavailability window. A
   migration that the previous release cannot write through is an exception and is named
   in §4c and §6; MetadataStore `v006` is one.
2. **Rolling the code back one minor version without rolling back the schema
   is safe only if the release added no migration, on the registry track or on
   the MetadataStore track.** The previous minor does not know a new revision:
   `nova server` refuses to start on a registry one (§4a), and `nova db upgrade`,
   which the Docker entrypoint, the Helm init container and the systemd unit run
   before the server, stops on either. §7 has the ways back.
3. Skipping minors (N → N+3 in one hop) is **outside** the stated window.
   It usually works because contraction is rare, but the contract only
   covers N/N+1 — for multi-minor jumps, step through minors or lean on the
   backup.

---

## 2. Standard upgrade — local mode (SQLite)

**Status: works today.**

```bash
# 1. Back up first (see backup-restore.md)
nova backup create -o pre-upgrade.tar.gz       # experimental, ADR-0181
# (or the tar/.backup procedure in backup-restore.md §1.1)

# 2. Stop anything writing: nova serve, nova server, running captures

# 3. Upgrade the package
pip install -U novafabric          # add extras you use: 'novafabric[serve]' etc.
# uv:  uv pip install -U novafabric

# 4. Health check — reports schema version and migration state
nova doctor --check-storage
```

A bare `nova doctor` (no `--check-*` flag) checks nothing: it prints a hint
listing the flags and exits 0.

SQLite schema migrations for the registry/metadata tables run on the SQLite
Alembic track (§4). `nova doctor --check-storage` reports the backend name,
Alembic schema version, migration status, and per-table row counts — if it
reports pending migrations, run
`nova db upgrade --track registry --backend sqlite` (see §4 for why the
`--track` matters). The server also refuses to start on a skewed schema —
see §4a.

---

## 3. Standard upgrade — server mode (Postgres)

**Status: experimental** (server mode itself is experimental).

The supported topology is a **single writer** (ADR-0180), so the sequence is
strictly: back up → stop the writer → upgrade the package → migrate the schema → start the
new writer.

Stop the server **before** `pip install -U` in the same environment. A running server loads
some modules only when it first needs them, so after the files change it mixes the two
releases: in a rehearsal from v0.122.0, a replay on the still running server failed with an
`ImportError`. To keep the old server up while you migrate, install the new release in a
second environment (or image) and run the migrations from there. That is safe only for a
release whose migrations the old writer can use: v0.122.0 cannot store signatures once
MetadataStore `v006` is applied (§4c), so stop it first.

```bash
# 1. Back up the database and the server's home (see backup-restore.md §1.2)
export NOVAFABRIC_POSTGRES_DSN="$NOVA_DSN"   # what nova db upgrade / nova server read
# `nova backup create` keeps the password out of pg_dump's argv (PGPASSWORD);
# a raw `pg_dump --dbname="$NOVA_DSN"` would show it to every local user in `ps`.
nova backup create --profile pg -o pre-upgrade.tar.gz   # reads NOVA_DSN

# 2. Stop the server process

# 3. Upgrade the package on the server host
pip install -U 'novafabric[server]'

# 4. Apply migrations.
# Note --track registry: this migrates the registry/server DB the server
# opens — a bare `nova db upgrade` migrates the separate MetadataStore tier
# instead (ADR-0211 D5):
nova db upgrade --track registry --backend postgres    # experimental
# From a source checkout only (the ini is not in the wheel), the raw form is
#   alembic -c alembic-postgres.ini upgrade head
# When NOVAFABRIC_METADATA_DSN names the same database (the Helm chart and
# the compose stack), also migrate the MetadataStore track; each track keeps
# its own version table. On a database an earlier build stamped, run this one
# BEFORE the registry track (§4b):
#   nova db upgrade --backend postgres

# 5. Start the new server.
#    Never run two writers at once (ADR-0180 fencing invariant).
nova server start --backend postgres

# 6. Verify
nova doctor --check-storage --backend postgres --postgres-dsn "$NOVA_DSN"
```

Kubernetes/Helm installs apply migrations via an init container on rollout
([Server Deployment Guide — Scenario 5](server-deployment.md)); keep
`replicaCount: 1`.

---

## 4. Alembic dual-track migrations

**Status: works today** (`--track` selector: **experimental**, ADR-0211).

NovaFabric maintains **two separate Alembic universes** — and they migrate
**different databases** (ADR-0211 fixed a doc trap here):

| Track (`nova db upgrade --track …`) | Database | Env vars | Version scripts |
|---|---|---|---|
| `registry` | registry/server DB (`~/.novafabric/registry.db` / `NOVAFABRIC_POSTGRES_DSN`) — the DB the server lifespan opens and `nova backup create --profile pg` dumps | `NOVAFABRIC_HOME`, `NOVAFABRIC_POSTGRES_DSN` | `alembic/{sqlite,postgres}/versions/` (packaged into wheels as `novafabric/migrations/registry/`) |
| `metadata` (default) | MetadataStore tier (`metadata.db` / `NOVAFABRIC_METADATA_DSN`) | `NOVAFABRIC_METADATA_DB_PATH`, `NOVAFABRIC_METADATA_DSN` (not `NOVAFABRIC_DB_PATH`, which names the registry DB) | `novafabric/metadata_store/migrations/` |

Each track keeps its stamp in its own version table: the registry track in
`alembic_version`, the MetadataStore track in `alembic_version_metadata` (§4b).

Each registry backend also keeps its raw invocation:
`alembic upgrade head` (SQLite, `alembic.ini`) or
`alembic -c alembic-postgres.ini upgrade head` (Postgres) from a source
checkout. From an installed package, use
`nova db upgrade --track registry --backend sqlite|postgres` — the migration
trees ship inside the wheel since ADR-0211 D2.

**After a Postgres restore or a server-mode upgrade, the command you want is
`nova db upgrade --track registry --backend postgres`.** A bare
`nova db upgrade` migrates the MetadataStore tier — a different database than
the one the server serves. Check state before and after with
`nova doctor --check-storage`.

---

## 4a. Startup schema-skew guard (experimental, ADR-0211)

The `nova server` lifespan compares the database's Alembic stamp against the
installed build's migration head **before** touching the database, for both
backends:

- **behind** (new code, old schema) → the server **refuses to start** with
  `E-SKEW-BEHIND`, naming both revisions and the fix:
  `nova db upgrade --track registry --backend <backend>`.
- **ahead/foreign** (old code, newer schema) → refuses with `E-SKEW-AHEAD`:
  upgrade the `novafabric` package; do **not** downgrade the schema.
- **unstamped** (bootstrapped by `init_schema()`, no Alembic stamp — every
  pre-ADR-0211 deployment) → starts, and logs it: as information for SQLite,
  which a normal start leaves unstamped, and as a warning for Postgres — except an
  unstamped **Postgres** database with no application tables at all, which
  refuses to start with `E-SKEW-EMPTY` (same `NOVAFABRIC_ALLOW_SCHEMA_SKEW`
  override); its fix is `nova db upgrade --track registry --backend postgres`
  (a bare `nova db upgrade --backend postgres` migrates the MetadataStore track,
  not the database the guard checks). `nova db upgrade --revision <id>` stops at
  a given revision when you must hold a gated migration back. The same command
  stamps a populated unstamped database on either backend: tables that already
  exist (from `init_schema()`, `nova migrate-to-postgres` or the Postgres lineage
  store) are kept with their rows.
- **unknown** (head unresolvable / DB unreadable) → starts with a warning —
  never a fake `ok`, never a refusal based on ignorance.

**Escape hatch:** `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1` (also `true`/`yes`)
downgrades both refusals to a single structured warning and starts anyway —
the documented break-glass for emergency read-mostly access and support.
Unsupported for normal operation; unset it after the incident.

`/readyz`'s `migrations` check uses the same comparator and now returns real
`ok`/`fail` for Postgres as well (previously hardcoded `unknown`).

**Each track keeps its own version table** (works today, new in v0.110.0). The
registry track keeps its stamp in `alembic_version`, the table the guard above
reads. The MetadataStore track keeps its stamp in `alembic_version_metadata`. Both
tracks can therefore migrate the same Postgres database, in either order, without
overwriting each other's stamp. In server mode the Helm chart's init container and
the Docker entrypoint run both tracks: first
`nova db upgrade --backend postgres --revision head` (MetadataStore track), then
`nova db upgrade --track registry --backend postgres` (registry track; `dbRevision` /
`NOVA_DB_REVISION` pin this one). §4b describes the one-time stamp move that makes
this work on databases an earlier build stamped.

Earlier builds kept both stamps in `alembic_version`. When `NOVAFABRIC_METADATA_DSN`
and `NOVAFABRIC_POSTGRES_DSN` named the same database, the chart's and the
entrypoint's MetadataStore migration stamped it `v005`, a revision the registry
track does not know, and `nova server start` refused with `SchemaSkewError` /
`E-SKEW-AHEAD`. Later builds avoided that by running only the registry track in
server mode, so the server created the MetadataStore tables itself (§4c).

---

## 4b. The MetadataStore version table and the one-time stamp move

**Status: works today (new in v0.110.0).** Tested on SQLite and on Postgres 16:
`tests/metadata_store/test_metadata_version_table.py` and
`tests/metadata_store/test_metadata_version_table_postgres.py`.

Before it migrates, the MetadataStore track looks at both version tables in one
transaction:

| `alembic_version` holds | `alembic_version_metadata` holds | What the MetadataStore track does |
|---|---|---|
| no MetadataStore revision (absent, empty, or a registry revision such as `p0003`) | nothing | Nothing to move. Migrates from its base and stamps `alembic_version_metadata`. A registry stamp is left alone. |
| exactly one row, a MetadataStore revision (`v001`…`v006`) | nothing | **Moves the stamp:** copies it into `alembic_version_metadata` and deletes it from `alembic_version` in the same transaction, then migrates from there. `alembic_version` is left empty, not dropped. |
| no MetadataStore revision | a stamp | Already moved: nothing to do. |
| a MetadataStore revision | a stamp | **Refuses** with `Refusing to migrate: both alembic_version (…) and alembic_version_metadata (…) hold a MetadataStore stamp`. Nothing is changed. |
| a MetadataStore revision next to other rows | nothing | **Refuses** with `… expected exactly one`. Nothing is changed. |

A move prints one line at WARNING to stderr, so it shows in the init-container
log: `moved the MetadataStore stamp v005 from alembic_version to
alembic_version_metadata (one-time)`. Concurrent runs (two init containers
started together) wait for each other: on Postgres a transaction-scoped advisory
lock covers the move and the migrations; on SQLite the move takes the write lock
first (`BEGIN IMMEDIATE`). The second run then finds the stamp already moved.

A refusal fails `nova db upgrade` (and the chart's init container, whose script
runs under `set -e`, so the registry track and the server never start on it). It
never guesses which stamp describes the tables. Inspect both tables with `psql`:

```sql
SELECT version_num FROM alembic_version;
SELECT version_num FROM alembic_version_metadata;
SELECT table_name FROM information_schema.tables
 WHERE table_schema = 'public'
   AND table_name IN ('schema_version', 'assets', 'eval_results',
                      'lineage_nodes', 'lineage_edges', 'approvals');
```

The third query lists the tables the registry track creates
(`alembic/postgres/versions/`). Keep exactly one MetadataStore stamp (the one that
matches the tables you have, after a `pg_dump` of the database), then run the
migration again. If you cannot tell which one is right, stop, keep the dump, and
open an issue.

**Databases an earlier chart or entrypoint stamped `v005`.** These now recover on
upgrade. The init container's first step moves `v005` to
`alembic_version_metadata`, which leaves `alembic_version` empty; its second step
runs the registry track from its base, creates the six registry tables and stamps
the registry head, and the server starts. One state still stops the init
container: if the third query above lists any registry table (for example
`lineage_*`, created by a server started with `NOVAFABRIC_ALLOW_SCHEMA_SKEW=1`), the
registry track's first migration fails on the existing table and rolls back. No
data is changed. Keep the dump and open an issue: stamping the registry head over
tables of unknown shape, or dropping them, could lose lineage data.

**Rolling back to a build without the per-track table.** An older build looks for
the MetadataStore stamp in `alembic_version` only.

- **Server mode with the Helm chart, back to the build just before this
  change:** no SQL is needed. That build's init container runs only the registry
  track, which reads `alembic_version` as before. It ignores
  `alembic_version_metadata`, and the next upgrade finds the stamp already moved.
- **The Docker image, in any `NOVA_MODE` (the Compose stacks):** its entrypoint
  runs the MetadataStore track (`nova db upgrade --backend postgres`) before it
  branches on the mode, v0.109.0 included. So a v0.109.0 container on a database
  v0.110.0 migrated replays the MetadataStore migrations and exits ("relation
  `runs_y2024q1` already exists", checked for the Compose dashboard). Restore the
  pre-upgrade backup (the release bundle README's "Roll back" commands) or move
  the stamp back as below, if `alembic_version` is empty.
- **A database only the MetadataStore track uses** (dashboard mode, or a separate
  `NOVAFABRIC_METADATA_DSN` database), when the older build will run
  `nova db upgrade` against it: move the stamp back first. Without that, the older
  build finds no stamp and re-runs the MetadataStore migrations from `v001` over the
  existing tables. Run this only when `SELECT count(*) FROM alembic_version;`
  returns 0 or the table does not exist; otherwise the database is shared with the
  registry track, and the older build cannot migrate it at all. After a `pg_dump`:

  ```sql
  BEGIN;
  CREATE TABLE IF NOT EXISTS alembic_version (
      version_num VARCHAR(32) NOT NULL,
      CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)
  );
  INSERT INTO alembic_version (version_num)
      SELECT version_num FROM alembic_version_metadata;
  DROP TABLE alembic_version_metadata;
  COMMIT;
  ```

  Upgrading again later moves the stamp forward once more.

## 4c. MetadataStore tables in server mode

**Status: works today (new in v0.110.0).** The init container now migrates the
MetadataStore track (§4), so its tables exist before the server starts:
`runs` partitioned by quarter (`v002`, re-keyed by `v004`), `capsules`,
`signatures` (re-keyed by `v006`), `retention_policies`, the `v003` knowledge-graph
tables, row-level security with the `tenant_isolation` policy, and the `novafabric_app` /
`novafabric_migrator` roles. The server still calls
`PostgresMetadataStore.bootstrap()` (`server/deps.py`) on first use; on a migrated
database its `CREATE … IF NOT EXISTS` statements change nothing. Bootstrap and the migrations
of both tracks take one advisory lock per database, so replicas started together wait for each
other.

- **Privileges.** Migration `v001` creates the two roles if they are absent. Roles
  belong to the whole server, so two databases may be migrated for the first time
  together: the second uses the roles the first one created. Creating them
  needs `CREATEROLE`, and under PostgreSQL's `CREATE ROLE` rules creating a role
  with `BYPASSRLS` also needs a creator that is superuser or has `BYPASSRLS`
  itself. A missing privilege now fails the init container at deploy time, as it
  did before the registry-only workaround, instead of surfacing at the first
  MetadataStore call. On managed Postgres without that privilege, have an
  administrator pre-create both roles
  (`CREATE ROLE novafabric_app NOLOGIN NOBYPASSRLS;`
  `CREATE ROLE novafabric_migrator NOLOGIN BYPASSRLS;`). The migration skips
  existing roles.
- **`v006`: one signature per tenant.** The key of `signatures` was
  `(run_id, signature_hash)`, so the signature of a second tenant that holds the same
  run was not stored. `v006` puts `tenant_id` in the key. It changes the key in place
  under a lock that blocks writers and copies no row. Signatures that were not stored
  before are not brought back. A local SQLite file gets the same key (`v002` of its own
  track) from `nova db upgrade`, or when the store next opens it. If a row has no
  `tenant_id`, which only the tables an older server bootstrapped allow, `v006` and the
  bootstrap stop, say how many there are, and change nothing: give each its tenant or delete
  it, as a superuser or a role with `BYPASSRLS`. **Old replicas:** once `v006` is applied, by
  `nova db upgrade` or by the first start of the new release, a replica still on v0.122.0
  cannot store signatures in this table (`InvalidColumnReference`), so stop the old replicas
  before you migrate. Its reads, its run records and the `/v0` routes keep working.
  This is an accepted exception to the rule that a migration works with the code of the
  previous minor version ([release process, §0](../release-process.md)): no command or route
  of v0.122.0 or of this release stores signatures through this table. The exception ends with
  the first release in which something does. From then on, a change of this key has to be split
  over two releases like any other.
- **`v004` keeps one row per run and tenant.** If a run is stored under more than one start
  time, only the earliest row is kept. The migration logs how many rows it drops and at most
  20 run ids; it does not stop, because a race between two writers can store a run twice and
  the upgrade would then need manual SQL.
- **Downgrades that do not fit.** The downgrades of `v006` and `v004` go back to keys
  without the tenant. When rows of two tenants would then have the same key, the
  downgrade stops, Postgres names that key, and no row is changed. Decide what to do with
  those rows first. In earlier releases the `v004` downgrade silently kept only one of them.
- **Upgrading a database the server bootstrapped.** A server-mode database
  deployed by the registry-only chart or image has a registry stamp and the
  MetadataStore tables `bootstrap()` created: a non-partitioned `runs` table and no
  knowledge-graph tables, with no MetadataStore stamp. The first MetadataStore
  migration takes it over: `v001` keeps the existing tables, `v002` and `v004`
  rebuild `runs` as a partitioned table and copy its rows across, and `v003` adds
  the knowledge-graph tables. Tested with rows present
  (`test_a_server_bootstrapped_database_is_taken_over_without_losing_rows`). The
  copy reads every tenant's rows through forced row-level security, so the
  migrating role must be superuser or have `BYPASSRLS` (the bundled Postgres user
  is a superuser). With another role and rows present, `v002` fails with
  `unrecognized configuration parameter "app.current_tenant_id"` and the whole
  migration rolls back. Nothing is changed and the init container fails. Run
  that first migration once as a role with `BYPASSRLS`, or as an administrator.
  If such a role has `app.current_tenant_id` set for its session (a role or
  database default, `PGOPTIONS`, a session handed over by a pooler), the copy
  would see that one tenant's rows and the rebuild would drop the others, so
  `v002` and `v004` refuse before changing anything: `Refusing to rebuild runs:
  row-level security applies to the migrating role …`. Clear the setting and use
  a superuser or `BYPASSRLS` role.

---

## 5. One-time migrations you may need

### 5.1 SQLite → Postgres (`nova migrate-to-postgres`)

**Status: experimental.** One-time, **idempotent**: every row is written with
`INSERT … ON CONFLICT DO NOTHING`, so a re-run after a partial failure adds only
the missing rows. It is insert-only, not an upsert: a row already in Postgres
is never updated, so a re-run does not carry over SQLite rows that changed
after the first run. The source SQLite file is never modified or deleted.

```bash
nova migrate-to-postgres --dry-run                       # preview first
nova migrate-to-postgres \
  --source ~/.novafabric/registry.db \
  --target "$NOVA_DSN" \
  --log migration.jsonl
nova doctor --check-storage --backend postgres           # verify row counts
```

It copies five registry tables: `assets`, `eval_results`, `lineage_nodes`,
`lineage_edges` and `asset_status_history`. `runs_cache` (rebuilt from the
capsules) and the schema bookkeeping tables are skipped on purpose. Any other
source table that holds rows, such as label protections, approvals or
comments, has no Postgres counterpart in this migration: the command lists it
under `Tables not migrated` and exits `1`, on `--dry-run` too.

Migrate one registry into one Postgres database. A second registry numbers its
`asset_status_history` rows from 1 as well; those rows cannot land, and the run
says so and exits `1`.

Exit codes: `0` success; `1` a row-count mismatch after the write, a source row
that collided with a different row and is not in Postgres, or a
source table with rows this migration does not carry (above); `2` a
connection or driver error, a `--source` that is missing, is not a readable
database or holds no registry table, or no target DSN
(`--target` or `NOVAFABRIC_POSTGRES_DSN`) on a non-dry run. Full
walkthrough: [Server Deployment Guide](server-deployment.md). (A separate
`nova db migrate-to-postgres` subcommand covers the MetadataStore tables.)

### 5.2 Old capsules → current schema (`nova migrate-schema`)

**Status: works today.** Capsules written by very old versions (schema v0)
can be batch-upgraded in place — sets `schema_version`, renames
`event_log.jsonl`, adds `format_version`:

```bash
nova migrate-schema --dry-run  --capsule-dir ~/.novafabric/capsules/  # preview
nova migrate-schema --backup   --capsule-dir ~/.novafabric/capsules/  # keeps <file>.v0.bak
```

`--backup` preserves originals as `<file>.v0.bak`, which allows manual
rollback of this step. Note the capsule format overall is **experimental**
(not frozen until the v1.0 schema freeze) — newer minors read older capsules;
`migrate-schema` exists for the v0-era layout specifically.

### 5.3 Two capsule stores on one data volume

**Status: works today** (both modes are experimental). A data volume can hold capsules in
`/data/capsules` and in `/data/nova/capsules` (`$NOVAFABRIC_HOME/capsules`). A running container
uses one of them, and nothing moves or re-points the other for you:

- **Dashboard mode** always reads `/data/capsules`. Up to v0.122.0, a capture run inside the
  Compose container without `-o` went to `/data/nova/capsules`. At start, the container says so
  when it finds capsules there (`[nova] notice:` in its log).
- **Server mode** reads `NOVAFABRIC_CAPSULE_DIR`. The Compose files set it to `/data/capsules`. A
  plain `docker run` and the Helm chart do not set it in server mode, so the server uses
  `/data/nova/capsules`: when you switch such a deployment from dashboard to server mode, set
  `NOVAFABRIC_CAPSULE_DIR=/data/capsules` (Helm: `extraEnv`) so it keeps using the capsules
  recorded so far. If capsules sit in the store the server does not use, `nova server start` logs
  a warning naming both paths, and `nova doctor --check-server` reports it as the `capsule-store`
  check (WARN).

To have the capsules of `/data/nova/capsules` listed too, stop the container and move their
directories, each with everything in it, into `/data/capsules`. Do not overwrite a directory that is
already there.

### 5.4 A container started with `docker run`: home, audit log and keyring

**Status: works today.** Only for a plain `docker run`. The Compose files, the release bundle
and the Helm chart set these paths themselves, and nothing changes for them.

The image now keeps everything on the data volume. Images up to v0.122.0 used `/home/nova`,
which they did not create, so server mode did not start unless you mounted that directory or
set the paths yourself:

| What | Up to v0.122.0 | Now | Variable |
|---|---|---|---|
| Home (token, keys, capsules, legal holds) | `/home/nova/.novafabric` | `/data/nova` | `NOVAFABRIC_HOME` |
| Hash-chained audit log | `/home/nova/.local/share/novafabric/audit.jsonl` | `/data/nova/audit/audit.jsonl` | `NOVAFABRIC_AUDIT_LOG_PATH` |
| Trust keyring | `/home/nova/.config/novafabric/keyring` | `/data/nova/keyring` | `NOVAFABRIC_KEYRING_DIR` |

If you mounted the old location, the new image uses the new one and leaves yours alone: it
starts with a new token, new keys, no legal holds and a new audit log. At every start it
prints which path is in use and where the older one is; look for `[nova] notice:` in
`docker logs`. NovaFabric never moves, merges or deletes the older files. Choose one:

- **Keep the old location** (nothing to copy): start the new container with the same mount and

  ```
  -e NOVAFABRIC_HOME=/home/nova/.novafabric
  -e NOVAFABRIC_AUDIT_LOG_PATH=/home/nova/.local/share/novafabric/audit.jsonl
  -e NOVAFABRIC_KEYRING_DIR=/home/nova/.config/novafabric/keyring
  ```

- **Move to the data volume:** with the container stopped, copy the older files to the new
  paths, owned by uid 1000, before the new image first starts. Once the new image has written
  its own audit log, do not merge the two: each is a hash chain of its own. Keep the older
  file and verify it on its own.

---

## 6. Version-specific upgrade notes

**Dashboards from older releases** (v0.110.0 and v0.115.0, for example) can crash on the Home tab against a newer server: use the dashboard that ships with the server.

### v0.61 — breaking change to the local `nova server` auth default

**Status: shipped (experimental) —
[ADR-0184](../decisions.md);
see [`docs/releases/v0.61.0.md`](../releases/v0.61.0.md).**

With OIDC disabled, `nova server` now **requires a bearer token**:
auto-generated, printed at startup, stored at
`$NOVAFABRIC_HOME/.server-token` (mode 0600), pinnable via
`NOVAFABRIC_SERVER_TOKEN`. After upgrading:

- **Same-machine scripts** can read `~/.novafabric/.server-token`.
- **CI** should pin `NOVAFABRIC_SERVER_TOKEN`.
- The pre-v0.61 anonymous-admin behaviour needs the explicit
  `--insecure-no-auth` opt-out, and refuses non-loopback binds without
  `--i-know-this-is-public`.

Also in v0.61: a new optional dependency in the `[server]` extra
(`prometheus-client`, Apache-2.0). All other v0.61 changes are
additive/opt-in.

### v0.110.0 — Helm chart: the bundled Postgres has no default password

**Status: works today** (new in v0.110.0; the chart itself is
experimental).

The chart's bundled evaluation Postgres used to default to the password
`nova`. `postgres.auth.password` is now empty, and with `postgres.enabled: true`
`helm upgrade` refuses to render until you set it or name a Secret in
`postgres.auth.existingSecret`. **Set it to the password the database already
has** (`nova` if you never changed the old default):

```bash
helm upgrade nova deploy/helm/novafabric -f <your values file> \
  --set postgres.auth.password=nova --set upgradeAcknowledged=true
```

Charts up to 0.129.0 need `upgradeAcknowledged: true` on every `helm upgrade`, here or in your values
file. A later chart needs it only when the running Deployment is older than chart 0.102.0 or cannot
be read (`helm template --is-upgrade`, `helm upgrade --dry-run=client`). Without it the render stops with
`Refusing to upgrade`.

Do not pick a new password here. Postgres applies `POSTGRES_PASSWORD` only when
it first creates its data directory, so a new value changes the Secret but not
the database, and the NovaFabric pod can no longer log in. To move off `nova`,
change it inside Postgres first, then upgrade with the new value and restart
the pod; the steps are in the chart README
([Database password](../../deploy/helm/novafabric/README.md#database-password)).

The same upgrade pins the bundled Postgres image to 16.16 by digest. The old
`postgres:16-alpine` tag was not pinned, so an existing install may run an
older 16.x; moving within major version 16 needs no dump and restore. The
upgrade also runs that pod as the image's `postgres` user (uid 70) with no
capabilities (experimental). Installs with
`postgres.enabled: false` are not affected.

### v0.113.0 — NATS credentials and other breaking changes

Read the [release note](../releases/v0.113.0.md#behaviour-changes-and-upgrade-notes)
before upgrading. It adds no database migration.

**Compose (every profile).** `docker compose` stops until `NOVA_NATS_PASSWORD` is
set.

1. If you run the `prod` profile, back up the `nats-data` volume **before** you
   check out 0.113.0. The bundled nats-server 2.14.10 reads it in place and
   cannot go back.

   ```bash
   docker compose -f deploy/docker/docker-compose.yml --profile prod stop nats
   docker volume ls | grep nats-data     # full name, usually docker_nats-data
   docker run --rm -v docker_nats-data:/data:ro -v "$PWD":/backup alpine \
     tar czf /backup/nats-data.tar.gz -C /data .
   ```

2. Check out 0.113.0 and run `python3 scripts/compose_bootstrap.py`. On an
   existing `deploy/docker/.env` it adds only the missing secret.
3. Clients of the bundled NATS now connect as user `nova` with that password.

**HPC hub, spool forwarders and leaf nodes.** These steps are in
[`deploy/hpc/README.md`](../../deploy/hpc/README.md):

- **Hub** set up from the earlier `cluster-hub.conf.tmpl`: nats-server 2.14.10 or
  later (2.15.3 or later on the 2.15 line), a stream backup before the switch and
  a restore after it (the stream moves to another NATS account), a CA with hub
  and leaf certificates, and `NOVA_HUB_SERVER_NAME`,
  `NOVA_HUB_EVIDENCE_SUBJECT` and `NOVA_HUB_ADMIN_NKEY`. Steps: §2c.
- **Forwarders and leaf node configs** change together. Back up a node's own
  stream before replacing its leaf config. Steps: §2d and §2e.
- **Rollback:** §2f.

**Behaviour.** Evidence export, `--require-faithful` and `nova assure` gates,
server request limits and OTLP content capture also changed; see the release
note.

### Unreleased — the JanusGraph chart admits connections from its own namespace only

Applies to `deploy/helm/janusgraph`. Gremlin Server asks for no password, so the chart now installs a
NetworkPolicy, which takes effect only where the cluster's network plugin enforces it. **Before you upgrade**, if a client connects from another namespace, name it in
`networkPolicy.ingressFrom`, which replaces the default, so name the release namespace there too
([chart guide](../../deploy/helm/janusgraph/README.md#who-can-connect));
`networkPolicy.enabled=false` keeps the old behaviour.

### Unreleased — some adapter runs that read `success` are now `partial` or `failure`

Check scripts and dashboards that act on a capsule's `status`.

- **Google ADK:** a run whose events only write state, or that has no events, is `partial`
  (`partial_reason: no_final_response`), although nothing went wrong in it. So is a run you stop reading
  before it finishes, or one that ends without an answer.
- **OpenAI Agents:** a run that raised is `failure`.

The [adapter statuses](../cli-reference.md) say what each adapter counts.

### Unreleased — replay, checks and deployments that now answer differently

Check the rows that name something you use. Features marked experimental stay experimental.

| What is different | Check |
|---|---|
| **Replay no longer reaches a remote agent through the A2A SDK client, LangGraph `RemoteGraph` or a Bedrock `wrap_client` client.** Mocked replay refuses an A2A or Bedrock Agents Classic capsule (`CapsuleNotReplayable`), and intervention replay emits their streams without re-running, also for capsules written earlier. In a replayed program an A2A SDK client or a `RemoteGraph` raises `ReplayUnsupportedSurfaceError` on a call, and a Bedrock `wrap_client` client sends only known reads: every other call, memory writes, payments and model generation among them, raises it, also under `--permissive`. An A2A transport or HTTP client, the LangGraph SDK client and an unwrapped `boto3` client are not covered. | pipelines that replay these capsules, or a program that uses such a client |
| **`nova replay --mode exact` refuses a capsule that says calls may be missing**, or whose `capture-health.json` counts a lost call or cannot be read (blocker `calls_not_captured`), also through the MCP `replay_support` tool. | pipelines that expect such a run to be eligible |
| **A safety case marks a completeness claim `CONTESTED`** when the capsule says records may be missing. | scripts that require `SUPPORTED` |
| **The EU AI Act export counts `human_review_event` only for a decision NovaFabric recorded** in `human_approvals.jsonl`; the rest is listed in `unverified_event_types`. | compare with reports made by earlier versions |
| **`nova export-hipaa-proof`** (experimental) counts a redaction toward a Safe Harbor category only when its rule is named for one; credential redactions are counted in a note under `limitations`. | compare with earlier proofs |
| **`nova evidence sample-index` refuses a bundle whose signer is not on a configured evidence trust list.** | the trust list holds every signer you index |
| **An Evidence Bundle with a member name that is not a plain relative path no longer verifies.** NovaFabric does not write such names. | bundles other tools packed |
| **A keyring name whose key file belongs to another name is refused** (`a_at_b` and `a@b`). A key made before has no name record, so a name that contains `_at_` is refused until the record is written; the error names the file. | key names that differ only in that way, or contain `_at_` |
| **SCIM de-provisioning also matches `externalId`** (experimental): an OIDC token, API key or offline token whose subject is no stored `userName` is refused when every user with that `externalId` is deactivated or deleted. | your identity provider's `externalId` values; API keys owned by such a value |
| **A webhook URL that points at a cloud platform service address is refused**, also when the address is publicly routable. | configured webhook targets |
| **`nova server` runs at most 16 replays at once** (`replays.max_concurrent`); while that many run, `POST /v0/replays` answers `503 server_busy` with `Retry-After`. | clients that start many replays retry on 503 |
| **Webhook deliveries are bounded per webhook.** Past `webhooks.queue_max` waiting sends or retries a delivery ends `failed` and can be redelivered. Redelivering a payload over 64 KiB is refused with `409 not_redeliverable`. | the delivery log of a slow or failing endpoint |
| **A streamed reply from the OpenAI, Anthropic or Ollama hooks is recorded up to 8 Mi characters** and marked `io.novafabric.response_truncated` past that; your code still receives every chunk. | a mocked replay of a longer reply warns that it is incomplete |
| **With the S3 capsule store, a capsule too large for one commit object is refused with 400** before any file is uploaded. | publishers of very large capsules |
| **Kubernetes runner** (experimental): the workload pod gets no service account token unless you name an account. | a workload that calls the Kubernetes API passes `--runner-option service_account=...` |
| **The Helm chart refuses `replicaCount` above 1.** | set `replicaCount: 1` before you upgrade |
| **The planned collector manifests in `deploy/k8s` admit their own namespace only.** | clients that send from another namespace |
| **A spec registered over HTTP may declare at most 10,000 dependencies** (experimental): `POST /v0/assets`, `POST /api/assets` and `POST /api/assets/register-from-yaml` refuse more. `nova register` on the host has no such limit. | specs with very many dependencies; register those on the host |
| **`nova server` records no commit for an asset registered over HTTP** (experimental): `git_commit_sha` is null there. It named the commit of the server's working directory. | consumers that read `git_commit_sha` of such assets |
| **The dashboard audit log has a new action, `otlp.logs.ingest.content_stored`** (experimental): one entry for each `POST /api/otlp/v1/logs` that stores records while `NOVAFABRIC_OTLP_LOGS_STORE_BODY` is on. | consumers that list the expected audit actions; the growth of the log |
| **`nova serve` runs at most four Evidence Bundle reads at once** (experimental); further reads wait their turn. | clients that read many bundles in parallel |
| **`nova server` checks the role before it reads a request body** (experimental): a caller without the role gets `403` also when the body is invalid. A request that holds part of a body total and sends nothing for 60 seconds is answered `503 body_stalled`. | clients that upload slowly retry on 503 |
| **Organizations that share a workspace name get their own rows** (experimental) in `GET /v0/usage`, `GET /v0/usage/export` and `nova server usage export`. | chargeback that expects one row per workspace |
| **Without OIDC, a SCIM change that would refuse the only admin through `externalId` is answered `409`** (experimental). | identity providers that deactivate or rename that user |
| **The OTLP log store has a total size** (experimental): at most 100,000 stream files and 4 GiB together. Records past that are reported as rejected in `partialSuccess`, and nothing is removed to make room. | the size of an existing log store; delete or move old stream files to receive more |
| **`nova export-nis2` refuses a capsule whose tool-permission log, in either spelling, is a link or a special file.** Earlier versions reported no events from it. | capsules assembled or copied by other tools |
| **Model calls made with `urllib.request` to a URL-registry model host are now recorded** (experimental), without prompt or reply text unless the run started with `NOVA_CAPTURE_LEVEL=forensic`. Mocked replay does not serve them, so a strict replay refuses such a capsule; `--permissive` runs it, and the call goes live unless `--hermetic` blocks it. | pipelines that replay runs of programs that call a model with `urllib.request` |
| **A per-organization budget counts only its own organization's uploads to a workspace name that organizations share** (experimental). An organization can newly reach its own budget. | the `orgs` limits under `rate_limits.quota` |
| **One caller holds at most three quarters of each request-body total on `nova server`** (experimental); past that it gets `503 server_busy` while room is left. A caller's only request is served, and the local token has no share. | clients that send many large requests at once with one token or key retry on 503 |
| **`GET /api/compliance/erasure/status` gives the data subject's id to `admin` only** (experimental). Other scopes get its hash prefix, and a masked `reason`; `receipt_sha256` still hashes the stored receipt. | scripts that read the id with a `read` or `audit` token, or recompute the hash |
| **`nova restore` refuses a set whose members are not laid out as `nova backup` writes them** (experimental). | sets assembled or repacked by other tools |
| **A streamed reply that breaks or that you stop reading is recorded without its unfinished end** and marked `io.novafabric.response_truncated`. A mocked replay serves the shortened reply. | programs that stop reading a stream and act on the last word |
| **A cancelled or interrupted `record.tool` call is recorded.** In a `forensic` run, a strict mocked replay refuses an interrupted call that was not made again. | replays of runs in which a tool timed out |
| **A call recorded by both a client hook and `nova api-proxy` counts once**, also in capsules already on disk, and a strict mocked replay refuses an OpenAI or Anthropic call that only the proxy recorded. | call, token and cost figures can drop, to half where both recorded every call |

### Unreleased — command line, console, capture and deployment changes

| What is different | Check |
|---|---|
| **Some commands write errors to stderr, not stdout**: `nova annotate`, `label`, `ledger`, `prompt`, `retention`, `safety-case`, `session` and `pii status`. With `--json`, stdout now holds JSON or nothing. | scripts that search stdout for an error message, or capture stdout only |
| **Three commands now exit 2** where they did not: `nova audit-log export` and `tail` with `--out` naming an audit log (it emptied the log), `nova evidence bind-custody --provenance` with an unknown value, and `nova kg ingest --all` with `--source nats` or a capsule directory (it ran a bulk ingest). | scripts that pass those arguments |
| Recorded values are printed as written, and control characters in them as escapes. `nova safety-case verify` says that `case_hash` is a self-hash. | programs that match on report text |
| `POST /api/kg/aliases` with an unknown `entity_type` answers `ok: false`. | clients that look only at the HTTP status |
| Revoking a dashboard token also revokes the topology-viewer tokens it asked for. | open topology viewers |
| For a credential below `admin`, dashboard widget groups that read the same after cleaning are numbered `(2)`, `(3)`. | programs that match on group names |
| Up to four webhooks are sent to at once, so deliveries to different webhooks have no common order. | receivers that relied on one order |
| `nova doctor --check-server` warns, and `nova server start` logs a warning, when API keys name a workspace and `api_keys.enforce_workspace_binding` is off. The exit code does not change. | monitoring that expects no warning |
| `nova policy test` and `POST /api/policy/test` report exit code 2 for a bundle with no `test_` rule: nothing was tested. | pipelines that point at a bundle without tests |
| `nova kg status` before any graph is built says so and exits 0. It reported an error about a missing table. | scripts that take a failure to mean "not built" |
| **Compose bundle**: the install steps write `NOVA_DATA_DIR` to `.env` (an existing installation adds `NOVA_DATA_DIR=<your data directory>` to its `.env`), database dumps are readable by their owner only, and the healthcheck also tries HTTPS. | jobs that read the dumps as another user |
| The Fluent Bit DaemonSet in `deploy/k8s` drops every capability but the one that reads the spool, mounts no service account token and has a read-only root filesystem. | added plugins that write files or call the Kubernetes API |
| The nginx example of the single-host provisioning module logs no query string or Referer and overwrites `X-Forwarded-For`. | log analysis, and a proxy in front of nginx |
| The Kubernetes runner (experimental) keeps at most 64 MiB of the pod log. The Docker runner passes a proxy URL that holds a login, `DOCKER_AUTH_CONFIG` and other `DOCKER_*` credentials by name or in a private env file; a multi-line `DOCKER_AUTH_CONFIG` arrives on one line. | jobs with very long output; tools that read the `docker run` command line |
| Replays: parallel threads no longer receive the same recorded model reply; forensic and mocked replay add a `capture_gaps` warning; `--hermetic` with Landlock (experimental) refuses Unix datagram socket pairs; a program not shown to report its file writes makes files read `not_compared`. | replay gates and alerts on warnings |
| `nova evidence completeness --coverage` reads the hook state recorded under `tags` and gives no call-count verdict after a failed pod copy. Losses of a capture whose health report could not be written are reported, not read as none. | gates on coverage or capture gaps |
| OTLP ingest (experimental): an export that holds only an agentic-run approval now writes a capsule. An approval stated by a sender counts in no report. | capsule counts and reports of such senders |
| A streamed call records the messages as they were sent, and `record.tool` records arguments as they were at the call and keeps cancelled or interrupted calls. | comparisons with capsules of earlier releases |
| `AzureWormAdapter.put` reports `locked_until` as `None` when the blob shows no locked policy. | code that requires a date |
| Langfuse correlation (experimental) reads `partial` for a trace read only in part. The Airflow joins (experimental) give one row per loop iteration. | programs that count rows or states |
| **Console**: bulk "Promote" leaves production and archived assets as they are (it archived production ones); deleting a server saved view asks first; run actions that the sign-in may not do are disabled; a policy check that evaluated nothing reads `NOT EVALUATED`; a `nova serve` link that carries another token than the sign-in still live in the browser forgets the resume list, the evidence cart and the last compared pair, and loads the other tabs again *(experimental)*. A resume list stored by an earlier version is removed, since it could hold part of a command line. | browser automation, and anyone who archived assets with bulk "Promote" |
| **The token labels `dashboard-link` and `topology-viewer` are reserved** *(experimental)*: `POST /api/admin/tokens` answers 422 for them. `nova serve --end-sessions` revokes every token that has one. | scripts that issue a token under one of these labels; replace a token that already has one |
| **An `https://` or `clickhouses://` `NOVA_CLICKHOUSE_URL` connects with TLS** (experimental), on port 8443 when the URL names none. | a ClickHouse server that speaks plain HTTP needs an `http://` URL |
| `GET /api/storage/validate` needs `admin` for a bucket other than `nova-capsules` or `NOVA_S3_BUCKET` (experimental). The content-search index is read again at the next `nova serve` start or `nova search --reindex`. | scripts that validate another bucket with a lower scope |
| `nova server revoke-token` and `flush-jwks-cache` warn on stderr, and the Python client logs a warning, when a credential goes to another host over plain HTTP (experimental). The request is still sent. | use an `https://` URL; jobs that treat any stderr output as failure |
| `nova evidence bind` cites a record file only when it holds a record the audit counts, and a policy-events requirement needs a policy or deny record. | a control that read `satisfied` on an empty or unreadable stream now reads `partial` or `unsatisfied` |
| The system card refuses a `lineage.jsonl` line that is not a JSON object; evidence completeness refuses a `capture.dropped_counts` that is not a whole number per stream; `nova dsar assemble` refuses `gaps` or `records` of the wrong shape. | runs and request files that were accepted before |
| Run summaries in the dashboard API give `command` as a list of words, also when `capsule.yaml` holds a text, a number or a mapping there. | clients that read the recorded value from a run summary |
| `nova lineage-store migrate` prints `diverged=not checked` for a dry run or `--no-validate` (was `diverged=0`). A SynthID-presence claim that states neither true nor false counts as no claim. | programs that parse this line, or count such a claim |
| **After going back**, a release before this one does not refuse a key name that collides with another, and a validator that uses its audit sample index schema rejects the new `signer_trust` field. | keep this release for those checks |
| **An unknown `--format`, `--output-format` or `--output` value exits 2** on `nova audit report`, `ledger status`, `mcp risk-report`, `energy report`, `prompt diff` and the `kg` query, audit and entity-queue commands. Earlier versions printed the default format and exited 0. | scripts that pass a format or output value to these commands |

### v0.122.0 — broader redaction and stricter evidence checks

Read the [release note](../releases/v0.122.0.md#behaviour-changes-and-upgrade-notes)
before upgrading.

- **CI scripts:** drop `--ca-bundle`, `--seal-config` and the other capsule-only flags from `nova verify <bundle.zip>` (now exit 2).
- **Exports and `nova assure`** refuse a capsule whose seal was removed while the seal log records its run.
- **Budget and audit gates:** partial or unreadable evidence no longer counts, so a run can be denied or a score drop.
- **Replay:** commands with a masked argument are refused; newly counted UDP traffic can make a strict replay diverge.
- **Seal bundles** left in an older state location count again with `NOVAFABRIC_HOME` unset;
  run `nova seal migrate-bundles` to see them.

### v0.121.0 — stricter server authorization

Read the [release note](../releases/v0.121.0.md#behaviour-changes-and-upgrade-notes)
before upgrading.

- **`POST /v0/replays` mode `mocked`** is off by default; set `replays.allow_mocked: true` to keep using it (`admin` role).
- **SCIM and workspace-bound keys** are enforced on more routes; grant memberships again after reactivating a user.
- **S3 WORM:** allow `s3:GetObjectRetention` and `s3:DeleteObjectVersion` for the writing identity.
- **Slurm epilog** can take up to 105 s; keep that below `EpilogTimeout`.

### v0.120.0 — more commands leave a sealed capsule alone

Read the [release note](../releases/v0.120.0.md#behaviour-changes-and-upgrade-notes)
before upgrading.

- **`POST /api/runs/{run_id}/redact`** takes only `confirmed`; a client that sent another field (such as `dry_run`) now gets 422.
- **`nova server`:** below `admin`, `POST /v0/evidence` and `GET /v0/evidence/{bundle_id}` give the bundle's file name as `bundle_path`.
- **Dashboard API contract is 1.7** (1.6 in 0.119.0); the dashboard that ships with the server is rebuilt for it, and a separately hosted older one reports "server newer" in its version diagnostics.

### v0.119.0 — say when the seal is broken

Read the [release note](../releases/v0.119.0.md#behaviour-changes-and-upgrade-notes)
before upgrading.

- **Dashboard sign-in:** a pasted token is no longer stored; sessions end after 30 minutes without a request.
- **Scripts** that read `GET /api/health` details or a shared server's `/api/openapi.json` need a token.
- **Reverse proxies** must pass the public `Host`, or the WebSockets are refused.
- **A capsule whose seal does not verify** takes no score and does not pass `nova eval run`.
- **Request bodies** of the wrong type answer 422.

### v0.118.0 — sealed capsules stay sealed

Read the [release note](../releases/v0.118.0.md#behaviour-changes-and-upgrade-notes)
before upgrading. 0.117.0 was never published, so from 0.116.0 read the v0.117.0 entry below as well.

- **Exports and database options** aimed into a sealed capsule exit 2 and write nothing.
- **`NOVAFABRIC_HOME` unset:** the server and dashboard read seal proposals, approvals and bypasses where
  `nova seal` writes them, not under `~/.novafabric`.
- **Replay requests:** `dry_run` only plans; unknown modes answer 400.
- **Webhook credentials:** rotate any that were put in a webhook URL, and restrict access to old logs and audit
  files.

### v0.117.0 — replay says when the request changed

Tagged but never published; these changes arrive with 0.118.0.

Read the [release note](../releases/v0.117.0.md#behaviour-changes-and-upgrade-notes)
before upgrading. It adds no database migration.

- **Mocked replay** ends with `status: failure` when the model request changed; pass `--allow-request-changes` after an
  intended prompt or model change.
- **Dashboard links** work once; run `nova serve --new-link` for another.
- **Reverse proxy on the same host:** set `FORWARDED_ALLOW_IPS=127.0.0.1`.
- **CI gates:** `nova audit` with NovaSeal configured stops counting capsules that were never sealed.
- **Commands with an output option** exit 2 when it names a file a capsule's seal covers.

### v0.116.0 — seal coverage is enforced

Read the [release note](../releases/v0.116.0.md#behaviour-changes-and-upgrade-notes)
before upgrading. It adds no database migration.

- **Exports and attestations** refuse a broken seal; attestations also refuse files added after sealing.
- **CI gates:** `nova assure` and `nova verify --strict` can now exit 1 where they passed.
- **Pinned signer or TSA** in `novaseal.yaml` now applies to exports.
- **`NOVAFABRIC_HOME` users:** move `seal` proposals and approvals, or pass `--data-dir`.

### v0.115.0 — run detail limits and replay verdicts

Read the [release note](../releases/v0.115.0.md#behaviour-changes-and-upgrade-notes)
before upgrading. It adds no database migration.

- **Shared `nova serve`:** the run detail is refused (`413`) over the comparison limits; page large runs.
- **SCITT (experimental):** upgrade verifiers before signers.
- **CI gates on replay:** streamed calls in older capsules read `not_compared`; record them again.
- **Knowledge graph damaged by the earlier crash:** move it aside and rebuild it
  ([recovery](../cli-reference.md#the-graph-in-nova-serve-isolation-and-recovery)).

### v0.114.0 — stricter verdicts and limits

Read the [release note](../releases/v0.114.0.md#behaviour-changes-and-upgrade-notes)
before upgrading. It adds no database migration.

- **Spool forwarder:** upgrade it on every node.
- **Shared `nova serve`:** comparisons over the new limits are refused (`413`, or `503` when two are
  already running). A reverse proxy that passes the public `Host` needs that name in `--allowed-host`.
- **CI gates:** `--require-faithful`, strict replay and `--assert-no-regressions` can now fail where
  they passed, because a verdict that could not be established is no longer reported as a pass.
- **Scripts that redact sealed capsules** need `--force-unseal --rationale <why>`.
- **Once after upgrading:** run `nova search --reindex --all` (experimental content index).

Always read the release note for the version you are moving to
([`docs/releases/`](../releases/)) — breaking changes are called out under
"Upgrade notes".

---

## 7. Downgrades — what is and is not supported

Honesty section. Supported:

- **Code rollback by one minor, schema left upgraded** — safe only if the
  release you are leaving added no migration on **either** track. After a registry
  migration the older `nova server start` refuses to start (`E-SKEW-AHEAD`, §4a);
  after a migration on either track the older `nova db upgrade` stops with
  `Can't locate revision identified by '…'`, and the Docker entrypoint, the Helm
  init container and the systemd unit run it first. Restore the
  pre-upgrade backup (`NOVAFABRIC_ALLOW_SCHEMA_SKEW=1` is unsupported
  break-glass, and does not help `nova db upgrade`). This release adds
  such a migration: see [below](#back-to-v01220-from-metadatastore-v006). Also excluded
  is the v0.110.0 per-track version
  table (last bullet): an older build that runs the MetadataStore track (the
  Docker image in every mode, `mode: dashboard`, a separate
  `NOVAFABRIC_METADATA_DSN` database) does not start on a schema v0.110.0
  migrated. Checked for a v0.109.0 Compose dashboard. Reinstall the previous minor
  (`pip install novafabric==<X.Y.Z>`) and keep running against the migrated
  schema. This is the intended "the new release broke us" escape hatch.
  Rolling back the Compose stack from 0.113.0 also needs the `nats-data` backup
  of §6 if you run the `prod` profile: that store does not go back.
- **Restore from a pre-upgrade backup** — the general downgrade path for
  anything beyond one minor: reinstall the matching version, then restore the
  DB/home from backup with it, because `nova restore` migrates a Postgres database to
  the release that runs it ([Backup & Restore Runbook](backup-restore.md);
  `nova restore` for local-profile sets, `pg_restore` for Postgres).
- **Rolling back across the per-track version table** — an older build looks
  for the MetadataStore stamp in `alembic_version`. Server mode needs no SQL;
  a database only the MetadataStore track uses needs the reverse stamp move in
  §4b before the older build runs `nova db upgrade` against it.

Not supported:

- **Schema downgrades.** There is no supported or tested
  `alembic downgrade` path; do not run one against a production database.
  Roll the code back (one minor) or restore a backup.
- **Postgres → SQLite migration.** Explicitly not supported per
  [ADR-0016](../decisions.md). The
  original SQLite file survives `nova migrate-to-postgres` untouched, but it
  is a snapshot of the moment you migrated — not a downgrade of later data.
- **Downgrading capsules.** Sealed evidence and Merkle log entries are
  append-only by design; there is no "unmigrate" for evidence.

### Back to v0.122.0 from MetadataStore `v006`

**Status: works today.** This release adds MetadataStore migration `v006` on
Postgres and `v002` on SQLite. v0.122.0 then stops with `Can't locate revision identified by
'v006'` (or `'v002'`). Stop every server first, then use one of two ways. Both were run on
Postgres 16 and on SQLite: afterwards both `nova db upgrade` tracks of v0.122.0 exit 0, its
server answers `/readyz`, it reads the old runs and writes new ones, and a later upgrade works.

1. **Install v0.122.0, then restore the pre-upgrade backup with it**
   ([Backup & Restore Runbook](backup-restore.md)), in this order: a newer `nova restore`
   migrates a Postgres database again. What was recorded after the backup is lost. Tested with
   `pg_restore` into a new database, and on SQLite with `nova restore <set> --force`, which
   keeps the replaced files aside. On a server that never sealed a capsule, the
   `nova restore` of v0.122.0 can end with `Restore FAILED` because `novaseal-merkle.db` `is
   not a NovaSeal Merkle log (no leaves table)`. If that is the only `✗` and
   `sqlite3 novaseal-merkle.db .tables` lists `promote_policy` and nothing else, there was no
   log to verify and the data is restored. Later releases do not report it.
2. **Undo this one migration by hand**, which keeps what was recorded since. Only for these two
   revisions, and only after a new backup. On Postgres, as the owner of the tables:

   ```sql
   BEGIN;
   LOCK TABLE signatures IN ACCESS EXCLUSIVE MODE;
   ALTER TABLE signatures DROP CONSTRAINT signatures_pkey,
       ADD CONSTRAINT signatures_pkey PRIMARY KEY (run_id, signature_hash);
   UPDATE alembic_version_metadata SET version_num = 'v005' WHERE version_num = 'v006';
   COMMIT;
   ```

   If two tenants hold the same signature of one run, the `ALTER` fails, names the key, and
   nothing is changed: use the backup. On SQLite v0.122.0 works with the new key, so only the
   stamp in `metadata.db` (in `$NOVAFABRIC_HOME`, or `NOVAFABRIC_METADATA_DB_PATH`) moves:

   ```sql
   UPDATE alembic_version_metadata SET version_num = 'v001' WHERE version_num = 'v002';
   ```

---

## 8. Post-upgrade verification

```bash
nova doctor --check-storage    # backend, schema revision, migration state
nova --help                    # CLI loads
nova validate <a-recent-capsule-dir>   # capsule reads fine
nova seal log verify           # if you seal: Merkle log integrity
```

**Rehearse the restore before you upgrade (works today, local profile).** Install the new
release in its own venv and run the restore drill with the old release on the backup side:
`python scripts/backup_restore_drill.py --backup-nova old-venv/bin/nova --nova new-venv/bin/nova`.
The old release seals, captures and backs up a synthetic run, and the new release restores
and verifies it, all in a throwaway directory
([Backup & Restore Runbook](backup-restore.md) §1.8). CI runs the same upgrade drill
nightly, from the newest PyPI release to the current tree. The drill checks upgrades only:
restoring a newer release's set with an older release is not supported (§7).

If the server won't come up or `/readyz` fails after an upgrade, switch to
the [Incident Runbook](incident-runbook.md) §1.
