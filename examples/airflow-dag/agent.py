"""A synthetic, agent-like script: plan, call a fake tool, answer.

Standard library only. No model, no network, no key. ``--fail`` makes it exit 3
after the tool step, so the Airflow demo has a deliberate failure to record.
"""

from __future__ import annotations

import argparse
import os
import sys

FAILURE_EXIT = 3


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fail", action="store_true", help="exit non-zero on purpose")
    parser.add_argument("--note", default="", help="free text, echoed to stdout")
    args = parser.parse_args(argv)

    print("plan: look up the stock level of one synthetic item")
    print("tool: lookup_stock(item='widget') -> 7")
    if args.note:
        print(f"note: {args.note}")
    token = os.environ.get("DEMO_FAKE_TOKEN")
    if token:
        # Deliberate leak of a made-up credential, to show the capsule redacts it.
        print(f"debug: token={token}")
    if args.fail:
        print("error: deliberate failure requested", file=sys.stderr)
        return FAILURE_EXIT
    print("answer: 7 widgets in stock")
    return 0


if __name__ == "__main__":
    sys.exit(main())
