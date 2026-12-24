# NovaFabric HPC Deployment Guide

This directory contains Slurm Prolog/Epilog scripts, NATS configuration templates,
and an Ansible playbook for deploying the NovaFabric collector tier on HPC clusters.

`slurm-testbed/` is separate from all of that: an **experimental**, disposable
container SLURM cluster for running the live `SlurmRunner` tests without a real cluster
(`make slurm-testbed-up && make test-live-slurm`). It is a test fixture, not a
deployment; see [its README](slurm-testbed/README.md).

## Status

**planned** — The HPC collector (Slurm + NATS profile) is Phase 2 of the NovaFabric
cluster-scale roadmap. The scripts and configuration templates in this directory are
reference artifacts for implementers. The `novafabric-hpc-hub` binary is
**future design**: it builds from `collector/` but is a stub that exits `1` as not
implemented (it does not subscribe, sign or publish), so when the Prolog finds it on `PATH`
the process exits at once and no leaf NATS instance runs.

---

## 1. Prerequisites

| Component | Minimum version | Notes |
|---|---|---|
| Slurm | 22.05 | Required for `PrologFlags=Alloc` |
| NATS Server | 2.14.10 | Hub and leaf nodes; 2.15.3 or later on the 2.15 line. Older releases are not enough (below) |
| `nsc` | 2.x | Generates the operator's NKey (§2c) |
| `novafabric-hpc-hub` | 0.1.0 | Built from `collector/cmd/novafabric-hpc-hub`; **future design** — a stub that exits `1` |
| `nats` CLI | 0.5.1 | Used by the epilog for one `$JS.API.STREAM.INFO` request (`nats request --raw`), which the leaf node of this release does not answer (§5); 0.5.1 is the version checked, older ones were not |

