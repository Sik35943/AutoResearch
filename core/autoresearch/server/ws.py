"""Tail committed SQLite events, including writes from the standalone CLI runner."""

import asyncio
import sqlite3

from fastapi import APIRouter, HTTPException, Query, WebSocket, WebSocketDisconnect

from .routes_data import read_events
from .routes_projects import resolve_project

router = APIRouter()


@router.websocket("/ws/projects/{project_id}")
async def stream(websocket: WebSocket, project_id: str, after: int = Query(0, ge=0)):
    try:
        root = await asyncio.to_thread(resolve_project, project_id)
    except HTTPException:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    try:
        while True:
            # Release the connection before awaiting clients. Slow sockets cannot
            # pin WAL snapshots or impede project export.
            batch = await asyncio.to_thread(read_events, root, project_id, after, 128)
            for event in batch:
                await websocket.send_json(event)
                after = event["seq"]
            if len(batch) == 128:
                continue
            try:
                async with asyncio.timeout(0.25):
                    message = await websocket.receive()
                    if message["type"] == "websocket.disconnect":
                        return
            except TimeoutError:
                pass
    except WebSocketDisconnect:
        return
    except (OSError, ValueError, sqlite3.DatabaseError):
        await websocket.close(code=1011)
