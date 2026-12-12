# SPDX-License-Identifier: MulanPSL-2.0
"""Cross-machine Robonix Atlas discovery and MCP Streamable HTTP client helpers."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx

MCP_DEFAULT_CONNECT_TIMEOUT_S = 30.0
MCP_DEFAULT_SSE_READ_TIMEOUT_S = 300.0


def mcp_tool_name(contract_id: str) -> str:
    """Derive the FastMCP tool name matching executor/src/dispatch/mcp.rs."""
    stripped = contract_id.strip("/")
    return stripped.rsplit("/", 1)[-1]


def make_no_proxy_httpx_client(
    headers: dict[str, str] | None = None,
    timeout: httpx.Timeout | None = None,
    auth: httpx.Auth | None = None,
) -> httpx.AsyncClient:
    """Create an httpx.AsyncClient with trust_env=False so HTTP proxies cannot hijack Tailscale IPs."""
    if timeout is None:
        timeout = httpx.Timeout(
            MCP_DEFAULT_CONNECT_TIMEOUT_S,
            read=MCP_DEFAULT_SSE_READ_TIMEOUT_S,
        )
    kwargs: dict[str, Any] = {"timeout": timeout, "trust_env": False}
    if headers is not None:
        kwargs["headers"] = headers
    if auth is not None:
        kwargs["auth"] = auth
    return httpx.AsyncClient(**kwargs)


def decode_mcp_result(result: Any) -> dict[str, Any]:
    """Decode a FastMCP CallToolResult into a Python dictionary."""
    content = getattr(result, "content", None) or []
    texts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if isinstance(text, str) and text.strip():
            texts.append(text)

    if getattr(result, "isError", False):
        msg = " | ".join(texts) or str(getattr(result, "structuredContent", "") or "MCP tool error")
        raise RuntimeError(msg)

    for raw_text in texts:
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed

    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        inner = structured.get("result")
        if isinstance(inner, dict):
            return inner
        return structured

    raise ValueError(f"Unable to decode JSON object from MCP response: texts={texts!r}")


async def call_mcp_capability(
    *,
    consumer_id: str,
    contract_id: str,
    arguments: dict[str, Any],
    provider_id: str = "",
    timeout_s: float = 15.0,
    atlas_client: Any = None,
) -> tuple[str, str, dict[str, Any]]:
    """Discover a capability in Atlas, open a tracked channel, invoke MCP tool, and disconnect."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    from robonix_api import ATLAS, Transport

    atlas = atlas_client if atlas_client is not None else ATLAS

    caps = await asyncio.to_thread(
        atlas.find_capability,
        contract_id=contract_id,
        provider_id=provider_id,
        transport=Transport.MCP,
    )
    if not caps:
        raise LookupError(
            f"No active MCP capability in Atlas for contract_id={contract_id!r}, "
            f"provider_id={provider_id!r}"
        )

    chosen = caps[0]
    channel = await asyncio.to_thread(
        atlas.connect_capability,
        consumer_id=consumer_id,
        provider_id=chosen.provider_id,
        contract_id=contract_id,
        transport=Transport.MCP,
    )

    async def _invoke() -> dict[str, Any]:
        async with streamablehttp_client(
            channel.endpoint,
            timeout=timeout_s,
            httpx_client_factory=make_no_proxy_httpx_client,
        ) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                tool_name = mcp_tool_name(contract_id)
                result = await session.call_tool(tool_name, arguments)
                return decode_mcp_result(result)

    try:
        payload = await asyncio.wait_for(_invoke(), timeout=timeout_s)
        return chosen.provider_id, channel.endpoint, payload
    finally:
        await asyncio.to_thread(channel.close)


async def notify_peer_arrival(
    *,
    consumer_id: str,
    contract_id: str,
    provider_id: str,
    source_robot_id: str,
    task_id: str,
    instruction: str,
    mock_mode: bool,
    pose_x: float,
    pose_y: float,
    pose_yaw: float,
    payload: dict[str, Any],
    timeout_s: float = 15.0,
) -> tuple[str, str, dict[str, Any]]:
    """Invoke peer_receiver/notify_arrival over Atlas + MCP Streamable HTTP."""
    args = {
        "source_robot_id": source_robot_id,
        "task_id": task_id,
        "instruction": instruction,
        "mock_mode": bool(mock_mode),
        "pose_x": float(pose_x),
        "pose_y": float(pose_y),
        "pose_yaw": float(pose_yaw),
        "payload_json": json.dumps(payload, ensure_ascii=False),
    }
    return await call_mcp_capability(
        consumer_id=consumer_id,
        contract_id=contract_id,
        provider_id=provider_id,
        arguments=args,
        timeout_s=timeout_s,
    )