**Why 2.14.10.** In our tests nats-server 2.10.29 and 2.11.15 delivered a leaf node's publish
into another node's reply inbox although the node's publish permission did not allow it (a false
acknowledgement, if it can guess the reply subject); 2.11.17, 2.12.15, 2.14.10 and 2.15.3 did
not. The 2.11.16 and 2.12.7 release notes say that ACL permissions are now enforced for inbound
leaf messages in all cases. We did not test 2.11.0 to 2.11.14 or 2.12.0 to 2.12.14. The NATS
project has also published advisories that affect leaf node listeners with per-user permissions, fixed in
2.14.10 and 2.15.3
([GHSA-p849-62j6-rhc5](https://github.com/nats-io/nats-server/security/advisories/GHSA-p849-62j6-rhc5),
[GHSA-fwrx-9r9q-h7p4](https://github.com/nats-io/nats-server/security/advisories/GHSA-fwrx-9r9q-h7p4),
[GHSA-r9gv-x84w-62mr](https://github.com/nats-io/nats-server/security/advisories/GHSA-r9gv-x84w-62mr);
read 2026-12-14). Check the list again before you install.

**The forwarder counts only the acknowledgement of its own publish.** A publisher names its own
reply subject, and the hub sends the stream's genuine acknowledgement there, on every version
of nats-server. So a leaf node can publish its own event with another node's reply subject,
and that node receives an acknowledgement naming `NOVA_EVIDENCE` and `nova-hub` for an event
that is not its own. The spool forwarder therefore waits for each publish on a reply subject of
its own: its inbox followed by 128 bits drawn from a cryptographic generator for that publish
only. Only a message on exactly that subject counts. Anything else on the inbox, however many
messages, is ignored: at worst the publish waits until its 5 s deadline, fails, and the event
stays in the spool. What other leaf nodes can see does not give the subject away: the hub tells
them the forwarder's inbox (a wildcard subscription, never a single reply subject), and they
can see the acknowledgements it has already received.

What this closes: another node (whoever holds a leaf certificate, or another node's local
password) having the hub's acknowledgement of its own publish count for this node's pending
event. What remains: root on the node, and whoever holds the node's own leaf password or key
(§2c), can read the forwarder's traffic and forge an acknowledgement. Forwarders from earlier
releases still accept such an acknowledgement: upgrade the forwarder on every node.

---

## 2. Installation

### 2a. Copy scripts to compute nodes (manual)

**Upgrading.** Install the new `prolog.sh`, `epilog.sh` and `novafabric-spool-forwarder` on a node
together, while no job runs on it: this epilog starts the forwarder with `--run-as`, which an
older one refuses (exit `2`; the spool is kept). A spool that an earlier prolog made belongs to
root. The epilog does not drain it and says so in its log; the prolog moves it aside when a job
gets the same id. Nothing is deleted: §2d says how to drain what is left.

As root on each compute node, from `deploy/hpc` of a checkout:

```bash
mkdir -p /opt/novafabric/bin
cp prolog.sh epilog.sh /opt/novafabric/bin/
chmod 755 /opt/novafabric/bin/prolog.sh /opt/novafabric/bin/epilog.sh
```

Or use the Ansible playbook. Put your hosts in a copy of the inventory first:

```bash
cd ansible
cp inventory.example.ini inventory.ini   # then edit it
ansible-playbook -i inventory.ini install.yml
```

### 2b. Configure slurm.conf

Add the following lines to `/etc/slurm/slurm.conf` on the controller **and on every compute node**
(with a configless Slurm, on the controller only):

```
Prolog=/opt/novafabric/bin/prolog.sh
Epilog=/opt/novafabric/bin/epilog.sh
PrologFlags=Alloc
```

To have spools forwarded, `Epilog=` must name the wrapper of §2d instead: without its settings the
epilog keeps every spool and sends nothing.

Reload Slurm after editing, on the controller:

```bash
scontrol reconfigure
```

### 2c. Deploy NATS hub on head node

`cluster-hub.conf.tmpl` is closed by default: both listeners are on loopback, clients
authenticate with an NKey and leaf nodes with a client certificate (both over TLS), and the
server does not start while a variable or a certificate file is missing. nats-server reads
the `$VARIABLES` itself, so install the file as it is (do not pass it through `envsubst`).

**Certificates.** Use a CA made for this hub only: any certificate from it with the subject
`CN=nova-leaf` is accepted as a leaf node. The hub certificate must name `127.0.0.1` and
whatever leaf nodes dial (`hub.example.org` below). One way to issue them, with `openssl`:

```bash
umask 077
new_key="-newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes"
openssl req -x509 $new_key -days 365 -subj "/CN=nova-nats-ca" -keyout ca.key -out ca.crt \
  -addext "keyUsage=critical,keyCertSign,cRLSign"

openssl req $new_key -subj "/CN=nova-hub" -keyout hub.key -out hub.csr
printf 'subjectAltName=IP:127.0.0.1,DNS:hub.example.org\nextendedKeyUsage=serverAuth\n' > hub.ext
openssl x509 -req -in hub.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 \
  -extfile hub.ext -out hub.crt

openssl req $new_key -subj "/CN=nova-leaf" -keyout leaf.key -out leaf.csr
printf 'extendedKeyUsage=clientAuth\n' > leaf.ext
openssl x509 -req -in leaf.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 365 \
  -extfile leaf.ext -out leaf.crt
```

Put `hub.crt`, `hub.key` and `ca.crt` in `/etc/nats/tls/` on the hub; `leaf.crt`,
`leaf.key` and `ca.crt` in `/etc/nats/tls/` on each compute node. Keep `ca.key` offline.

**Operator key.** The command prints a private seed (`SU…`) and then its public key (`U…`):

```bash
umask 077
nsc generate nkey --user > admin.keys
sed -n 1p admin.keys > admin.nk   # the seed file used by the nats CLI
```

The hub needs only the public key. Write it, with the other two settings, to a root-only
file `/etc/nats/nova-hub.env` (mode `0600`), keeping the quotes:

```bash
NOVA_HUB_SERVER_NAME='nova-hub-mycluster'
NOVA_HUB_EVIDENCE_SUBJECT='nova.evidence.>'
NOVA_HUB_ADMIN_NKEY='U...'   # line 2 of admin.keys
```

The evidence subject must be under `nova.`, and must never be `>`: that would let any node
certificate purge or delete the stream. The shipped config refuses to start with a subject
outside `nova.`. The server's message for that is `Error adding service import "<subject>":
service import not authorized`, reported at the `accounts` block of `/etc/nats/nova-hub.conf`:
it means the variable is not under `nova.`. Set it to a subject under `nova.`, for example
`nova.evidence.>`, and start the hub again.

**Start the hub and create the aggregate stream.**

```bash
install -m 0644 cluster-hub.conf.tmpl /etc/nats/nova-hub.conf
set -a; . /etc/nats/nova-hub.env; set +a

# Start NATS hub
nats-server -c /etc/nats/nova-hub.conf &

# Create the evidence stream (the operator's key; the client listener is on loopback)
nats stream add NOVA_EVIDENCE \
  --server tls://127.0.0.1:4222 --tlsca /etc/nats/tls/ca.crt \
  --nkey admin.nk \
  --subjects "nova.evidence.>" \
  --storage file \
  --retention limits \
  --max-bytes 10GB --discard new \
  --replicas 1 \
  --defaults
```

`NOVA_EVIDENCE` and `nova.evidence.>` are what the spool forwarder and the Python consumers use
by default. With other names, give the forwarder `--stream` and `--subject-prefix` to match: a
forwarder whose subject or stream the hub does not have gets no acknowledgement, keeps its
spool and exits `1`.

The hub stores the stream in `/var/lib/nova-hub` and flushes it to disk before acknowledging
(`sync_interval: always`). The user running nats-server needs to own that directory.

**The stream must use `--retention limits`**, with no per-subject limit. With interest retention
and no consumer, the server acknowledges every event and stores none, and the forwarder deletes
each one from its spool; a per-subject limit drops a run's older events. A leaf node cannot read
the stream's settings, so here neither the forwarder nor the hub config checks this: confirm it
with `nats stream info NOVA_EVIDENCE` (`Retention: Limits`, `Storage: File`), also after a
restore (§2f).

`--max-bytes` bounds the disk the stream can take; size it for the time your evidence may wait
before you archive or remove it. With `--discard new` a full stream answers new publishes with
an error, which the forwarder keeps the events through, instead of dropping the oldest ones.
There is no `--max-age` on purpose: the forwarder has already deleted what the stream holds, and
nothing in NovaFabric reads the hub stream yet, so an age limit would delete evidence that has no
other copy. Do not use `--discard old` or `--storage memory` for the same reason.

**All users share that space.** What a job writes to its spool is up to its user, and events of
junk count like any others. The epilog sends at most `NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES` of one
job on one node (§3; 256 MiB by default), so one drain can no longer fill the stream, but about 40
such drains fill 10 GB. NovaFabric has no limit per user or per day. A full stream loses nothing
(events wait in the spools), but no node gets anything stored until you make room: watch
`nats stream info NOVA_EVIDENCE`, make the stream large for the number of jobs you run, and lower
the limit if your jobs' evidence is small.

Leaf nodes are in a separate NATS account from the stream and the operator. Only the
evidence subject crosses from that account into the operator's, so a node cannot read the
stream or call the JetStream API. A node can receive other nodes' acknowledgements (stream
name and sequence number), and can have its own sent to another node's reply subject, which
the forwarder ignores unless it is the reply subject of the publish it is waiting on (§1).

**NovaFabric's own NATS clients cannot use the client port.** The collector forwarder and
the Python consumers take a URL only, with no option for an NKey or a client certificate. (A
private CA can be trusted through `SSL_CERT_FILE`, which replaces the process's CA bundle, but
the client port still asks for an NKey.) Only clients that have that option, such as the `nats`
CLI, can connect to it, so `nova` consumers cannot read the hub stream with this config. The
forwarder on a compute node connects to the leaf node on its own host, which relays to the hub.

**Serve the compute nodes.** Change the `leafnodes` `listen` address in
`/etc/nats/nova-hub.conf` from `127.0.0.1:7422` to the head node's cluster-network
address, restart the hub, and allow port 7422 from compute nodes only. Leave the client
listener on loopback. A leaf node (see `leaf-node.conf.tmpl`, **future design**: nothing
renders it yet, so you render and start it) dials `tls://<hub>:7422` with its certificate. It
keeps no JetStream store.

**Left to you:**

- Issuing, renewing and revoking certificates. nats-server checks no revocation list: to
  shut out one node, give each node its own subject (`CN=nova-leaf-<node>`) with a matching
  `users` entry, remove the entry and restart the hub. Restart it: a reload does not close the
  node's open connection, and it keeps publishing.
- With one shared leaf certificate, whoever holds its key can publish events under the
  cluster's subject, for any job or node.
- A leaf node's local password and key (§2d). Whoever reads them can read the node's events
  and answer the forwarder with a forged acknowledgement, which deletes events the hub never
  got; so can root.
- Read access. The config has one operator user, whose key can read, write, purge and delete the
  stream. Someone who only needs to read evidence needs a user of their own with permissions
  limited to reading; this config defines none.
- One hub with one replica. The stream is as safe as that host's disk; back it up.
- Firewall rules, encryption of the JetStream store at rest, and rotating the operator key.

### 2d. Run the leaf node and spool forwarder on compute nodes (experimental)

Every user of a compute node can reach `127.0.0.1`, and can listen on it while the leaf node is
down. So the leaf's local listener requires TLS and a password, and the forwarder dials only
`tls://`: without the certificate, another user's server on port 4222 receives neither events
nor the password, and without the password another user cannot read events or answer for the
hub.

Besides the files in `leaf-node.conf.tmpl`, each node needs its own certificate and password.
As root, on each node:

```bash
umask 077
cd /etc/nats/tls
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 365 -subj "/CN=nova-leaf-local" -addext "subjectAltName=IP:127.0.0.1,DNS:localhost" -addext "keyUsage=critical,keyCertSign,cRLSign,digitalSignature" -keyout local.key -out local.crt
chmod 644 local.crt
# Letters, digits, `-` and `_` only, and a letter first: nats-server reads the value as config.
pw=nf$(openssl rand -hex 32) && {
  printf 'NOVA_LEAF_PASSWORD=%s\n' "$pw" > /etc/nats/leaf.env
  printf 'NOVA_NATS_URL=tls://nova-forwarder:%s@127.0.0.1:4222\nNOVAFABRIC_SPOOL_NATS_CA=/etc/nats/tls/local.crt\n' "$pw" > /etc/nats/forwarder.env
}
```

Start the leaf node with `NOVA_LEAF_PASSWORD` in its environment (`leaf.env`). nats-server
refuses to start when the variable is unset, but **an empty value starts a listener that
accepts an empty password**, so check it before starting, for example with
`ExecStartPre=/bin/sh -c 'test -n "$NOVA_LEAF_PASSWORD"'` in its systemd unit.

Give `forwarder.env` to the user the forwarder runs as, and to nobody else (`chown`, mode
`0600`). Keep the URL in the environment: a password on the command line is readable by every
user of the node, so the forwarder refuses one in `--nats`.

Build `novafabric-spool-forwarder` from `collector/` (see the
[collector reference](../../docs/collector-reference.md#novafabric-spool-forwarder)), best with
`CGO_ENABLED=0`: that binary needs no C library of the node. Run it on each node that has a spool,
beside the leaf node:

```bash
set -a; . /etc/nats/forwarder.env; set +a
novafabric-spool-forwarder --spool /var/spool/novafabric   # leaf on 127.0.0.1:4222
```

It exits `1` when an event is not acknowledged, and re-reads it when started again, so it must
run under a supervisor that restarts it. NovaFabric ships none. An example systemd unit (not
tested as part of NovaFabric):

```ini
[Unit]
Description=NovaFabric spool forwarder
StartLimitIntervalSec=0

[Service]
EnvironmentFile=/etc/nats/forwarder.env
ExecStart=/opt/novafabric/bin/novafabric-spool-forwarder --spool /var/spool/novafabric
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
```

Slurm gives the epilog no search path and none of the variables in `forwarder.env`, so install
it behind a wrapper. Without one, the drain has neither the server address nor the password, and
may not find the forwarder at all: every spool is kept and nothing is forwarded. The wrapper runs as root and sources a file, so
give it a copy that only root can write, never the forwarder user's `forwarder.env`:

```bash
install -o root -g root -m 0600 /etc/nats/forwarder.env /etc/nats/epilog.env
```

```sh
#!/bin/sh
# Set Epilog= in slurm.conf to this file (root-owned, mode 0755).
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
set -a; . /etc/nats/epilog.env; set +a
NOVAFABRIC_SPOOL_FORWARDER=/opt/novafabric/bin/novafabric-spool-forwarder
export NOVAFABRIC_SPOOL_FORWARDER
exec /opt/novafabric/bin/epilog.sh
```

**The job's user owns the spool (experimental).** The prolog makes `<base>/<job id>/` for the
job's user (`SLURM_JOB_UID`), mode `0700`; a job of another user can neither read nor list it.
The variables of the prolog do not reach the job, so the job says where to write:

```bash
export NOVAFABRIC_SPOOL_DIR=/var/spool/novafabric-jobs/$SLURM_JOB_ID   # <base>/<job id>
nova capture --emit-spool -- python my_agent.py
```

- **Root stays out of it.** The user can put a link, a FIFO or a forged checkpoint there, so
  neither script opens, writes or removes anything in it. Their own files are next to it (§5).
- **The forwarder becomes the job's user** before it touches the spool (`--run-as`, Linux only).
  The epilog starts it as root because it needs the leaf's password, which is the same for every
  job of the node: a user who had it could read other jobs' events and forge acknowledgements.
  The kernel closes a process that changes its user, so the job's other processes cannot read the
  password from its memory, environment or descriptors. Do not start the forwarder through
  `setpriv`, `su` or `sudo` instead: started with `setpriv`, it stayed readable in our test.
  Where `fs.suid_dumpable` is `1` the kernel does not close it, and the forwarder refuses to start.
- **The user must be able to read `NOVAFABRIC_SPOOL_NATS_CA`** (`local.crt` is mode `0644` above;
  the directories that lead to it need `x` for others). Otherwise the spool is kept.
- **An event is the claim of the user who wrote it.** Its `run_id`, and everything else in it, can
  be invented by that user. The stream does not record which user sent it.
- A job requeued on the same node finds its spool again and goes on writing to it. Each task of a
  job array has a job id, and so a spool, of its own. If the user has been removed from the node by
  the time the job ends, the drain runs with their number and no groups.
- Keep the base (§3) outside `/tmp`, on a file system that jobs may fill
  ([Keep spools off Slurm's disk](#keep-spools-off-slurms-disk)). Others need `x` on it and on every directory above it (mode `0711` is enough), or the job cannot reach its
  spool; the prolog warns when that is missing.
- A user can mount a file system of their own on the spool (FUSE), which can claim any owner and
  need not answer. The scripts look at the directory for at most 6 s, and leave it alone when it is
  on another device than the base. A process that hangs in such a mount cannot be killed; the epilog
  goes on without it, and logs a forwarder that is still there. It ends with the mount.
- The forwarder of another user takes at most 192 MiB of memory on top of what it starts with (Linux
  4.7 or newer), because it is outside the job's memory limit. In a build with cgo (what `go build`
  makes when a C compiler is there) the stacks of new threads count too: with a stack limit far above
  8 MB (`ulimit -s`) it can end with exit `2`. The epilog sets 8 MB; by hand, do the same or build
  with `CGO_ENABLED=0`. It does not drain a spool of more than 500,000 files: it exits `1`
  and keeps them. Move them, oldest first, into new directories of at most that number, owned by the
  same user, and drain these one after the other.
- When the prolog cannot make a safe spool it says why (see [Messages](#messages)), and the job starts without one.
  Only root can create a directory in the base, so the job then has nowhere there to write events.

To drain what is left in a spool, as root with the settings of `epilog.env`:

```bash
set -a; . /etc/nats/epilog.env; set +a
/opt/novafabric/bin/novafabric-spool-forwarder --drain-until-empty \
  --spool /var/spool/novafabric-jobs/4242 \
  --run-as "$(id -u alice):$(id -G alice | tr ' ' ',')"
```

Leave `--run-as` out only for a directory that belongs to root, which an earlier prolog made.

The epilog drains the job's spool before it stops the leaf: it runs the forwarder with
`--drain-until-empty`, bounded by `NOVAFABRIC_EPILOG_DRAIN_PASSES`,
`NOVAFABRIC_EPILOG_DRAIN_TIMEOUT` and, for a job that is not root's,
`NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES`, and never deletes the spool. If the hub is unreachable or a
limit is reached, the events not yet acknowledged stay in the spool, and the epilog's log says so. The
drain saves its position about once a second, so a drain killed at the limit is not lost work: the
next one goes on from there and sends at most about the last second again. Run the forwarder on it
again before you clear the directory; it is drained when the
forwarder exits `0`. A job killed while it wrote an event can leave a `*.jsonl.staged` file, which a
drain sends only once the file is 5 minutes old; until then the forwarder exits `3`. A forwarder
up to v0.122.0 exits `0` and does not send that file, so do not clear a directory that holds a
`*.jsonl.staged` or `*.jsonl.tmp` file. An `.unreadable` file
holds events that were **not** sent (see §2e): do not clear it with the directory.

One forwarder drains a spool directory at a time. Keep `NOVAFABRIC_SPOOL_BASE` on a disk local to
the node: the path below it is only the job id, so on shared storage all nodes of a job use one
directory. Their epilogs then run one drain; the others find the spool locked, log "another
forwarder is draining spool" and leave it. The Lustre path has the node name in it and does not
share. The lock is a `flock`: on NFS or Lustre it holds between nodes only if the mount supports
that ([which mounts do](../../docs/collector-reference.md#novafabric-spool-forwarder)).

### 2e. What is guaranteed

- The forwarder deletes an event from its spool only after the `NOVA_EVIDENCE` stream in the
  JetStream domain `nova-hub` has acknowledged it, and the hub acknowledges after writing it to
  disk. A hub or network outage, a full or missing stream, a refused subject and a forwarder
  crash all leave the event in the spool.
- A segment whose content the forwarder cannot take is renamed to `*.unreadable`, logged, and
  **not sent**; it is kept until you remove it. A segment it cannot open or read stops the
  forwarder (exit `1`) without passing it. See the spool files in the
  [collector reference](../../docs/collector-reference.md#novafabric-spool-forwarder).
- Delivery is **at least once**, not exactly once. A re-send within the stream's duplicate
  window (2 minutes by default) is stored once; a later one is stored again. Readers tell the
  copies apart by `event_id`.
- The spool is bounded: for `nova capture --emit-spool`, `NOVAFABRIC_SPOOL_MAX_MB` (256 MiB)
  and, with the pure-Python writer, 10 000 undrained events. When it is full during a long
  outage, **new events are dropped**, with a logged warning; the spooled ones are kept.
- When the disk under the spool is full, the forwarder deletes segments the hub has already
  acknowledged to make room for its position file. If other files fill the disk again, it exits
  `1` and sends the last events again after each restart; free some space there.
- The spool writers refuse an event over 1 MiB less 4 KiB, which leaves room for the publish
  headers under the default NATS payload limit. A larger event spooled by an earlier version
  is never acknowledged, so the forwarder stops at it and keeps the spool.
- Each publish waits on a reply subject of its own, with 128 random bits, and counts only the
  acknowledgement that arrives there: an acknowledgement another node has the hub send to this
  node's inbox does not delete an event (§1).
- Not covered: loss of the node's or the hub's disk, and a forged acknowledgement from root on
  the node or from whoever holds its leaf password or key.

### 2f. Upgrading from the earlier open config

Hub, leaf nodes and forwarders change in one window: the old and new sides do not connect to
each other. Stop the publishers first; events sent after the backup stay only on the old hub.

1. Note the old hub's `Store Directory:` log line (the earlier config set none, so it is under
   `/tmp`: do not reboot or recreate the host or container).
2. With the old hub running, back up **every** stream: `nats stream ls`, then
   `nats stream backup <stream> <dir>` for each.
3. Stop the old hub and leave its store in place.
4. Install the new config, certificates and variables (§2c), on nats-server 2.14.10, and start
   it. Its stream list is empty: the new store is `/var/lib/nova-hub`.
5. `nats stream restore <dir>` for each stream, with the operator's `--server`, `--tlsca` and
   `--nkey` as in §2c.
6. A restored stream keeps its old limits. Apply the new ones:
   `nats stream edit <stream> --max-bytes 10GB --discard new --max-age 0 -f`. Check that it shows
   `Retention: Limits` (§2c). `nats stream edit` has no retention option: if it does not, replace it
   with a stream created as in §2c, and keep the backup.
7. **Before touching a leaf node, save its own streams.** An earlier forwarder removed an event
   from its spool once the leaf's stream had it, so that stream may hold the only copy. Stop the
   node's forwarder and, with the old leaf still running:
   `nats --server nats://127.0.0.1:4222 stream ls`, then for each stream
   `nats --server nats://127.0.0.1:4222 stream backup NOVA_EVIDENCE <dir>`. Keep the backup and
   the leaf's store (the `store_dir` in its config, often under the job's spool directory or
   `/tmp`). If the old leaf is no longer running, keep its store: `nats-server -a 127.0.0.1
   -p 4223 -js -sd <store_dir>` serves it again, to read or back up.
8. On each node, make the local certificate and password (§2d), then replace the leaf config
   (remove any `jetstream` block) and the forwarder together. A new forwarder on an old leaf keeps
   its spool, because the old leaf offers no TLS; an old forwarder on an old leaf still loses
   events.

A stream that is not called `NOVA_EVIDENCE`, such as `nova-mycluster-aggregate` from the earlier
guide, can keep its name and subject: set `NOVA_HUB_EVIDENCE_SUBJECT` to it and run forwarders
with `--stream nova-mycluster-aggregate --subject-prefix nova.mycluster`.

An earlier forwarder dropped an event from its spool once the leaf node's own stream had it.
Those the hub did not receive (a subject mismatch, an outage) exist only in that node's store
(step 7), and a new forwarder does not send them. A leaf backup does not merge into the hub:
`nats stream restore` refuses a stream that already exists.

**Rolling back.** If nothing was written to the new hub, stop it and start the old config: its
store was not touched. If something was, back it up from the new hub first. Then start the old
config **on the same nats-server version**, and for each stream check the backup restores (into a
scratch server) before `nats stream rm` removes the old copy and `nats stream restore` replaces
it. A backup taken on nats-server 2.15.3 does not restore on 2.14 or older.

---

## 3. Environment Variables

| Variable | Default | Description |
|---|---|---|
| `NOVAFABRIC_SPOOL_BASE` | `/var/spool/novafabric-jobs` | Base directory for per-job spools. Keep it on a local disk: on shared storage the nodes of a job share one spool (§2d). An absolute path without symbolic links, in which only root can create or rename anything (nor in the directories above it, unless they are sticky like `/tmp`); otherwise it is not used, and jobs run without a spool. The prolog creates it with mode `0711`. The default was `/tmp/novafabric` up to v0.122.0. **Do not set it to a directory in `/tmp`**: any user can take the name first, which leaves the node without spools or, with a file system that never answers mounted there, hangs the prolog; and a job with a private `/tmp` (`job_container/tmpfs`) does not see the spool there. |
| `NOVAFABRIC_HPC_STORAGE` | _(unset)_ | Set to `lustre` to use a Lustre-based spool path instead of local disk. |
| `LUSTRE_SPOOL_PATH` | _(unset)_ | Lustre mount point for spool; required when `NOVAFABRIC_HPC_STORAGE=lustre`. The rules for `NOVAFABRIC_SPOOL_BASE` hold for the path below it. Where root is squashed, the prolog cannot give the spool to the job's user, and the job runs without one. |
| `NOVAFABRIC_EPILOG_FLUSH_TIMEOUT` | `50` | Wall-clock seconds the epilog's stream-info request may take, connect included (capped with `timeout` when the node has it). The whole epilog takes up to this, the drain timeout (40 s) and 43 s: 133 s with the defaults. Keep that below Slurm's `EpilogTimeout` (or `PrologEpilogTimeout`). The name is historical: nothing is flushed. |
| `NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES` | `268435456` | Most bytes of events the epilog's drain sends for one job on one node (256 MiB), if the job is not root's; `0` means no limit. What is over it stays in the spool, and a drain by hand (§2d) sends it. |
| `NOVAFABRIC_HUB_ADDRESS` | `localhost:7422` | The hub's leaf node listener (`host:port`); see §2c. |
| `NOVAFABRIC_CLUSTER_ID` | `local` | Cluster identifier string, embedded in NATS subjects and event envelopes. |
| `NOVASEAL_KMS_ENDPOINT` | _(required in prod)_ | NovaSeal KMS gRPC endpoint for batch signing. |
| `NOVAFABRIC_KMS_LOCAL_WAL` | `0` | Set to `1` for local dev mode (file-based WAL instead of KMS). **Dev-only; not for production.** |
| `NOVAFABRIC_ENV` | `hpc` | Runtime environment label written to `<job id>.conf`. |
| `NOVAFABRIC_ENV_FILE` | `/etc/novafabric/env` | Settings file that `prolog.sh` and `epilog.sh` source when it exists. |

Slurm passes the prolog and epilog none of your variables, so put them in
`/etc/novafabric/env` (root-owned, shell syntax, no secrets). The Ansible playbook writes
that file; a value in it overrides one already set in the environment. A file with a syntax
error is reported ([Messages](#messages)) and ignored. **Experimental:** the playbook has not been run
against a real cluster.

**Moving an existing install out of `/tmp`.** Up to v0.122.0 the base was `/tmp/novafabric`, both as
the scripts' default and in the file the playbook writes. Both are now `/var/spool/novafabric-jobs`,
which the prolog creates. A base you set yourself in `/etc/novafabric/env` stays as it is until you
run the playbook again. The epilog looks only in the base that is set when the job ends, so drain the node in Slurm
first (`scontrol update nodename=<node> state=drain reason=novafabric`), run the playbook when no
job is left, and resume the node. Change `NOVAFABRIC_SPOOL_DIR` in job scripts that name the old
path. Nothing moves or removes the old spools. The prolog says so once, when it creates the new base, and
the epilog names what is at `/tmp/novafabric/<job id>` for the job that ends, whoever made it
([Messages](#messages)). Drain each one by hand (§2d) before you remove `/tmp/novafabric`, which a reboot may clear.

### Messages

The outcome of a drain is in `<base>/<job id>.epilog.log`. What the scripts cannot write there, such
as a job that runs without a spool, a base that is not used, or a log that cannot be opened, goes to
syslog with the tag `novafabric`. So does one line for each drain that failed or was killed:

```bash
journalctl -t novafabric     # or: grep novafabric /var/log/syslog
```

This needs `logger` and `timeout` on the node; a syslog that does not answer within 2 s is left out.
The same text goes to stderr, but Slurm logs what a prolog or an epilog prints only at
`SlurmdDebug=debug2` when it exits `0`, as these always do (checked in the sources of Slurm 22.05,
24.05 and 25.05).

### Keep spools off Slurm's disk

The default base, `/var/spool/novafabric-jobs`, is usually on the same file system as Slurm's
`SlurmdSpoolDir` (default `/var/spool/slurmd`). Slurm drains a node when that is full ("SlurmdSpoolDir
is full"), a job can write as much as it likes into its spool, and NovaFabric never deletes one. So
either put `NOVAFABRIC_SPOOL_BASE` on a file system of its own, or set a user quota on that file
system: the files belong to the job's user. Remove spools that were drained. The prolog says once
when both are on one device; the file `.shares-disk-with-slurmd` in the base marks that it did. It
does not see a shared pool behind two devices (Btrfs subvolumes, LVM thin volumes).

---

## 4. Local Dev Mode

For development and integration testing without a real KMS, set:

```bash
export NOVAFABRIC_KMS_LOCAL_WAL=1
```

This enables a file-based signing WAL in the per-job spool directory.
**This mode is for development only and must not be used in production.**
The local WAL does not provide the key isolation, audit trail, or rotation
guarantees of a real KMS (see ADR-0041).

---

## 5. Slurm + Lustre Layout

When `NOVAFABRIC_HPC_STORAGE=lustre`, the per-job spool directory is:

```
${LUSTRE_SPOOL_PATH}/${SLURM_CLUSTER_NAME}/${SLURMD_NODENAME}/${SLURM_JOB_ID}/
```

That directory belongs to the job's user and holds the events (the files are described in the
[collector reference](../../docs/collector-reference.md#novafabric-spool-forwarder)). The files of
the prolog and epilog are next to it and belong to root:

- `<job id>.conf` — per-job config written by the prolog; the job can read it
- `<job id>.hub.pid` — PID of the NATS leaf node process
- `<job id>.hub.log` — leaf node stdout/stderr
- `<job id>.epilog.log` — the outcome of the spool drain, and of one stream-info request for `novafabric-$SLURM_JOB_ID` at job end. The leaf node of this release keeps no JetStream and asks for TLS and a password, which the epilog does not give, so expect the request's error here. The job is not affected, and the forwarder does not depend on it
- `<job id>.kept.<time>.<pid>` — a directory the prolog found under this job's id that was not this user's: from an earlier prolog, or from an earlier job with the same id. It can hold unsent events (§2d)

Nothing here is deleted by NovaFabric. Remove a spool when a drain of it has exited `0`.

**Note:** The spool forwarder reads a spool directory and sends it to the hub stream. The
spool holds an event until the hub has acknowledged it (§2e).

---

## 6. Test Cluster

A 10-leaf + 1-hub + 1-mock-KMS + 1-Kafka reference deployment is available at
`deploy/hpc/test-cluster/docker-compose.yml`. Use it for integration testing:

```bash
cd deploy/hpc/test-cluster
docker compose up -d
```

This rig is for tests only. The published ports (NATS `4222` and `8222`; mock KMS `8443`;
Kafka `9092`) are bound to `127.0.0.1`, because no service in this stack asks for
credentials. The leaf node port (`7422`) is not published: leaf nodes reach the hub by
service name over the Compose network, as the other containers do. The hub and the leaf
nodes run `nats:2.14.10-alpine` with `nats-hub.conf` and `nats-leaf.conf` from that
directory. To reach a port from another machine, use an SSH tunnel
(`ssh -L 4222:127.0.0.1:4222 <docker-host>`). Do not use this file as a model for a real
cluster hub, and do not put real data or keys on it.
