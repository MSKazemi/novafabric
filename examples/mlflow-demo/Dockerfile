# The offline MLflow demo in a container (experimental, not built yet).
#
# Build context is the repository root; compose.yaml beside this file sets it:
#   docker compose -f examples/mlflow-demo/compose.yaml run --rm demo
#
# Images and the installer are pinned as in deploy/docker/Dockerfile.

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

# ── build the wheel of this tree ────────────────────────────────────────────
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS builder
COPY --from=uv /uv /usr/local/bin/uv
WORKDIR /build
COPY pyproject.toml uv.lock README.md ./
COPY src/ src/
COPY alembic/ alembic/
COPY schemas/ schemas/
COPY scripts/pypi_readme_hook.py scripts/pypi_readme_hook.py
COPY scripts/build_stamp_hook.py scripts/build_stamp_hook.py
RUN uv build --wheel --no-sources \
    && uv export --locked --no-hashes --no-emit-project --no-dev -o dist/constraints.txt

# ── install it and run the demo as an ordinary user ─────────────────────────
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=builder /build/dist/ /tmp/dist/
RUN uv pip install --system --no-cache -c /tmp/dist/constraints.txt /tmp/dist/novafabric-*.whl \
    && rm -rf /tmp/dist \
    && useradd --create-home --uid 10001 demo
COPY examples/mlflow-demo/agent.py examples/mlflow-demo/run.py \
    examples/mlflow-demo/simulated_mlflow.py /demo/
USER demo
WORKDIR /home/demo
CMD ["python", "/demo/run.py", "/home/demo/out"]
