# SLURM test bed image: a disposable test fixture, NOT a production deployment.
#
# One image for every node of deploy/hpc/slurm-testbed/docker-compose.yml. The
# role (dbd, controller, compute) is picked at start by entrypoint.sh. SLURM,
# munge and MariaDB come from Ubuntu 24.04's own archive (slurm-wlm 23.11), so
# there is no third-party SLURM image of unknown provenance. Read README.md
# before using it: slurmd runs as root here, which is fine for a throwaway
# fixture and is never how NovaFabric itself is deployed.

# The same uv as deploy/docker/Dockerfile (and CI's setup-uv steps). A named
# stage, so Dependabot reads its tag; scripts/sync_uv_pins.py keeps it equal to
# the runtime image's uv (tag and digest) after a Dependabot bump there.
FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

FROM ubuntu:24.04@sha256:168a88cc61bdd95c8f871e3903d4e0a525e340c2b28a70dadd6d1503ecc7c391 AS node

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8 \
    PYTHONDONTWRITEBYTECODE=1

# slurm-client: sbatch, srun, sacct, scontrol on every node.
# python3 is 3.12 on noble, the interpreter CI runs; uv uses it, never a download.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates \
      munge \
      python3 \
      slurm-client \
      slurmctld \
      slurmd \
      tini \
 && rm -rf /var/lib/apt/lists/*

COPY --from=uv /uv /usr/local/bin/uv

# `nova` submits the jobs and runs pytest. Same uid on every node, as SLURM needs.
RUN groupadd --gid 2000 nova \
 && useradd --uid 2000 --gid 2000 --create-home --shell /bin/bash nova \
 && mkdir -p /etc/slurm /var/spool/slurmctld /var/spool/slurmd /var/log/slurm /run/munge \
 && chown slurm:slurm /var/spool/slurmctld /var/log/slurm

COPY slurm.conf cgroup.conf /etc/slurm/
COPY entrypoint.sh /usr/local/sbin/testbed-entrypoint
RUN chmod 0644 /etc/slurm/slurm.conf /etc/slurm/cgroup.conf \
 && chmod 0755 /usr/local/sbin/testbed-entrypoint

ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/sbin/testbed-entrypoint"]

# The accounting node adds slurmdbd and MariaDB. MariaDB runs in this container and
# slurmdbd reaches it over the local socket with unix_socket authentication, so there
# is no database password anywhere, generated or committed.
FROM node AS dbd

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      mariadb-server \
      slurmdbd \
 && rm -rf /var/lib/apt/lists/*

COPY slurmdbd.conf /etc/slurm/slurmdbd.conf.in
RUN chmod 0644 /etc/slurm/slurmdbd.conf.in
