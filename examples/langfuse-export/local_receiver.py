"""A stand-in OTLP/HTTP traces endpoint on loopback. It is NOT Langfuse.

It answers every POST with an empty OTLP success reply and writes the body to the
file you name, so you can read exactly what an export would send.
"""

from __future__ import annotations

import argparse
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

MAX_BODY_BYTES = 4 * 1024 * 1024  # the exporter's own request limit


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="file the last request body is written to")
    parser.add_argument("--port", type=int, default=4318)
    args = parser.parse_args()

    class Handler(BaseHTTPRequestHandler):
        timeout = 5.0

        def do_POST(self) -> None:  # noqa: N802
            length = self.headers.get("Content-Length", "")
            if not (length.isdecimal() and 0 < int(length) <= MAX_BODY_BYTES):
                self.send_error(400)
                return
            args.output.write_bytes(self.rfile.read(int(length)))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *values: object) -> None:
            pass  # request lines and headers may carry credentials

    server = HTTPServer(("127.0.0.1", args.port), Handler)
    sys.stderr.write(f"local_receiver (not Langfuse): http://127.0.0.1:{args.port}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
