"""Server-side topology modules for nova serve --topology (Track C)."""

from typing import Final

#: The WebSocket endpoint of the live topology stream and the subprotocol it speaks.
TDP_STREAM_PATH: Final = "/topology/stream"
TDP_SUBPROTOCOL: Final = "nova-tdp-v1"
