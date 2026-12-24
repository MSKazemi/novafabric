# NovaFabric — experiment image
# Extras: server (Postgres + FastAPI), serve (dashboard), clickhouse (cost
#         attribution), lineage-kuzu, lineage-migration
#
# Build context must be the repo root:
#   docker build -f deploy/docker/Dockerfile -t novafabric:dev .
#
# Two-stage build: wheel compiled in builder, runtime image stays slim.
#
# Every external input is pinned (#220): each image by version tag AND digest
# (Dependabot's `docker` entry for /deploy/docker bumps both together), and the
# OPA binary by version AND per-architecture sha256 (bumped by hand; see
# docs/ci.md "Pinned build inputs"). tests/docs/test_build_inputs_are_pinned.py
# fails on an image without a digest or a download without a checksum check.

# ── uv, the installer used by both stages ───────────────────────────────────
# A named stage rather than `COPY --from=<image>` so Dependabot sees it: it
# updates `FROM` lines, and this keeps the uv binary on an audited release.
FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# ── stage 1: build wheel ─────────────────────────────────────────────────────
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder

COPY --from=uv /uv /usr/local/bin/uv

WORKDIR /build
# README.md is REQUIRED, not cosmetic: pyproject.toml declares
# `readme = "README.md"`, and hatchling hard-fails the wheel build with
# "OSError: Readme file does not exist" if it is missing from the build
# context. Adding the `readme` field without this COPY broke the image build.
COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
# The wheel force-includes alembic/ as novafabric/migrations/registry (see
# [tool.hatch.build.targets.wheel.force-include]). Without it here the build
# fails with "Forced include not found: /build/alembic" — and the entrypoint's
# `nova db upgrade` would have no migrations to run. Pre-existing breakage: the
# force-include landed on 2026-07-24 without a matching COPY, so this image had
# been unbuildable since then; found independently while verifying ADR-0222.
COPY alembic/ alembic/

# Same story, second time. v0.99.0 added force-includes for the canonical JSON
# Schemas that runtime validators load (BL-037) and again did not add the COPY,
# so this image has been unbuildable since that release with:
#   FileNotFoundError: Forced include not found: /build/schemas/export-manifest.schema.json
# A guard now exists — tests/packaging_metadata/test_dockerfile_force_includes.py
# asserts every force-include source is present in the build context, so a third
# instance fails in the test suite rather than at release time.
COPY schemas/ schemas/
# Third time (v0.106.0): `readme` is dynamic, produced by a hatch metadata hook that
# the backend imports at build time; without it: "Build script does not exist:
# scripts/pypi_readme_hook.py". Guarded by
# test_every_hatch_hook_script_is_copied_into_the_build_context.
COPY scripts/pypi_readme_hook.py scripts/pypi_readme_hook.py
# The wheel-stamping build hook (scripts/build_stamp_hook.py) is imported the same way.
COPY scripts/build_stamp_hook.py scripts/build_stamp_hook.py

# The commit this image is built from. The build context holds no .git, so the release
# workflow passes it (--build-arg NOVA_BUILD_SHA=<commit>); the hook stamps it into the
# wheel, and `nova --version` and /api/version report it. A plain `docker build` without
# the argument is unstamped and reports "unknown". Not an ENV of the runtime image: the
# stamp is inside the installed wheel.
ARG NOVA_BUILD_SHA=""
RUN uv build --wheel --no-sources

# The image's dependencies are the ones uv.lock pins, the set CI tested, not the newest
# PyPI release of each: on 2026-12-04 opentelemetry-api 1.46.0 broke every FastAPI
# request for four hours, and an image built then failed its Helm smoke. `--locked`
# fails the build when uv.lock is out of date with pyproject.toml.
ARG NOVA_IMAGE_EXTRAS="server,serve,clickhouse,lineage-kuzu,lineage-migration"
RUN set -eu; \
    set --; \
    for extra in $(echo "$NOVA_IMAGE_EXTRAS" | tr ',' ' '); do set -- "$@" --extra "$extra"; done; \
    uv export --locked --no-hashes --no-emit-project --no-dev "$@" -o dist/constraints.txt

# ── stage 2: runtime ─────────────────────────────────────────────────────────
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

COPY --from=uv /uv /usr/local/bin/uv

