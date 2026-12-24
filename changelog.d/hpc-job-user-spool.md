---
section: Fixed
---

- **A Slurm job can write its own event spool (experimental).** The directory now belongs to the
  job's user (mode `0700`), the epilog's drain runs as that user (`novafabric-spool-forwarder
  --run-as`), and the epilog sends at most 256 MiB of events per job and node
  (`NOVAFABRIC_EPILOG_DRAIN_MAX_BYTES`). **When upgrading, replace the prolog, the epilog and the
  forwarder together**, and keep the epilog's time (up to 133 s with the defaults) below
  `EpilogTimeout`.
- **The default spool base is now `/var/spool/novafabric-jobs`, not `/tmp/novafabric`**
  (experimental). Job scripts that name the old path must change, and spools left there are kept but
  not drained: before you upgrade, read "Moving an existing install out of `/tmp`" and "Keep spools
  off Slurm's disk" in `deploy/hpc/README.md`.
- **The Slurm prolog and epilog now tell syslog what went wrong (experimental)**: `journalctl -t
  novafabric`.
- **The spool forwarder opens regular files only and reads at most 16 MiB of events at a time
  (experimental).** A link in place of a segment, the checkpoint or the lock file is an error (exit
  `1`), and the file is kept.
