"""OpenAI-compatible client for the synthetic Ray Serve endpoint (experimental).

    nova capture --output-dir ./runs -- python examples/ray-serve-capture/client.py

Sends one request per scenario (success, error, timeout, stream, cancelled stream) over httpx,
which NovaFabric's wire hook records. No API key, no proxy, loopback only.

``--base-url`` defaults to ``http://127.0.0.1:8100/v1``. Exit codes: 0 every scenario behaved as
expected, 1 one did not, 2 the URL is not loopback, 77 the endpoint is not running.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any
from urllib.parse import urlparse

import httpx

DEFAULT_BASE_URL = "http://127.0.0.1:8100/v1"
TIMEOUT_SECONDS = 10.0
SHORT_TIMEOUT_SECONDS = 0.5


def request_body(model: str, *, stream: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "synthetic demo question"}],
    }
    if stream:
        body["stream"] = True
    return body


def _success(client: httpx.Client) -> str:
    response = client.post("chat/completions", json=request_body("synthetic-ok"))
    return f"http {response.status_code}"


def _error(client: httpx.Client) -> str:
    response = client.post("chat/completions", json=request_body("synthetic-error"))
    return f"http {response.status_code}"


def _timeout(client: httpx.Client) -> str:
    try:
        client.post(
            "chat/completions",
            json=request_body("synthetic-slow"),
            timeout=SHORT_TIMEOUT_SECONDS,
        )
    except httpx.TimeoutException:
        return "timeout"
    return "answered"


def _stream(client: httpx.Client) -> str:
    body = request_body("synthetic-ok", stream=True)
    with client.stream("POST", "chat/completions", json=body) as response:
        # To the end, not to [DONE]: hanging up there is a cancelled request to the server.
        done = "data: [DONE]" in list(response.iter_lines())
    return "complete" if done else "truncated"


def _cancelled(client: httpx.Client) -> str:
    body = request_body("synthetic-ok", stream=True)
    with client.stream("POST", "chat/completions", json=body) as response:
        for _chunk in response.iter_raw():
            return "closed early"
    return "no data"


SCENARIOS: tuple[tuple[str, Callable[[httpx.Client], str], str], ...] = (
    ("success", _success, "http 200"),
    ("error", _error, "http 500"),
    ("timeout", _timeout, "timeout"),
    ("stream", _stream, "complete"),
    ("cancelled-stream", _cancelled, "closed early"),
)


def is_loopback(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synthetic Ray Serve demo client")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    args = parser.parse_args(argv)
    if not is_loopback(args.base_url):
        print("refusing: the demo talks to http://127.0.0.1 only")
        return 2
    failed = False
    # trust_env=False: an ambient HTTP proxy must not carry the loopback request away.
    with httpx.Client(
        base_url=args.base_url.rstrip("/") + "/", timeout=TIMEOUT_SECONDS, trust_env=False
    ) as client:
        for name, scenario, expected in SCENARIOS:
            try:
                outcome = scenario(client)
            except httpx.ConnectError:
                print(f"no endpoint at {args.base_url}: start server.py first")
                return 77
            except httpx.HTTPError as exc:
                outcome = type(exc).__name__
            failed = failed or outcome != expected
            print(f"{name:<17} {outcome} (expected {expected})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
