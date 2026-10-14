"""dxkuma-agent-channel 统一入口（M1b）。

职责（设计 §3.2「统一入口」）：
- 收 OneBot 消息（群/私聊）→ 防抖合批 → 经回环 TCP 投递给该聊天的桥
  （`g:<群号>` / `p:<QQ号>`）；
- 承接桥的连接（register → 登记 chat_id；reply → 经 OneBot API 发回对应聊天）。

配置（env）：
  DXKUMA_INGRESS_HOST（默认 127.0.0.1）  DXKUMA_INGRESS_PORT（默认 8791）
  DXKUMA_DEBOUNCE_WINDOW（默认 0.8，秒）
"""

from __future__ import annotations

import asyncio
import json
import os
import time

import nonebot
from nonebot import get_driver, logger, on_message
from nonebot.adapters.onebot.v11 import (
    Bot,
    GroupMessageEvent,
    MessageEvent,
    PrivateMessageEvent,
)

from .core import Debouncer

HOST = os.environ.get("DXKUMA_INGRESS_HOST", "127.0.0.1")
PORT = int(os.environ.get("DXKUMA_INGRESS_PORT", "8791"))
WINDOW = float(os.environ.get("DXKUMA_DEBOUNCE_WINDOW", "0.8"))

driver = get_driver()

# chat_id → 桥连接（M1c 将由 daemon 负责会话的生命周期；本层只管"谁在连"）
BRIDGES: dict[str, asyncio.StreamWriter] = {}

matcher = on_message(priority=99, block=False)  # 全量感知：不拦其他插件


def chat_of(event: MessageEvent) -> str:
    if isinstance(event, GroupMessageEvent):
        return f"g:{event.group_id}"
    if isinstance(event, PrivateMessageEvent):
        return f"p:{event.user_id}"
    return f"x:{id(event)}"


@matcher.handle()
async def _on_message(event: MessageEvent) -> None:
    # 全量原文（含 CQ 段/媒体占位）；防抖窗口内连发合并为一批
    DEBOUNCER.feed(chat_of(event), str(event.message))


async def _flush_to_bridge(chat_id: str, batch: list[str]) -> None:
    writer = BRIDGES.get(chat_id)
    if writer is None:
        logger.warning(f"[agent_channel] {chat_id} 无桥连接，丢弃 {len(batch)} 条")
        return
    content = (
        "\n".join(batch)
        if len(batch) == 1
        else "\n".join([f"（连发 {len(batch)} 条）", *batch])
    )
    msg = {
        "type": "event",
        "content": content,
        "meta": {
            "chat_id": chat_id,
            "count": str(len(batch)),
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    }
    writer.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
    await writer.drain()


DEBOUNCER = Debouncer(window=WINDOW, flush=_flush_to_bridge)


# ---------------- 桥侧（TCP 承接） ----------------
async def _handle_bridge(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    peer = writer.get_extra_info("peername")
    chat_id: str | None = None
    try:
        first = await reader.readline()
        reg = json.loads(first.decode("utf-8"))
        if reg.get("type") != "register":
            logger.warning(f"[agent_channel] 非法首包（{peer}）：{reg}")
            return
        chat_id = str(reg.get("chat_id"))
        BRIDGES[chat_id] = writer
        logger.info(
            f"[agent_channel] 桥已登记：{chat_id}（{peer}, pid={reg.get('pid')}）"
        )
        async for line in reader:
            raw = line.strip()
            if not raw:
                continue
            msg = json.loads(raw.decode("utf-8"))
            if msg.get("type") == "reply":
                await _send_to_qq(
                    str(msg.get("chat_id") or chat_id), str(msg.get("text", ""))
                )
            else:
                logger.debug(f"[agent_channel] 桥消息未知类型：{msg.get('type')}")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[agent_channel] 桥连接异常（{chat_id or peer}）：{exc!r}")
    finally:
        if chat_id and BRIDGES.get(chat_id) is writer:
            BRIDGES.pop(chat_id, None)
        writer.close()


async def _send_to_qq(chat_id: str, text: str) -> None:
    bots = nonebot.get_bots().values()
    bot: Bot | None = next(iter(bots), None)
    if bot is None:
        logger.warning("[agent_channel] 无在线 bot，reply 无法送达")
        return
    try:
        if chat_id.startswith("g:"):
            await bot.call_api(
                "send_msg",
                message_type="group",
                group_id=int(chat_id[2:]),
                message=text,
            )
        elif chat_id.startswith("p:"):
            await bot.call_api(
                "send_msg",
                message_type="private",
                user_id=int(chat_id[2:]),
                message=text,
            )
        else:
            logger.warning(f"[agent_channel] 无法识别的 chat_id：{chat_id}")
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[agent_channel] reply 发送失败（{chat_id}）：{exc!r}")


@driver.on_startup
async def _start_bridge_server() -> None:
    server = await asyncio.start_server(_handle_bridge, HOST, PORT)
    _servers.append(server)
    logger.info(f"[agent_channel] 入口已监听 {HOST}:{PORT}（防抖窗口 {WINDOW}s）")


@driver.on_shutdown
async def _stop_bridge_server() -> None:
    for srv in _servers:
        srv.close()
    _servers.clear()


_servers: list[asyncio.AbstractServer] = []
