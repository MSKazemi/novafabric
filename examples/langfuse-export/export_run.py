"""Send one capsule's call metadata to an OTLP/HTTP JSON traces endpoint.

Langfuse credentials are read from the environment and are sent only to an
``https`` endpoint, so the local receiver never sees them.
"""

from __future__ import annotations

import argparse
import base64
import os
import sys

from novafabric.interop.otlp_export import OtlpExportError, export_capsule


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capsule", help="capsule directory")
    parser.add_argument("endpoint", help="full traces URL; nothing is appended")
    args = parser.parse_args()

    headers: dict[str, str] = {}
    if args.endpoint.startswith("https://"):
        try:
            sign_in = f"{os.environ['LANGFUSE_PROJECT_ID']}:{os.environ['LANGFUSE_SECRET_KEY']}"
        except KeyError as missing:
            print(f"refused: {missing.args[0]} is not set", file=sys.stderr)
            return 2
        # The project id as the user name: Langfuse then refuses a key of another project.
        headers = {
            "Authorization": "Basic " + base64.b64encode(sign_in.encode()).decode(),
            "x-langfuse-ingestion-version": "4",
        }

    try:
        result = export_capsule(args.capsule, args.endpoint, headers=headers)
    except OtlpExportError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    print(
        f"status={result.status} spans_sent={result.spans_sent} "
        f"seal_status={result.seal_status} run_id={result.capsule_run_id}"
    )
    return 0 if result.status == "accepted" else 1


if __name__ == "__main__":
    sys.exit(main())
