---
section: Fixed
---

- **A Slurm job can write its own event spool (experimental).** The prolog made the spool for root, so an unprivileged
  job could not write to it. The directory now belongs to the job's user (mode `0700`), and root opens nothing in it:
  the epilog's drain runs as that user, with the new `novafabric-spool-forwarder --run-as`, and the user cannot read
  the NATS password from it. The files of the prolog and epilog moved from the spool to `<base>/<job id>.*`.
  **When upgrading,** replace both scripts and the forwarder together; spools an earlier prolog made are kept and not
  drained. A spool base that others can write to is no longer used, and the epilog can take up to 115 s (was 105 s)
  with the defaults: keep that below `EpilogTimeout`. See `deploy/hpc/README.md`.
