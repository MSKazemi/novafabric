"""Runs in NovaFabric's environment for ``check.py`` and prints JSON.

``ingest.py CAPSULES EXPORT...`` imports recorded OTLP/protobuf requests, one
capsule each, and prints what the imported runs say.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from novafabric.otel.genai_ingest import ingest_otlp_protobuf, write_ingest_capsule


def main(capsules: str, *exports: str) -> None:
    runs = []
    for export in exports:
        result = ingest_otlp_protobuf(Path(export).read_bytes())
        run = {"producers": result.producers, "capsule": None, "calls": []}
        if result.genai_spans:
            capsule = write_ingest_capsule(result, Path(capsules))
            lines = (capsule / "model-calls.jsonl").read_text(encoding="utf-8").splitlines()
            run |= {"capsule": str(capsule), "calls": [json.loads(line) for line in lines]}
        runs.append(run)
    print(json.dumps(runs))


if __name__ == "__main__":
    main(*sys.argv[1:])
