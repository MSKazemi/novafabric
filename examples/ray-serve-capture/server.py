"""Synthetic CPU-only Ray Serve endpoint on 127.0.0.1 (experimental).

    pip install "ray[serve]>=2.61"        # Apache-2.0; NOT a NovaFabric dependency
    python examples/ray-serve-capture/server.py [--port 8100] [--receipts DIR]

Run it OUTSIDE ``nova capture``: the demo records what the client observed, and a server started
under capture could record the same request a second time. No model, no GPU, no API key.

``--receipts DIR`` also serves the same application under ``/receipts/v1``, where each
request writes a metadata-only receipt to DIR (``novafabric.adapters.ray_serve``).

Exits 0 with a skip message when Ray Serve is not installed.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def build_app(receipts: Path | None = None, replicas: int = 1) -> Any:
    """The Serve application, with a receipt per request in *receipts* when it is given.

    Imports Ray Serve, so call it only when it is installed.
    """
    from ray import serve  # type: ignore[import-not-found,unused-ignore]
    from starlette.requests import Request
    from starlette.responses import JSONResponse, StreamingResponse

    sys.path.insert(0, str(HERE))
    import synthetic

    class SyntheticChat:
        async def __call__(self, request: Request) -> Any:
            path = request.url.path
            if receipts is not None:
                path = path.removeprefix("/receipts")
            # The plain application, at "/", also gets /receipts/... until Ray Serve's proxy
            # knows that route. It has to refuse: its answer would be one without a receipt.
            if path != "/v1/chat/completions" or request.method != "POST":
                return JSONResponse({"error": {"type": "not_found"}}, status_code=404)
            try:
                payload = await request.json()
            except ValueError:
                payload = None
            if not isinstance(payload, dict):
                return JSONResponse({"error": {"type": "invalid_request"}}, status_code=400)
            if payload.get("model") == synthetic.MODEL_CRASH:
                os._exit(1)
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

    chat: Any = SyntheticChat
    if receipts is not None:
        from novafabric.adapters.ray_serve import capture_request, flush

        class WithReceipts(SyntheticChat):
            @capture_request(
                "synthetic-chat",
                data_dir=receipts,
                request_id=lambda self, request: request.headers.get("x-request-id"),
            )
            async def __call__(self, request: Request) -> Any:
                return await super().__call__(request)

            def __del__(self) -> None:  # Ray Serve calls it before it stops a replica
                flush()

        chat = WithReceipts
    deployment = serve.deployment(num_replicas=replicas, ray_actor_options={"num_cpus": 0.5})
    return deployment(chat).bind()


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthetic Ray Serve endpoint (loopback only)")
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--receipts", type=Path, metavar="DIR")
    parser.add_argument("--replicas", type=int, choices=(1, 2), default=1)
    args = parser.parse_args()
    # Ray sends usage statistics by default; this example sends nothing.
    os.environ["RAY_USAGE_STATS_ENABLED"] = "0"
    # Under "uv run", Ray would start every worker with "uv run" too. The replicas must use this
    # interpreter, and must start where uv is not on the path.
    os.environ.setdefault("RAY_ENABLE_UV_RUN_RUNTIME_ENV", "0")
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
        serve.run(build_app(replicas=args.replicas), name="plain", route_prefix="/")
        if args.receipts is not None:
            app = build_app(args.receipts.resolve(), args.replicas)
            serve.run(app, name="receipts", route_prefix="/receipts")
        # A background shell starts its children with SIGINT ignored, and Python keeps that.
        signal.signal(signal.SIGINT, signal.default_int_handler)
        print(f"synthetic endpoint on http://127.0.0.1:{args.port}/v1 (Ctrl-C to stop)", flush=True)
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0
    finally:
        serve.shutdown()
        ray.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
