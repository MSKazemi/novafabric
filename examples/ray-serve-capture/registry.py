"""Write a URL registry that also matches the local demo endpoint (experimental).

    python examples/ray-serve-capture/registry.py OUT.yaml [--port 8100]
    export NOVAFABRIC_URL_REGISTRY="$PWD/OUT.yaml"

A registry override REPLACES the active registry, so this copies every active pattern and adds
one in front of them: ``http://127.0.0.1:<port>/v1/`` (also under ``/receipts``, see
``server.py --receipts``), scheme, host, port and path pinned.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import yaml

from novafabric.capture.hooks._url_registry import (
    UrlRegistry,
    UrlRegistryEntry,
    load_url_registry,
)

SYSTEM = "ray.serve.synthetic"


def demo_registry(port: int) -> UrlRegistry:
    base = load_url_registry()
    entry = UrlRegistryEntry(
        match=rf"^http://127\.0\.0\.1:{int(port)}/(?:receipts/)?v1/",
        match_kind="regex",
        gen_ai_system=SYSTEM,
        notes="Local synthetic Ray Serve demo endpoint.",
    )
    kept = [p for p in base.patterns if p.match != entry.match]
    return UrlRegistry(schema_version=base.schema_version, patterns=[entry, *kept])


def write_registry(path: Path, port: int) -> None:
    data = demo_registry(port).model_dump(exclude_none=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Write the demo URL registry")
    parser.add_argument("out", type=Path)
    parser.add_argument("--port", type=int, default=8100)
    args = parser.parse_args()
    write_registry(args.out, args.port)
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
