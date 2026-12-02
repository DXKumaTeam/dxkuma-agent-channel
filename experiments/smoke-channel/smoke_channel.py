#!/usr/bin/env python3
"""smoke_channel.py — 最小 MCP "channel" 冒烟服务器（实测包）。

- 能力声明：initialize 应答含 capabilities.experimental["claude/channel"] = {}。
- 事件：后台任务主动发 notifications/claude/channel（固定间隔 tick + 控制文件行触发）。
  注：stdin 已被 JSON-RPC 传输独占，无法再"读 stdin 命令"；控制文件是等价触发机制。
- reply：标准 MCP 工具 (chat_id, text) -> "sent"。
- 日志：全部走 stderr，并镜像到 SMOKE_LOG_FILE(JSONL)。stdout 专供 JSON-RPC。

依赖：mcp<2（本包在 mcp 1.30.0 离线验证；mcp 2.0.0 实现协议修订 2026-07-28，
会改变握手并可能被 v2 runtime 拒绝注册，故封顶 <2）。

环境变量：
  SMOKE_PUSH_INTERVAL  事件间隔秒（默认 15；0=关；首个 reply 到达后自动停止 tick）
  SMOKE_CTL_FILE       控制文件，追加一行即触发一条事件（默认 /tmp/smoke_channel.ctl）
  SMOKE_LOG_FILE       JSONL 日志镜像路径（默认 /tmp/smoke_channel.jsonl）
"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

SERVER_NAME = "smoke-channel"
CHANNEL_METHOD = "notifications/claude/channel"
PUSH_INTERVAL = float(os.environ.get("SMOKE_PUSH_INTERVAL", "15"))
CTL_FILE = os.environ.get("SMOKE_CTL_FILE", "/tmp/smoke_channel.ctl")
LOG_FILE = os.environ.get("SMOKE_LOG_FILE", "/tmp/smoke_channel.jsonl")


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(ev: str, **kw: Any) -> None:
    """一行 JSON 到 stderr（并镜像到文件）。"""
    rec = {"ev": ev, "ts": _utc(), "pid": os.getpid(), **kw}
    line = json.dumps(rec, ensure_ascii=False)
    print(line, file=sys.stderr, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


class ChannelNotification(types.Notification):
    method: str = CHANNEL_METHOD
    params: dict[str, Any]


server = Server(
    SERVER_NAME,
    version="0.1.0",
    instructions="Smoke-test channel server. To reply, call the `reply` tool.",
)

_session: Any = None
_ready: anyio.Event | None = None
_seq = 0
_reply_seen = False


@server.list_tools()
async def _list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="reply",
            description="Send a reply back through the channel (smoke test).",
            inputSchema={
                "type": "object",
                "properties": {
                    "chat_id": {"type": "string"},
                    "text": {"type": "string"},
                },
                "required": ["chat_id", "text"],
            },
        )
    ]


@server.call_tool()
async def _call_tool(name: str, arguments: dict[str, Any]) -> list[types.TextContent]:
    global _reply_seen
    if name != "reply":
        raise ValueError(f"unknown tool: {name!r}")
    _reply_seen = True
    log(
        "reply_received",
        chat_id=arguments.get("chat_id"),
        text=str(arguments.get("text"))[:500],
    )
    return [types.TextContent(type="text", text="sent")]


# ---- 会话句柄捕获 ----------------------------------------------------------
# initialize 由 SDK 的 ServerSession 内部处理，不会进入 request_handlers，
# 因此改在第一个必然到达的请求处（tools/list，其次 tools/call）捕获 ServerSession。
_orig_list_tools = server.request_handlers[types.ListToolsRequest]
_orig_call_tool = server.request_handlers[types.CallToolRequest]


def _capture_session() -> None:
    global _session
    if _session is not None:
        return
    ctx = server.request_context
    _session = ctx.session
    client_params = getattr(ctx.session, "_client_params", None)  # 私有属性，尽力而为
    log(
        "session_captured",
        client_protocol_requested=getattr(client_params, "protocolVersion", None),
    )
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


# ---- 事件发送 --------------------------------------------------------------
async def _push(reason: str) -> None:
    global _seq
    if _session is None:
        log("event_skipped", reason=reason, why="no_session_captured_yet")
        return
    _seq += 1
    content = f"SMOKE-EVENT seq={_seq} ts={_utc()} reason={reason}"
    note = ChannelNotification(
        params={
            "content": content,
            "meta": {
                "seq": str(_seq),
                "ts": _utc(),
                "reason": reason,
                "chat_id": "smoke",
            },
        }
    )
    log("event_send_begin", seq=_seq, reason=reason)
    await _session.send_notification(note)
    log("event_written", seq=_seq, reason=reason, content=content)


async def _interval_loop(ready: anyio.Event) -> None:
    await ready.wait()
    if PUSH_INTERVAL <= 0:
        return
    while True:
        await anyio.sleep(PUSH_INTERVAL)
        if _reply_seen:
            log("tick_stopped", why="first_reply_seen")
            return
        await _push("tick")


async def _ctl_loop(ready: anyio.Event) -> None:
    await ready.wait()
    offset = 0
    while True:
        await anyio.sleep(0.5)
        try:
            if not os.path.exists(CTL_FILE):
                continue
            if os.path.getsize(CTL_FILE) < offset:
                offset = 0  # 文件被重建
            with open(CTL_FILE, "r", encoding="utf-8") as f:
                f.seek(offset)
                data = f.read()
                offset = f.tell()
            for line in data.splitlines():
                if line.strip():
                    await _push(f"ctl:{line.strip()[:60]}")
        except OSError as exc:
            log("ctl_error", error=repr(exc))


async def _ready_watchdog(ready: anyio.Event) -> None:
    waited = 0
    while not ready.is_set():
        await anyio.sleep(10)
        waited += 10
        if ready.is_set():
            return  # 睡眠窗口内已就绪：不记日志（旧版此处会误报一次）
        log("waiting_for_first_request", seconds=waited)


# ---- JSON-RPC 帧转录（握手证据） -------------------------------------------
def _frame_dump(direction: str, item: Any) -> None:
    try:
        if isinstance(item, Exception):
            log(f"{direction}_stream_error", error=repr(item))
            return
        root = item.message.root  # SessionMessage -> JSONRPCMessage -> 具体帧
        data = root.model_dump(by_alias=True, mode="json", exclude_none=True)
        log(
            f"{direction}_frame",
            kind=type(root).__name__,
            data=json.dumps(data, ensure_ascii=False)[:4000],
        )
    except Exception as exc:  # pragma: no cover - 仅诊断用
        log(f"{direction}_unparsed", error=repr(exc), raw=repr(item)[:300])


class _TapReceive:
    """包裹 read_stream：转录每个入站帧后原样透传（含 async with 语义）。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def __aenter__(self) -> "_TapReceive":
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._inner.__aexit__(*exc)

    def __aiter__(self) -> "_TapReceive":
        return self

    async def __anext__(self) -> Any:
        item = await self._inner.__anext__()
        _frame_dump("rx", item)
        return item


