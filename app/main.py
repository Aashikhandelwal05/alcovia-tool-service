"""FastAPI HTTP service exposing Alcovia assistant tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.errors import ToolError
from app.store import DataStore
from app.tools import TOOL_DEFINITIONS, TOOL_HANDLERS
from app.validation import validate_request_envelope

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_LOG_PATH = BASE_DIR / "actions_log.jsonl"


def create_app(
    data_dir: Path | None = None,
    log_path: Path | None = None,
) -> FastAPI:
    """Build and configure the FastAPI tool service."""
    store = DataStore(
        data_dir=data_dir or DEFAULT_DATA_DIR,
        log_path=log_path or DEFAULT_LOG_PATH,
    )

    api = FastAPI(title="Alcovia Assistant Tool Service", version="1.0.0")
    api.state.store = store

    @api.get("/")
    @api.get("/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "service": "alcovia-tool-service",
            "endpoints": ["GET /tools", "POST /tools/{tool_name}", "POST /reset"],
        }

    @api.get("/tools")
    def list_tools() -> dict[str, Any]:
        return {"tools": TOOL_DEFINITIONS}

    @api.post("/reset")
    def reset_state() -> dict[str, Any]:
        store.reset()
        return {"ok": True, "data": {"reset": True}}

    @api.post("/tools/{tool_name}")
    async def call_tool(tool_name: str, request: Request) -> JSONResponse:
        if tool_name not in TOOL_HANDLERS:
            err = ToolError("not_found", f"Unknown tool {tool_name!r}.")
            return JSONResponse(status_code=200, content=err.to_response())

        try:
            payload = await request.json()
        except Exception:
            err = ToolError("invalid_request", "Request body must be valid JSON.")
            return JSONResponse(status_code=400, content=err.to_response())

        try:
            caller_id, role, args = validate_request_envelope(payload)
            data = TOOL_HANDLERS[tool_name](store, caller_id, role, args)
            return JSONResponse(status_code=200, content={"ok": True, "data": data})
        except ToolError as err:
            return JSONResponse(status_code=200, content=err.to_response())

    @api.exception_handler(Exception)
    async def unhandled_exception_handler(
        request: Request, exc: Exception
    ) -> JSONResponse:
        err = ToolError("invalid_request", "Request could not be processed.")
        return JSONResponse(status_code=400, content=err.to_response())

    return api


app = create_app()
