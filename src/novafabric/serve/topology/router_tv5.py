"""TV-5 3D Topology REST + WebSocket API."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import Response

from novafabric.serve.allowed_hosts import is_allowed_host, is_own_origin
from novafabric.serve.auth import extract_bearer, token_matches
from novafabric.serve.authz import Scope, resolve_scope, satisfies
from novafabric.serve.stream_auth import StreamAuth, StreamRefusedError, TooManyStreamsError

if TYPE_CHECKING:
    from novafabric.serve.topology.layout_pipeline_3d import LayoutPipeline3D
    from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D

logger = logging.getLogger(__name__)
#: Names what the last grouping or layout could not do; absent when all is well.
TOPOLOGY_PROBLEM_HEADER = "X-Nova-Topology-Problem"
WINDOW_ID_RE = re.compile(r"^[a-z0-9_-]+\Z")


def _nothing_to_release() -> None:
    """A socket on a router without a StreamAuth is not counted."""


def make_tv5_router(
    snapshot_store: "SnapshotStore3D",
    layout_pipeline: "LayoutPipeline3D",
    *,
    token: str,
    start_retention_loop: bool = True,
) -> APIRouter:
    router = APIRouter(prefix="/api/tv5", tags=["tv5"])

    def verify(
        authorization: str | None = Header(default=None),
    ) -> None:
        # The session token *or* an issued token (ADR-0252), exactly like every
        # other serve route. Before audit L26 only the session token matched, so
        # a minted read token passed the app-level scope check (ROUTE_SCOPES
        # classifies these routes `read`) and then got 401 here. The scope check
        # below repeats the app-level one so a router mounted on a bare app is
        # not more permissive than one mounted by `create_app`.
        candidate = extract_bearer(authorization)
        resolved = (
            resolve_scope(candidate, server_token=token) if candidate else None
        )
        if resolved is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="missing or invalid token",
            )
        _subject, held = resolved
        if held is None or not satisfies(held, Scope.read):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="insufficient scope",
            )

    # Track connected WebSocket clients
    _ws_clients: list[WebSocket] = []

    # Start TTL-based retention loop as a background task
    if start_retention_loop:
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                loop.create_task(snapshot_store.start_retention_loop())
        except RuntimeError:
            # No running event loop yet (e.g. during tests); skip.
            pass

    async def _broadcast(message: dict[str, str]) -> None:
        msg = json.dumps(message)
        disconnected: list[WebSocket] = []
        for ws in _ws_clients:
            try:
                await ws.send_text(msg)
            except Exception:  # noqa: BLE001
                disconnected.append(ws)
        for ws in disconnected:
            _ws_clients.remove(ws)

    async def _broadcast_new_snapshot(window_id: str) -> None:
        await _broadcast({"type": "snapshot", "windowId": window_id})

    async def _broadcast_failure() -> None:
        await _broadcast({"type": "layout_failed"})

    layout_pipeline.add_snapshot_callback(_broadcast_new_snapshot)
    layout_pipeline.add_failure_callback(_broadcast_failure)

    @router.get("/live", dependencies=[Depends(verify)])
    async def get_live_info() -> dict[str, Any]:
        """Return current topology info."""
        window_id = layout_pipeline.get_latest_window_id()
        return {
            "windowId": window_id,
            "nodeCount": 0,
            "edgeCount": 0,
            "layoutAgeMs": 0,
        }

    @router.get("/windows", dependencies=[Depends(verify)])
    async def list_windows(
        response: Response,
        from_ts: int = Query(0, alias="from"),
        to_ts: int = Query(9999999999, alias="to"),
    ) -> list[dict[str, Any]]:
        """List available snapshot windows in a time range.

        ``X-Nova-Topology-Problem: layout`` says that the last layout failed, so the
        newest window is older than the graph.
        """
        if layout_pipeline.failed:
            response.headers[TOPOLOGY_PROBLEM_HEADER] = "layout"
        windows = snapshot_store.list_windows()
        return [w for w in windows if from_ts <= w["timestamp"] <= to_ts]

    @router.get("/snapshot/{window_id}", response_model=None, dependencies=[Depends(verify)])
    async def get_snapshot(window_id: str) -> Any:
        """Return topology snapshot as JSON or msgpack bytes."""
        if not WINDOW_ID_RE.match(window_id):
            raise HTTPException(400, "Invalid window_id format")
        snap = snapshot_store.get(window_id)
        if snap is None:
            raise HTTPException(404, detail={"error": "snapshot not found or expired"})
        content_type = snapshot_store.content_type
        if "msgpack" in content_type:
            import msgpack  # type: ignore[import-not-found]

            return Response(
                msgpack.packb(snap, use_bin_type=True),
                media_type="application/msgpack",
            )
        return snap

    @router.websocket("/ws")
    async def tv5_websocket(websocket: WebSocket) -> None:
        """TV-5 WebSocket: server pushes {type: snapshot, windowId} on new layouts."""
        # WebSocket scope bypasses the app's host_header_guard middleware, so the
        # DNS-rebinding check must be replicated here; browsers cannot set headers
        # on WS connects, so they send a stream ticket in the query. A client that
        # can set headers may send the token as Authorization: Bearer instead.
        allowed: frozenset[str] = getattr(websocket.app.state, "allowed_hosts", frozenset())
        if not is_allowed_host(websocket.headers.getlist("host"), allowed) or not is_own_origin(
            websocket.headers.getlist("origin"), websocket.headers.get("host", ""), allowed
        ):
            await websocket.close(code=4403)
            return
        # The app's StreamAuth also takes a single-use ticket; a router mounted
        # on an app without one accepts the token header only.
        stream_auth: StreamAuth | None = getattr(websocket.app.state, "stream_auth", None)
        ws_token = extract_bearer(websocket.headers.get("authorization"))
        release: Callable[[], None] = _nothing_to_release
        stop_watch: Callable[[], None] = _nothing_to_release
        if stream_auth is not None:
            try:
                credential = stream_auth.open(
                    "/api/tv5/ws",
                    token=ws_token,
                    ticket=websocket.query_params.get("ticket"),
                )
                release = stream_auth.reserve(credential)
            except TooManyStreamsError:
                await websocket.close(code=4429)
                return
            except StreamRefusedError:
                await websocket.close(code=4401)
                return
        elif not ws_token or not token_matches(ws_token, token):
            await websocket.close(code=4401)
            return
        try:
            await websocket.accept()
        except BaseException:
            release()
            raise
        if stream_auth is not None:
            # A token that is revoked or expires, or a sign-out, closes this socket (4401).
            stop_watch = stream_auth.watch_socket(websocket, credential)
        _ws_clients.append(websocket)
        try:
            while True:
                data = await websocket.receive_text()
                try:
                    msg = json.loads(data)
                    if msg.get("type") == "subscribe":
                        topology_id = msg.get("topologyId", "default")
                        await websocket.send_text(
                            json.dumps({"type": "subscribed", "topologyId": topology_id})
                        )
                except json.JSONDecodeError:
                    pass
        except WebSocketDisconnect:
            pass
        finally:
            release()
            stop_watch()
            if websocket in _ws_clients:
                _ws_clients.remove(websocket)

    return router
