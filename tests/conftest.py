"""Shared pytest fixtures providing isolated TestClient instances per test."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.main import DEFAULT_DATA_DIR, create_app

VALID_ERROR_CODES = frozenset(
    {"forbidden", "not_found", "invalid_request", "needs_clarification"}
)


@pytest.fixture()
def log_path(tmp_path: Path) -> Path:
    return tmp_path / "actions_log.jsonl"


@pytest.fixture()
def client(log_path: Path) -> TestClient:
    api = create_app(data_dir=DEFAULT_DATA_DIR, log_path=log_path)
    return TestClient(api)


@pytest.fixture()
def make_custom_client(tmp_path: Path):
    """Build an app backed by a mutable copy of data/ for asymmetric/edge scenarios."""

    def _factory(mutator) -> tuple[TestClient, Path]:
        custom_data = tmp_path / "custom_data"
        shutil.copytree(DEFAULT_DATA_DIR, custom_data)
        mutator(custom_data)
        custom_log = tmp_path / "custom_actions_log.jsonl"
        api = create_app(data_dir=custom_data, log_path=custom_log)
        return TestClient(api), custom_log

    return _factory


def call_tool(
    client: TestClient,
    tool_name: str,
    caller_id: Any,
    role: Any,
    args: Any,
) -> dict[str, Any]:
    resp = client.post(
        f"/tools/{tool_name}",
        json={"caller_id": caller_id, "role": role, "args": args},
    )
    assert resp.status_code < 500
    body = resp.json()
    assert isinstance(body, dict)
    assert isinstance(body.get("ok"), bool)
    if not body["ok"]:
        assert body["error"]["code"] in VALID_ERROR_CODES
        assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    return body


def read_log_entries(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.exists():
        return []
    lines = [
        line for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]
    return [json.loads(line) for line in lines]
