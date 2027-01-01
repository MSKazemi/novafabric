"""Runs in NovaFabric's environment for ``check.py`` and prints JSON.

``correlate.py BASE_URL OPTIONS`` reads one trace with the observations reader and
correlates it with capsules (:mod:`novafabric.interop.langfuse_correlate`). *OPTIONS* is a
JSON object: ``trace_id``, ``capsules``, and optionally ``max_pages``, ``page_size`` and
``imports`` with ``into``, the OTLP/protobuf requests to import first, their trace ids kept.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from novafabric.interop.langfuse_correlate import TraceSighting, correlate_traces
from novafabric.interop.langfuse_import import ReadLimits, read_observations
from novafabric.otel.genai_ingest import ingest_otlp_protobuf, write_ingest_capsule_finalized


def main(base_url: str, options: str) -> None:
    wanted = json.loads(options)
    capsules = [Path(path) for path in wanted["capsules"]]
    for export in wanted.get("imports", []):
        result = ingest_otlp_protobuf(Path(export).read_bytes())
        if result.genai_spans:
            capsule, _ = write_ingest_capsule_finalized(
                result, Path(wanted["into"]), keep_trace_ids=True
            )
            capsules.append(capsule)
    read = read_observations(
        base_url,
        public_key=os.environ["LANGFUSE_PUBLIC_KEY"],
        secret_key=os.environ["LANGFUSE_SECRET_KEY"],
        trace_id=wanted["trace_id"],
        allowed_hosts=["127.0.0.1"],
        limits=ReadLimits(
            **{key: wanted[key] for key in ("max_pages", "page_size") if key in wanted}
        ),
    )
    report = correlate_traces(capsules, [TraceSighting.of(base_url, read)])
    print(json.dumps({
        "capsules": [str(path) for path in capsules],
        "correlations": [c.model_dump(mode="json") for c in report.correlations],
    }))


if __name__ == "__main__":
    main(*sys.argv[1:])
