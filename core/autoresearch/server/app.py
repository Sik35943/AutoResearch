"""Loopback-only application. Desktop and browser share the same API and origin."""

import asyncio
import sqlite3
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from zipfile import BadZipFile

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from filelock import Timeout
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware
from yaml import YAMLError

from . import (
    routes_advisor,
    routes_data,
    routes_engine,
    routes_projects,
    routes_system,
    routes_v2,
    ws,
)


class LocalOrigin:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] in {"http", "websocket"}:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            host = headers.get("host", "")
            if (
                origin
                and origin
                not in {f"http://{host}", "http://127.0.0.1:5173", "http://localhost:5173"}
            ) or headers.get("sec-fetch-site") == "cross-site":
                if scope["type"] == "websocket":
                    return await send({"type": "websocket.close", "code": 1008})
                return await PlainTextResponse("Local origin required", 403)(scope, receive, send)
        await self.app(scope, receive, send)


@asynccontextmanager
async def lifespan(app):
    yield
    tasks = list(app.state.jobs.values())
    for runner, task, kind in tasks:
        if kind == "run" and not task.done():
            runner.pause()
    if tasks:
        await asyncio.gather(*(task for _, task, _ in tasks), return_exceptions=True)


def create_app(*, backend=None, static_dir: Path | None = None):
    app = FastAPI(title="AutoResearch", lifespan=lifespan)
    app.state.jobs = {}
    app.state.backend = backend
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://127.0.0.1:5173", "http://localhost:5173"],
        allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Content-Type", "X-AutoResearch-Install"],
    )
    app.add_middleware(LocalOrigin)
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "testserver"]
    )

    async def problem(request: Request, exc: Exception):
        if isinstance(exc, Timeout):
            return JSONResponse({"detail": "This capsule is in use."}, 409)
        if isinstance(exc, FileExistsError):
            return JSONResponse({"detail": "Already exists."}, 409)
        if isinstance(exc, FileNotFoundError):
            return JSONResponse({"detail": "File not found."}, 404)
        return JSONResponse({"detail": str(exc)[:500]}, 400)

    for error in (
        Timeout,
        ValueError,
        FileNotFoundError,
        FileExistsError,
        BadZipFile,
        YAMLError,
        sqlite3.DatabaseError,
    ):
        app.add_exception_handler(error, problem)
    for module in (
        routes_projects,
        routes_system,
        routes_advisor,
        routes_data,
        routes_engine,
        routes_v2,
        ws,
    ):
        app.include_router(module.router)

    if static_dir is None:
        package = Path(__file__).resolve().parents[1]
        static_dir = package / "web_dist"
        if not static_dir.is_dir():
            static_dir = Path(getattr(sys, "_MEIPASS", package.parents[1])) / "web/dist"
    if (static_dir / "index.html").is_file():
        app.mount("/", StaticFiles(directory=static_dir, html=True), name="workbench")
    else:

        @app.get("/")
        def missing_dist():
            return PlainTextResponse(
                "Build the workbench with pnpm --dir web install and pnpm --dir web build", 503
            )

    return app
