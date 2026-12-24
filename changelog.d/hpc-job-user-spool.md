---
section: Fixed
---

- **A Slurm job can write its own event spool (experimental).** The prolog made the spool for root, so an unprivileged
  job could not write to it. The directory now belongs to the job's user (mode `0700`), and root opens nothing in it:
  the epilog's drain runs as that user, with the new `novafabric-spool-forwarder --run-as`, and the user cannot read
  the NATS password from it. The files of the prolog and epilog moved from the spool to `<base>/<job id>.*`.
  **When upgrading,** replace both scripts and the forwarder together; spools an earlier prolog made are kept and not
  drained. A spool base that others can write to is no longer used, and the epilog can take up to 133 s (was 105 s)
  with the defaults: keep that below `EpilogTimeout`. The epilog sends at most 256 MiB of events per job and node
  (`NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES`; the new forwarder flag is `--max-drain-bytes`); the rest stays in the spool.
  **The default spool base is now `/var/spool/novafabric-jobs`, not `/tmp/novafabric`**, in the scripts and in the
  Ansible playbook: any user could take the old name first. A base you set yourself is kept. Otherwise job scripts
  that name the old path must change, and spools left in `/tmp/novafabric` are kept but not drained: before you
  upgrade, read "Moving an existing install out of `/tmp`" in `deploy/hpc/README.md`.
  The new base is usually on the disk of Slurm's own spool directory, and Slurm drains a node when that is full: use a
  separate file system or a quota ("Keep spools off Slurm's disk" there; the prolog warns once).
- **The Slurm prolog and epilog now tell syslog what went wrong (experimental).** Slurm shows what they print only at
  `debug2`, so a job that ran without a spool went unnoticed. Look for the tag `novafabric`
  (`journalctl -t novafabric`). A drain that failed is named there too. An epilog whose log cannot be opened, for example with no inode left, now drains the
  spool all the same.
- **The spool forwarder no longer trusts the files in a spool (experimental).** It followed links, waited on a FIFO,
  and read a segment or `checkpoint.json` of any size into memory. It now opens regular files only, and reads at most
  16 MiB of events at a time; a larger segment is sent in parts. A link in place of a segment, the checkpoint or the
  lock file is an error (exit `1`), and the file is kept.
  With `--run-as` it also takes at most 192 MiB of memory on top of what it starts with, writes no core file, and refuses a spool of more than
  500,000 files. It no longer lists the whole spool twice for every batch it sends.
