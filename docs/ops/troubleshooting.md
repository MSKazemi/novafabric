# Troubleshooting

Symptom → check → fix, for a local install and the `nova serve` dashboard. Each
row quotes the message the code prints, so you can search this page for the text
on your screen. Every check runs offline, and none of them sends anything anywhere.

Status labels follow the [docs honesty rule](../../CONTRIBUTING.md#documentation-status-labels).
`nova doctor` **works today**. `nova serve`, `nova support-bundle` and `nova seal init`
are **experimental**. For a `nova server` deployment (server mode, `.server-token`,
OIDC, `/readyz`), use the [incident runbook](incident-runbook.md). It covers the
server-side failures this page leaves out.

## First moves

```bash
nova doctor --check-extras --check-storage   # extras installed? storage backend healthy?
curl -s http://127.0.0.1:4321/api/health     # only if `nova serve` should be running
```

Not sure which section applies? `nova doctor --troubleshoot` (experimental) checks the storage
backend, the `serve` extra, a `nova serve` on `127.0.0.1:4321` and the seal config. Each line
is `OK`, `FAILED`, `ABSENT` (not set up or not running) or `UNKNOWN`, with the next step. It
prints no path, value or error text, never reads the token, and exits `1` on `FAILED`.

`nova doctor` with no flag prints only a hint. Pass `--troubleshoot` or a `--check-*` flag.
`--check-extras` never changes the exit code. `--check-storage` exits `1` when the
backend cannot be opened, and prints the error. Every check is read-only, so it is safe to
run against a live deployment: `--check-storage` creates no directory, database file or
`-wal`/`-shm` sidecar. When the SQLite database does not exist yet it says
`does not exist — would be created on first use` and leaves it uncreated.

When a check fails, `nova doctor` ends with `Troubleshooting: docs/ops/troubleshooting.md`
(this page), naming the section for a storage error, the page's online copy (from the
package's `Repository` URL; `docs/` is not in the wheel), and the
[support-bundle](#support-bundles-what-is-collected-and-what-to-review) handoff. Those lines are
fixed text: they repeat no check output, path or value.

---

## Server unreachable (dashboard will not connect)

The dashboard's Connect panel shows `Could not connect: …`, or `curl` reports
`Connection refused`. The panel's default URL is `http://127.0.0.1:4321`, which is
`nova serve`'s default `--host` and `--port`.

| Symptom | Check | Fix |
|---|---|---|
| `nova serve` prints a banner and exits without listening | You left out `--experimental`, which the command requires | `nova serve --experimental` |
| **The `serve` extra is not installed.** | `nova doctor --check-extras` shows `✗ serve` | `pip install 'novafabric[serve]'` (adds FastAPI and uvicorn) |
| `Refusing to bind to <host> without --insecure.` (exit 2) | `--host` is not a loopback address | Keep the default `127.0.0.1`. Pass `--insecure` only when you really need another interface, and put TLS in front of it |
| `Connection refused` on `127.0.0.1:4321` | Is the process running? Does its `Listening:` line show the URL you typed? | Start it, or pass the URL it printed. If the port is taken, start it with `--port <n>` and use that port in the Connect panel |
| The connect screen says it could not connect, but `curl` reaches the server | Is the **Server URL** the address the page itself was opened on? `localhost` and `127.0.0.1` count as two addresses | Use the page's own address. For a development dashboard on another port, start the server with [`NOVAFABRIC_SERVE_DEV_CORS=1`](../api-reference.md#cross-origin-dashboards-development-cors) |
| HTTP 403 `{"error": "host_not_localhost", …}` | You reached the server under a name other than `127.0.0.1`, `localhost`, `[::1]` or a [listed host](../cli-reference.md#allowed-hosts). Every request with another `Host` header is refused as a DNS-rebinding defence | Open it as `http://127.0.0.1:<port>`. For an SSH tunnel, forward to a local port and browse to `localhost`. Behind a reverse proxy that keeps the public name, list that name: `--allowed-host nova.example.org` or `NOVAFABRIC_SERVE_ALLOWED_HOSTS` |

`/api/health` (which then says only `ok` and `version`), `/livez` and `/readyz` need no token. If `curl` gets JSON from one of
them, the server is up and the problem is the token (next section).

---

## Token rejected (HTTP 401)

The dashboard shows `Could not connect: token rejected`. The API answers 401 with
`{"detail": "missing or invalid token"}`.

`nova serve` chooses its token in this order: `NOVAFABRIC_SERVE_TOKEN` in the
server's environment, then the token stored in `$NOVAFABRIC_HOME/.serve-token`
(`~/.novafabric/.serve-token` when the variable is unset), then a new random token.
It writes the result to that file (mode 0600) and keeps it across restarts. In a
terminal the startup panel prints a single-use sign-in link and names the token file;
`nova serve --new-link` prints another link. When stdout is not a terminal (systemd,
Docker, CI) it prints only the token's fingerprint and the file path.

| Symptom | Check | Fix |
|---|---|---|
| 401 with a token copied from the file | Is the token file the startup panel names the one you read? A different `NOVAFABRIC_HOME` in your shell means a different file | Read the file the server named, or run `nova serve --new-link` |
| 401 after setting or changing `NOVAFABRIC_SERVE_TOKEN` | The variable takes priority over the file and replaces the file's contents at startup | Use the value of the variable from the server's environment |
| 401 with a token issued by `POST /api/admin/tokens` | The token may have been revoked | Issue a new one from a session that holds `admin` |
| HTTP 403 `scope '<x>' required for <METHOD> <path>; credential holds '<y>'` | The token is valid, but its scope is too low for that action | Use a token with the required scope. The `.serve-token` holds `admin` |

Never paste the token into a ticket, chat or screenshot. `nova support-bundle` never
reads it.

---

## Postgres DSN errors

The local default is SQLite, which needs no DSN. These messages appear only when the
Postgres backend is selected, with `--backend postgres` or `NOVAFABRIC_BACKEND=postgres`.

| Message | Cause | Fix |
|---|---|---|
| `Postgres backend selected but no DSN provided. Set NOVAFABRIC_POSTGRES_DSN or pass --postgres-dsn.` | The backend is Postgres and no DSN is set | `export NOVAFABRIC_POSTGRES_DSN='postgresql://<user>@<host>:5432/<db>'` |
| `Postgres backend requires 'novafabric[server]'. Run: pip install 'novafabric[server]'` | The Postgres driver (psycopg) is not installed | `pip install 'novafabric[server]'` |
| `Unknown backend: '<x>'. Choose 'sqlite' or 'postgres'.` | Typo in `NOVAFABRIC_BACKEND` or `--backend` | Set it to `sqlite` or `postgres` |
| A driver error such as `connection to server at … failed` | Host, port, password or database name is wrong, or the database is down | Test with `nova doctor --check-storage --backend postgres`, which reads `NOVAFABRIC_POSTGRES_DSN` |
| `malformed DSN: …` from `nova backup create --profile pg` or `nova restore` | The DSN cannot be split safely, often because the password holds an unescaped `/` or `@`. The message never shows the DSN | [Percent-encode](backup-restore.md#12-server-mode-postgres) the special characters in the user name and password (`/` is `%2F`, `@` is `%40`) |
| `the seal log cannot be reached: …` from `nova verify`, `nova ledger verify` or `nova seal log verify` | The Merkle log is in Postgres and that database did not accept a connection. It says nothing about the capsule | Check `merkle_db` in `novaseal.yaml` or `NOVAFABRIC_SEAL_DB_PATH`, and the database, then run the command again |
| `postgres_dsn:` in `server.yaml` has no effect | The server config drops secret keys from the YAML on purpose. The DSN is read from the environment only | Set `NOVAFABRIC_POSTGRES_DSN` in the server's environment |
| `Error: server config <path> does not exist or is not a regular file` (exit 2) from `nova server start --config <path>` | The path given to `--config` is wrong, or the file was not deployed. The server does not fall back to built-in defaults for a path you named | Fix the path, or create the file. To run on defaults plus `NOVAFABRIC_SERVER_*` env, leave `--config` out. `nova doctor --check-server --server-config <path>` checks the same file |
| `Error: server config <path> is not valid YAML (… at line N, column M)` or `… is not readable` (exit 2) | The file has a YAML syntax error, or the service user cannot read it | Fix the named line, or the file's owner and mode. The message shows only the line and column, never the content |
| `the capsule directory <path> cannot be listed (Not a directory)` or `(Permission denied)` from `nova serve`, `nova server start` (exit 2) or `nova server usage reconcile` (exit 1) | The capture folder (`NOVAFABRIC_CAPSULE_DIR`, else `$NOVAFABRIC_HOME/capsules`) is a file, or this user may not read it | Move the file away, or fix the folder's owner and mode. `nova doctor --check-server` checks the same folder |
| `… not a regular file`, `is not a regular file`, `(NotRegularFileError)` or `over the <n> byte limit` for a server config, token file, masking config, dataset, `novaseal.yaml`, or a key or certificate used to sign, seal or verify | The path leads to a pipe or a device, not to a file (links are followed), or the file is larger than the limit: 256 MiB for a dataset, 4 MiB for the others. These commands do not read them from a pipe or `<(…)` | Put the content in a regular file and name that file. A capsule captured meanwhile is kept, unsealed |

Prefer the environment variable to `--postgres-dsn`: a password on the command line
ends up in shell history and process listings. The driver's error text can include
the database host and user name. `nova support-bundle` redacts the password and keeps
the host, so review `doctor.json` before you share a bundle.

---

## Missing optional extras

NovaFabric splits optional features into extras. A command that needs an extra you
have not installed says so and names the install command, for example
`install the SPKG extra: pip install 'novafabric[spkg]'`. Otherwise it fails with an
`ImportError` or `ModuleNotFoundError`.

| Symptom | Check | Fix |
|---|---|---|
| A command names an extra, or fails on import | `nova doctor --check-extras` lists each extra as `✓` (fully installed) or `✗` with the missing distributions | Run the command it prints. For a `uv tool` or pipx install it is the tool's own command, not `pip` ([adding an extra later](../getting-started.md#adding-an-extra-later)). Keep the quotes: zsh and some other shells treat `[` `]` as a glob |
| `pip install 'novafabric[<extra>]'` stops with `externally-managed-environment`, or succeeds and `nova` still reports the extra missing | `pip` is not installing into the environment `nova` runs from | Run `nova doctor --check-extras` and use the command it prints |
| `No extras declared in the installed metadata.` | You are running from a source checkout, not an installed distribution | `uv sync --all-extras` in the checkout |
| `nova db upgrade needs alembic and sqlalchemy, which ship in the server extra …` (exit 2) | `nova db upgrade` runs Alembic migrations, which come with the `server` extra | `pip install 'novafabric[server]'`. A local-only install does not need the command: the local SQLite stores create their own tables on first use |

A missing extra is not an error by itself. Most installs need only a few extras, so
`--check-extras` reports without failing. A support bundle records the installed
extras in `versions.json`.

---

## NovaSeal key or config missing

Sealing is opt-in. NovaFabric reads the signing config from `NOVAFABRIC_SEAL_CONFIG`
if set, else from `$NOVAFABRIC_HOME/novaseal.yaml`. Without either, sealing is off
and `nova capture` writes unsealed capsules **without a warning**. When the config
exists but is broken, capture prints `[novafabric] ⚠ NovaSeal config error: …` on
stderr. It still writes the capsule, unsealed: a sealing failure never blocks the
workload.

| Message | Cause | Fix |
|---|---|---|
| No seal on new capsules, no message; `/api/health`, asked with the token, returns `"novaseal_configured": false` | No NovaSeal config was found | `nova seal init` creates a local, self-asserted identity and `novaseal.yaml`, offline |
| `NOVAFABRIC_SEAL_CONFIG points to missing file: <path>` | The variable names a file that does not exist. New capsules are not sealed, and commands that need the log stop, because its place is unknown | Correct the path, or unset the variable to use `$NOVAFABRIC_HOME/novaseal.yaml` |
| `NovaSeal key_path not found: <path>` or `NovaSeal cert_path not found: <path>` | The config points at a key or certificate that was moved or deleted | Restore the file from backup. If `nova seal init` wrote the config, running `nova seal init` again reports that it does not load and names `nova seal init --force`. That command archives what is left and issues a new key from the same local CA |
| `the local seal CA (…) is missing or unreadable, so a new leaf cannot be issued under it.` | Rotation needs the CA private key, which is gone too | Restore the CA, or run `nova seal init --force --new-ca`. Verifiers who pinned the old CA will not validate new capsules |
| `novaseal.yaml missing required key: '<key>'` or `local profile requires key_path and cert_path` | The config is incomplete | Complete it. A config that `nova seal init` did not write is never replaced, not even with `--force` |

Check a new capsule with `nova verify <capsule-dir>`. A seal shows that the holder of
the key signed the capsule. It does not show who that holder is.

---

## Support bundles: what is collected and what to review

**Status: experimental** ([ADR-0187](../decisions.md)). Run it when you need help
from someone else:

```bash
nova support-bundle                              # ./nova-support-bundle-<timestamp>.tar.gz
nova support-bundle -o diag.tar.gz --log-window-hours 6
nova support-bundle --dry-run                    # the file list only, nothing written
nova support-bundle --confirm                    # the file list, then a yes/no question
```

The archive is written to the current directory, or to `-o`, and goes nowhere else.
Nothing is uploaded, and the dashboard can only copy the command text. Inside the
archive, `MANIFEST.txt` lists every file, why it is there, its size, and how many
`[REDACTED]`, `[USER]` and `[HOSTNAME]` placeholders it holds, so you can see which files had
something replaced before you open them. The
[CLI reference](../cli-reference.md#nova-support-bundle-experimental-adr-0187) has the
same table.

What is done for you:

- The archive is readable by you only (mode `0600`).
- From the server config only listed settings are shown. `host`, `saml.subject_attribute` and
  `saml.attribute_role_map.attribute` are shown as written; other names and free values show as
  `[SET]` or as a count, and keys the server does not read are only counted; run
  `nova doctor --check-server` to see which keys those are.
- Only allowlisted files are included. Environment variables appear by name only,
  and no collector reads tokens, keys, capsule payloads, prompts or responses.
- Values under secret-like keys, known credential shapes and URL passwords are
  replaced with `[REDACTED]`. So are the value of an `Authorization` or cookie header (also
  `HTTP_AUTHORIZATION`-style, quoted or tuple-shaped), `Bearer` and `Basic` credentials, JSON
  Web Tokens, the body of a PEM or PGP private-key block, signature and token parameters in
  a URL query (`X-Amz-Signature`, `sig`, `token`, `ticket`, …), and the password in
  `curl -u user:password`. Google API keys, GitLab tokens and Stripe live keys are replaced too
  (from ruleset `v8`, which also replaces a quoted value under a secret-like key up to its closing
  quote, not only up to its first space). Ruleset `v9` (works today) adds `pwd` and `pepper`
  keys, the value after a secret command-line flag (`--token <x>`) and the secret part of a
  Slack or Discord webhook URL. Ruleset `v26` (works today) adds `salt`, `…_pass` and `basic_auth`
  names and Microsoft Teams webhook URLs. Ruleset `v13` (works today) also replaces a URL password that
  follows a user name holding `@`, and a database URL password holding an unescaped `/`, `?` or
  `#`. Ruleset `v16` (works today) does so for every URL, and for a space or a quote in any but
  a web URL; an `@` after a `host:port` on the same line can hide the text between them.
- Only regular `*.log` files are read. A symbolic link in the log directory is skipped, so
  it cannot pull a file from elsewhere into the archive.
- A recent log that could not be read, or did not fit in the 5 MiB log limit, is named in
  `logs/README.txt`. Check that file before assuming the bundle holds every log.
- Your home directory becomes `~`. Your user name becomes `[USER]` after a home,
  scratch or tmp directory and in a `user=` field. This computer's host name becomes
  `[HOSTNAME]` where it stands as a whole word, in any letter case, so `serve-<host>.log` keeps it.
  Archive entries carry no owner name.
- Every archive entry carries the bundle's creation time and the gzip header carries no
  file name, so the archive's bytes depend only on what it holds and when it was made.

What you still need to check, because redaction is pattern-based and is not a guarantee:

1. `tar -tzvf <bundle>.tar.gz`. Are these the files you expected?
2. Extract the archive into an empty directory and read `MANIFEST.txt`.
3. Read every `logs/*.log` file. Logs are collected only if you keep them in
   `NOVAFABRIC_LOG_DIR` or `$NOVAFABRIC_HOME/logs`, and they contain whatever the
   program that wrote them logged, which can include prompts, responses or personal
   data. Delete anything you do not want to share.
4. Look for remote host names, IP addresses and database user names in
   `doctor.json` and `config.redacted.yaml`. They are kept on purpose because they are
   often the diagnosis. Remove them if your site treats them as confidential.

A short review recipe for steps 2 to 4 (plain `tar` and `grep`; nothing here talks to
the network):

```bash
mkdir bundle-review
tar -xzf nova-support-bundle-<timestamp>.tar.gz -C bundle-review
less bundle-review/MANIFEST.txt     # every file, why it is there, its size, its placeholder counts
grep -rnIiE 'passw|secret|token|api[_-]?key|private key|bearer' bundle-review
grep -rnIE '([0-9]{1,3}\.){3}[0-9]{1,3}|@[A-Za-z0-9.-]+\.[a-z]{2,}' bundle-review   # IPs, e-mail
```

A hit that already reads `[REDACTED]` was replaced for you; read every other hit in context.
If you delete or edit a file, pack the reviewed directory instead of sending the original
archive (`tar -czf reviewed.tar.gz -C bundle-review .`) and say what you removed:
`manifest.json` still lists the original files and their SHA-256 digests, so it no longer
matches the edited ones.

A support bundle is troubleshooting material. It is not a Run Capsule or an Evidence
Bundle, and it does not prove that anything was verified.
