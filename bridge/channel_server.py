#!/usr/bin/env python3
# ruff: noqa: T201  # CLI/stdio 工具：stderr 日志用 print 是正当形态
"""dxkuma channel server（桥）——CC 的 stdio channel ↔ 统一入口（回环 TCP）。

角色（设计文档 §3.2「各聊天 channel」）：
- **对 CC**：stdio MCP server，被 CC 作为子进程 spawn；
  声明 experimental["claude/channel"]；从入口收到的事件经
  `notifications/claude/channel` 注入；暴露 `reply` 工具供模型回发。
- **对入口**：回环 TCP 客户端（JSON-lines）。连接后 `register`（含 chat_id），此后
  收 `event` 转注入、发 `reply` 回入口；断线自动重连。

环境变量：
  DXKUMA_CHAT_ID       本桥归属的聊天（daemon 起会话时注入；默认 "dev"）
  DXKUMA_INGRESS_HOST  入口地址（默认 127.0.0.1）
  DXKUMA_INGRESS_PORT  入口端口（默认 8791）

依赖：mcp<2（与冒烟包一致；uv run --no-project --with "mcp<2" python channel_server.py）
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

SERVER_NAME = "dxkuma-channel"
CHANNEL_METHOD = "notifications/claude/channel"
PERMISSION_REQUEST_METHOD = "notifications/claude/channel/permission_request"
PERMISSION_METHOD = "notifications/claude/channel/permission"
CHAT_ID = os.environ.get("DXKUMA_CHAT_ID", "dev")
INGRESS_HOST = os.environ.get("DXKUMA_INGRESS_HOST", "127.0.0.1")
INGRESS_PORT = int(os.environ.get("DXKUMA_INGRESS_PORT", "8791"))


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(ev: str, **kw: Any) -> None:
    print(
        json.dumps(
            {"ev": ev, "ts": _utc(), "chat_id": CHAT_ID, **kw}, ensure_ascii=False
        ),
        file=sys.stderr,
        flush=True,
    )


class ChannelNotification(types.Notification):
    method: str = CHANNEL_METHOD
    params: dict[str, Any]


class PermissionNotification(types.Notification):
    """回给 CC 的裁决（notifications/claude/channel/permission）。"""

    method: str = PERMISSION_METHOD
    params: dict[str, Any]


server = Server(
    SERVER_NAME,
    version="0.1.0",
    instructions=(
        "Messages from the QQ chat arrive as "
        '<channel source="dxkuma-channel" chat_id="...">. '
        "Reply with the reply tool, passing the chat_id from the tag."
    ),
)

_session: Any = None
_ready: anyio.Event | None = None
_writer: asyncio.StreamWriter | None = None
# 最近一次注入事件的 meta（审批报文取"触发者"；事件与后续 permission_request
# 属同一回合，CC 的 permission_request 不带触发上下文，由本桥补齐）
_last_meta: dict[str, Any] = {}


# ---------------- CC 侧（MCP） ----------------
@server.list_tools()
async def _list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="reply",
            description="Send a message back to the QQ chat.",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["chat_id", "text"],
            },
            # 工具级"常显"：tool search 开启时豁免延迟化（server 级等价物见
            # .mcp.json 条目的 alwaysLoad；两级都上，防某一级失效）。
            # 注意必须用别名 _meta=（SDK extra=allow，传 meta= 会变成多余的 "meta" 键）
            _meta={"anthropic/alwaysLoad": True},
        )
    ]


@server.call_tool()
async def _call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    if name != "reply":
        raise ValueError(f"unknown tool: {name!r}")  # noqa: TRY003
    ok = await _send_to_ingress(
        {
            "type": "reply",
            "ts": _utc(),
            "chat_id": arguments.get("chat_id", CHAT_ID),
            "text": str(arguments.get("text", "")),
        }
    )
    return [
        types.TextContent(type="text", text="sent" if ok else "ingress-unavailable")
    ]


_orig_list_tools = server.request_handlers[types.ListToolsRequest]
_orig_call_tool = server.request_handlers[types.CallToolRequest]


def _capture_session() -> None:
    global _session  # noqa: PLW0603  # 模块级会话句柄（stdio 单连接，惯例）
    if _session is not None:
        return
    ctx = server.request_context
    _session = ctx.session
    log("session_captured")
    if _ready is not None:
        _ready.set()


async def _list_tools_wrapped(req: Any) -> Any:
    _capture_session()
    return await _orig_list_tools(req)


async def _call_tool_wrapped(req: Any) -> Any:
    _capture_session()
    return await _orig_call_tool(req)


server.request_handlers[types.ListToolsRequest] = _list_tools_wrapped
server.request_handlers[types.CallToolRequest] = _call_tool_wrapped


# ---------------- 权限中继（M2，设计 §4） ----------------
# mcp<2 对未注册的自定义通知会在 Pydantic 校验阶段丢弃（设计 §4 选型问题，
# 2026-12-04 复核 SDK 源码确认：shared/session.py `Failed to validate notification`）。
# 解法：在 read_stream 入口截获 permission_request，转入口侧走监护人流程；
# 裁决经同一条 TCP 回来，由本桥以 notifications/claude/channel/permission 回送 CC。
class _PermissionTap:
    """包裹 read_stream：拦截 permission_request 后吞掉，其余帧原样透传。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def __aenter__(self) -> "_PermissionTap":
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._inner.__aexit__(*exc)

    def __aiter__(self) -> "_PermissionTap":
        return self

    async def __anext__(self) -> Any:
        item = await self._inner.__anext__()
        try:
            root = item.message.root
        except AttributeError:
            return item  # 异常对象等：原样交给 SDK 处理
        if getattr(root, "method", None) == PERMISSION_REQUEST_METHOD:
            params = getattr(root, "params", {}) or {}
            log("permission_request", **params)
            await _send_to_ingress(
                {
                    "type": "permission_request",
                    "ts": _utc(),
                    "chat_id": CHAT_ID,
                    "request_id": str(params.get("request_id", "")),
                    "tool_name": str(params.get("tool_name", "")),
                    "description": str(params.get("description", "")),
                    "input_preview": str(params.get("input_preview", "")),
                    "sender": str(_last_meta.get("sender", "")),
                }
            )
            return await self.__anext__()  # 吞掉：SDK 校验也只会丢弃
        return item