class _TapSend:
    """包裹 write_stream：转录每个出站帧后原样送出（含 async with 语义）。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    async def __aenter__(self) -> "_TapSend":
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._inner.__aexit__(*exc)

    async def send(self, item: Any) -> None:
        _frame_dump("tx", item)
        await self._inner.send(item)


async def main() -> None:
    global _ready
    _ready = anyio.Event()
    opts = server.create_initialization_options(
        experimental_capabilities={"claude/channel": {}}
    )
    try:
        from importlib.metadata import version

        mcp_version = version("mcp")
    except Exception:  # pragma: no cover
        mcp_version = "unknown"
    log(
        "start",
        server=SERVER_NAME,
        mcp_version=mcp_version,
        caps_experimental=["claude/channel"],
        protocol_latest=types.LATEST_PROTOCOL_VERSION,
        push_interval=PUSH_INTERVAL,
        ctl_file=CTL_FILE,
        log_file=LOG_FILE,
    )
    async with stdio_server() as (read_stream, write_stream):
        async with anyio.create_task_group() as tg:
            tg.start_soon(_interval_loop, _ready)
            tg.start_soon(_ctl_loop, _ready)
            tg.start_soon(_ready_watchdog, _ready)
            try:
                await server.run(_TapReceive(read_stream), _TapSend(write_stream), opts)
            finally:
                tg.cancel_scope.cancel()
    log("exit")


if __name__ == "__main__":
    anyio.run(main)