# pg_isready — entrypoint uses it to wait for Postgres before migrating
# curl — used to download OPA binary below
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client curl \
    && rm -rf /var/lib/apt/lists/*

# OPA (Open Policy Agent) binary — policy evaluation for nova policy test/explain.
# Pinned by version and verified against the sha256 OPA publishes beside each
# release asset (opa_<arch>.sha256), so a substituted download fails the build
# instead of landing in the image. To bump: set OPA_VERSION and copy the two
# values from that release's opa_linux_amd64_static.sha256 and
# opa_linux_arm64_static.sha256. An architecture with no pinned checksum is
# refused rather than given another architecture's binary.
ARG OPA_VERSION=1.23.0
ARG OPA_SHA256_AMD64=5a3fe2aee94c370a5cdf59acca2101e2a48ae17d2cf911d45f0af6cdd3fe4e6a
ARG OPA_SHA256_ARM64=488a597d39a09eb2909663f75d6ab918bcf38cd31a67c4475eb73313938fbd6b
RUN set -eu; \
    case "$(uname -m)" in \
      x86_64)  OPA_ARCH="linux_amd64_static"; OPA_SHA256="${OPA_SHA256_AMD64}" ;; \
      aarch64) OPA_ARCH="linux_arm64_static"; OPA_SHA256="${OPA_SHA256_ARM64}" ;; \
      *) echo "no pinned OPA checksum for architecture $(uname -m)" >&2; exit 1 ;; \
    esac; \
    curl -fsSL --retry 3 -o /tmp/opa \
         "https://github.com/open-policy-agent/opa/releases/download/v${OPA_VERSION}/opa_${OPA_ARCH}"; \
    echo "${OPA_SHA256}  /tmp/opa" | sha256sum -c -; \
    install -m 0755 /tmp/opa /usr/local/bin/opa; \
    rm -f /tmp/opa; \
    opa version

WORKDIR /app

COPY --from=builder /build/dist/ ./dist/
# `clickhouse` added by ADR-0222. clickhouse-connect used to arrive
# unconditionally via [project.dependencies]; now that it is extras-only, the
# image would silently lose ClickHouse cost attribution without naming it here
# — even though the compose `prod` profile runs a ClickHouse container and sets
# NOVA_CLICKHOUSE_URL, which would leave the dashboard CostTab stuck in stub
# mode. duckdb, pyarrow and python-louvain also left core in ADR-0222 but need
# no new extra here: `serve` pins all three (it owns the Live Topology
# Dashboard's cluster store, Arrow ADS encoder and Louvain pass), and
# `lineage-migration` pins pyarrow as well.
ARG NOVA_IMAGE_EXTRAS="server,serve,clickhouse,lineage-kuzu,lineage-migration"
RUN WHL=$(ls dist/novafabric-*.whl) \
    && uv pip install --system --constraint dist/constraints.txt \
       "${WHL}[${NOVA_IMAGE_EXTRAS}]" \
    && rm -rf dist/

# Non-root by default (a standing project anti-pattern rule; found 2026-09-04 as the
# one gap in an otherwise-aligned chain: the Helm chart already pinned
# runAsUser/runAsGroup/fsGroup 1000 while this image defined NO such user and
# owned /data as root, so the chart's pods and this image disagreed about who
# may write the data dirs). uid/gid 1000 here MUST match the chart's
# podSecurityContext -- change them together or not at all.
#
# Bind-mount note: `mkdir -p` in the entrypoint succeeds on any EXISTING
# mounted dir regardless of owner; a host dir owned by another uid surfaces
# as a loud permission error on first write, not silent breakage. Named
# volumes inherit this chown on first use.
#
# The home holds what is user-global (~/.config/novafabric: server.yaml). It is
# created here, with that directory, because Docker would create a missing parent of a
# mounted server.yaml as root.
#
# useradd makes the home 0700. A platform that assigns its own UID (OpenShift) runs it with
# group 0, which then cannot even stat ~/.config/novafabric/server.yaml: the server exits
# with PermissionError, mounted file or not. Group 0 gets read and traverse, others nothing.
# The data directories get group 0 with the owner's rights, or that user could write no
# token, audit log or capsule. A new named volume takes this over; a host directory does not.
RUN groupadd --gid 1000 nova \
    && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/nova --shell /usr/sbin/nologin nova \
    && mkdir -p /data/capsules /data/nova/audit /data/nova/keyring /data/nova/views /data/kuzu \
         /home/nova/.config/novafabric \
    && chown -R nova:nova /data /home/nova \
    && chgrp -R 0 /data && chmod -R g=u /data \
    && chgrp 0 /home/nova && chmod 0750 /home/nova

# Same value as the Compose files and the chart: without it a plain `docker run` keeps
# the server token, keys and server-mode capsules in the container layer, not on a volume.
ENV NOVAFABRIC_HOME=/data/nova

# Three locations do not follow NOVAFABRIC_HOME: the hash-chained audit log
# (~/.local/share/novafabric), the trust keyring (~/.config/novafabric) and the saved views
# (the working directory). In the container layer they are gone when the container is
# replaced. Same values as the Compose files; Compose, the chart and `-e` still win.
ENV NOVAFABRIC_AUDIT_LOG_PATH=/data/nova/audit/audit.jsonl
ENV NOVAFABRIC_KEYRING_DIR=/data/nova/keyring
ENV NOVAFABRIC_VIEWS_DIR=/data/nova/views

COPY deploy/docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

VOLUME ["/data/capsules", "/data/nova", "/data/kuzu"]
EXPOSE 4321

USER nova

ENTRYPOINT ["/entrypoint.sh"]
