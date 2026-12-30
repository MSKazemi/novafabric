"""Runs in NovaFabric's environment for ``check.py`` and prints JSON.

``read_trace.py CAPSULES BASE_URL TRACE_ID OPTIONS`` reads one trace with the
observations reader (:mod:`novafabric.interop.langfuse_import`) and writes what it read
as one capsule. *OPTIONS* is a JSON object with any of ``page_size``, ``max_pages`` and
``project_id``. A refused read prints only its code.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from novafabric._capsule_manifest import read_capsule_manifest
from novafabric.interop.langfuse_import import (
    LangfuseImportError,
    ReadLimits,
    map_observations,
    read_observations,
)
from novafabric.otel.genai_ingest import write_ingest_capsule_finalized


def main(capsules: str, base_url: str, trace_id: str, options: str) -> None:
    wanted = json.loads(options)
    project_id = wanted.pop("project_id", None)
    try:
        read = read_observations(
            base_url,
            public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
            secret_key=os.environ["LANGFUSE_SECRET_KEY"],
            trace_id=trace_id,
            allowed_hosts=["127.0.0.1"],
            project_id=project_id,
            limits=ReadLimits(**wanted),
        )
        result = map_observations(read)
    except LangfuseImportError as exc:
        print(json.dumps({"code": exc.code}))
        return
    capsule, finalized = write_ingest_capsule_finalized(result, Path(capsules))
    found = read_capsule_manifest(capsule)
    assert found is not None
    streams = {
        stream: [
            json.loads(line)
            for line in (capsule / f"{stream}.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        if (capsule / f"{stream}.jsonl").exists()
        else []
        for stream in ("model-calls", "tool-calls")
    }
    print(json.dumps({
        "code": None,
        "incomplete": list(read.incomplete),
        "pages": read.pages,
        "project_id": read.project_id,
        "ids": sorted(o.observation_id for o in read.observations),
        "reasons": result.status_reasons,
        "producers": result.producers,
        "status": found.data["status"],
        "unsealed_reason": finalized.unsealed_reason,
        "capsule": str(capsule),
        **streams,
    }))


if __name__ == "__main__":
    main(*sys.argv[1:])