async def _decide(request_id: str, behavior: str) -> None:
    """把监护人裁决回送 CC（request_id 大小写不敏感，CC 侧小写匹配）。"""
    if _session is None:
        log("permission_decision_dropped", why="no_session_captured_yet")
        return
    note = PermissionNotification(
        params={"request_id": request_id, "behavior": behavior}
    )
    log("permission_decision_send", request_id=request_id, behavior=behavior)
    await _session.send_notification(note)


async def _push_event(content: str, meta: dict[str, Any]) -> None:
    if _session is None:
        log("event_skipped", why="no_session_captured_yet")
        return
    _last_meta.clear()
    _last_meta.update(meta)
    note = ChannelNotification(params={"content": content, "meta": meta})
    log("event_send", meta=meta, content=content[:120])
    await _session.send_notification(note)


# ---------------- 入口侧（TCP JSON-lines） ----------------
async def _send_to_ingress(msg: dict[str, Any]) -> bool:
    if _writer is None:
        log("ingress_send_failed", why="not_connected")
        return False
    try:
        _writer.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        await _writer.drain()
        return True  # noqa: TRY300
    except Exception as exc:  # noqa: BLE001
        log("ingress_send_failed", error=repr(exc))
        return False


async def _ingress_loop() -> None:
    global _writer  # noqa: PLW0603
    while True:
        try:
            reader, writer = await asyncio.open_connection(INGRESS_HOST, INGRESS_PORT)
            _writer = writer
            log("ingress_connected", host=INGRESS_HOST, port=INGRESS_PORT)
            await _send_to_ingress(
                {
                    "type": "register",
                    "role": "bridge",
                    "chat_id": CHAT_ID,
                    "ts": _utc(),
                    "pid": os.getpid(),
                }
            )
            async for line in reader:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    log("ingress_bad_line", raw=raw[:200].decode("utf-8", "replace"))
                    continue
                mtype = msg.get("type")
                if mtype == "event":
                    await _push_event(
                        str(msg.get("content", "")), dict(msg.get("meta") or {})
                    )
                elif mtype == "permission_decision":
                    await _decide(
                        str(msg.get("request_id", "")),
                        str(msg.get("behavior", "deny")),
                    )
                elif mtype == "ping":
                    await _send_to_ingress({"type": "pong", "ts": _utc()})
                else:
                    log("ingress_unknown", mtype=mtype)
        except Exception as exc:  # noqa: BLE001
            log("ingress_disconnected", error=repr(exc))
        finally:
            _writer = None
        await asyncio.sleep(3)  # 重连退避


# ---------------- 启动 ----------------
async def main() -> None:
    global _ready  # noqa: PLW0603
    _ready = anyio.Event()
    log("start", ingress=f"{INGRESS_HOST}:{INGRESS_PORT}")
    opts = server.create_initialization_options(
        experimental_capabilities={
            "claude/channel": {},
            "claude/channel/permission": {},
        }
    )
    async with (
        stdio_server() as (read_stream, write_stream),
        anyio.create_task_group() as tg,
    ):
        tg.start_soon(_ingress_task)
        await server.run(
            _PermissionTap(read_stream), write_stream, opts
        )
        tg.cancel_scope.cancel()
    log("exit")


async def _ingress_task() -> None:
    """把 asyncio 的入口循环包进 anyio task group。"""
    await _ingress_loop()


if __name__ == "__main__":
    anyio.run(main)
