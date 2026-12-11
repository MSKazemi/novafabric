"""Synthetic CPU-only Ray Serve endpoint on 127.0.0.1 (experimental).

    pip install "ray[serve]>=2.61"        # Apache-2.0; NOT a NovaFabric dependency
    python examples/ray-serve-capture/server.py [--port 8100]

Run it OUTSIDE ``nova capture``: the demo records what the client observed, and a server started
under capture could record the same request a second time. No model, no GPU, no API key.

Exits 0 with a skip message when Ray Serve is not installed.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def build_app() -> Any:
    """The Serve application. Imports Ray Serve, so call it only when it is installed."""
    from ray import serve  # type: ignore[import-not-found,unused-ignore]
    from starlette.requests import Request
    from starlette.responses import JSONResponse, StreamingResponse

    sys.path.insert(0, str(HERE))
    import synthetic

    @serve.deployment(num_replicas=1, ray_actor_options={"num_cpus": 1})
    class SyntheticChat:
        async def __call__(self, request: Request) -> Any:
            if request.url.path != "/v1/chat/completions" or request.method != "POST":
                return JSONResponse({"error": {"type": "not_found"}}, status_code=404)
            try:
                payload = await request.json()
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return JSONResponse({"error": {"type": "invalid_request"}}, status_code=400)
            if payload.get("model") == synthetic.MODEL_SLOW:
                await asyncio.sleep(synthetic.SLOW_SECONDS)
            if payload.get("stream") is True:

                async def events() -> AsyncIterator[bytes]:
                    for chunk in synthetic.sse_chunks(payload):
                        yield chunk
                        await asyncio.sleep(synthetic.CHUNK_SECONDS)

                return StreamingResponse(events(), media_type="text/event-stream")
            status, body = synthetic.completion(payload)
            return JSONResponse(body, status_code=status)

    return SyntheticChat.bind()  # type: ignore[attr-defined,unused-ignore]


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthetic Ray Serve endpoint (loopback only)")
    parser.add_argument("--port", type=int, default=8100)
    args = parser.parse_args()
    # Ray sends usage statistics by default; this example sends nothing.
    os.environ["RAY_USAGE_STATS_ENABLED"] = "0"
    try:
        import ray
        from ray import serve
    except ImportError:
        print('Ray Serve is not installed (pip install "ray[serve]"). Skipping cleanly.')
        return 0

    ray.init(
        num_cpus=2,
        include_dashboard=False,
        runtime_env={"env_vars": {"PYTHONPATH": str(HERE)}},
    )
    try:
        serve.start(http_options={"host": "127.0.0.1", "port": args.port})
        serve.run(build_app(), route_prefix="/")
        print(f"synthetic endpoint on http://127.0.0.1:{args.port}/v1 (Ctrl-C to stop)")
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0
    finally:
        serve.shutdown()
        ray.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
