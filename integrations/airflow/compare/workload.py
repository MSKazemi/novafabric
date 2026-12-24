"""The synthetic program of every arm: read a stock file, write an answer, or fail.

Standard library only. Each execution appends what really happened to ``--truth``, which no
arm reads; the scores compare the arms' answers with it. The answer holds a random number, so
two executions never write the same bytes.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import subprocess
import sys
from pathlib import Path

FAILURE_EXIT = 3


def digest(path: str) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("--truth", "--task", "--input", "--out"):
        parser.add_argument(name, required=True)
    parser.add_argument("--index", type=int, default=-1)
    parser.add_argument("--shell", action="store_true", help="let `cp` write the answer")
    args = parser.parse_args(argv)

    stock = json.loads(Path(args.input).read_text(encoding="utf-8"))
    read = digest(args.input)
    answer = json.dumps({"stock": stock.get("stock"), "execution": secrets.token_hex(8)})
    print("tool: lookup_stock(item='widget')")
    if args.shell:
        subprocess.run(["sh", "-c", 'printf %s "$1" > "$2"', "sh", answer, args.out], check=True)
    else:
        Path(args.out).write_text(answer, encoding="utf-8")
    error = None if "stock" in stock else f"error: no stock column in {Path(args.input).name}"
    if error:
        print(error, file=sys.stderr)
    status = FAILURE_EXIT if error else 0
    line = json.dumps({
        "task": args.task, "index": args.index, "input_sha256": read,
        "output_sha256": digest(args.out), "exit_code": status, "error_line": error})
    descriptor = os.open(args.truth, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(descriptor, f"{line}\n".encode())
    finally:
        os.close(descriptor)
    return status


if __name__ == "__main__":
    sys.exit(main())
