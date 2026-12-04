"""dxkuma-agent-channel 统一入口（M1b，M2 加权限中继）。

职责（设计 §3.2「统一入口」）：
- 收 OneBot 消息（群/私聊）→ 防抖合批 → 经回环 TCP 投递给该聊天的桥
  （`g:<群号>` / `p:<QQ号>`）；
- 承接桥的连接（register → 登记 chat_id；reply → 经 OneBot API 发回对应聊天）；
- 权限中继（M2）：桥转来 permission_request → 推给监护人私聊；监护人回
  「#批准 <请求号>」/「#拒绝 <请求号>」→ 先答生效 → 裁决回桥；超时默认拒绝。

配置（env）：
  DXKUMA_INGRESS_HOST（默认 127.0.0.1）  DXKUMA_INGRESS_PORT（默认 8791）
  DXKUMA_DEBOUNCE_WINDOW（默认 0.8，秒）
  DXKUMA_GUARDIANS（逗号分隔的 QQ 号；空=无人可批，全部默认拒绝）
  DXKUMA_APPROVAL_TIMEOUT（默认 600，秒）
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

from .core import ApprovalTable, Debouncer, PendingApproval

HOST = os.environ.get("DXKUMA_INGRESS_HOST", "127.0.0.1")
PORT = int(os.environ.get("DXKUMA_INGRESS_PORT", "8791"))
WINDOW = float(os.environ.get("DXKUMA_DEBOUNCE_WINDOW", "0.8"))
GUARDIANS = {
    int(x) for x in os.environ.get("DXKUMA_GUARDIANS", "").split(",") if x.strip()
}
APPROVAL_TIMEOUT = float(os.environ.get("DXKUMA_APPROVAL_TIMEOUT", "600"))

driver = get_driver()

# chat_id → 桥连接（M1c 将由 daemon 负责会话的生命周期；本层只管"谁在连"）
BRIDGES: dict[str, asyncio.StreamWriter] = {}
# chat_id → 最近一条消息的发送者（审批报文的"触发者"；随事件 meta 下发）
LAST_SENDER: dict[str, str] = {}

matcher = on_message(priority=99, block=False)  # 全量感知：不拦其他插件


def chat_label(chat_id: str) -> str:
    """审批推送里给人看的场合名（群/私聊）。"""
    if chat_id.startswith("g:"):
        return f"群 {chat_id[2:]}"
    if chat_id.startswith("p:"):
        return f"私聊 {chat_id[2:]}"
    return chat_id


def chat_of(event: MessageEvent) -> str:
    if isinstance(event, GroupMessageEvent):
        return f"g:{event.group_id}"
    if isinstance(event, PrivateMessageEvent):
        return f"p:{event.user_id}"
    return f"x:{id(event)}"


@matcher.handle()
async def _on_message(event: MessageEvent) -> None:
    # 监护人指令优先：只认私聊、只认名单内 QQ（防群里冒充）
    if isinstance(event, PrivateMessageEvent) and event.user_id in GUARDIANS:
        text = str(event.message).strip()
        if text.startswith("#批准 ") or text.startswith("#拒绝 "):
            cmd, _, rid = text.partition(" ")
            allow = cmd == "#批准"
            ok = APPROVALS.resolve(rid.strip(), allow)
            logger.info(
                f"[agent_channel] 监护人 {event.user_id} 裁决 "
                f"{rid.strip() or '（空）'} → {'allow' if allow else 'deny'}"
                f"（{'生效' if ok else '无效/过期'}）"
            )
            await _notify_guardian(
                event.user_id,
                f"已{'批准' if allow else '拒绝'} {rid.strip()}"
                if ok
                else f"请求号 {rid.strip()} 无效或已过期",
            )
            return
    # 全量原文（含 CQ 段/媒体占位）；防抖窗口内连发合并为一批
    sender = event.sender.card or event.sender.nickname or str(event.user_id)
    LAST_SENDER[chat_of(event)] = f"{sender}（{event.user_id}）"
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
            "sender": LAST_SENDER.get(chat_id, ""),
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
            elif msg.get("type") == "permission_request":
                asyncio.get_running_loop().create_task(
                    _relay_permission(chat_id, msg)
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


async def _notify_guardian(user_id: int, text: str) -> None:
    """给单个监护人发私聊（审批推送/回执）。"""
    await _send_to_qq(f"p:{user_id}", text)


# ---------------- 权限中继（M2） ----------------
APPROVALS = ApprovalTable()


async def _relay_permission(bridge_chat_id: str | None, msg: dict) -> None:
    """一条 permission_request：登记 → 全体监护人私聊推送 → 等裁决/超时。"""
    rid = str(msg.get("request_id", "")).strip()
    if not rid:
        logger.warning(f"[agent_channel] permission_request 缺 request_id：{msg}")
        return
    now = time.time()
    req = PendingApproval(
        request_id=rid,
        chat_id=bridge_chat_id or "?",
        chat_label=chat_label(bridge_chat_id or "?"),
        sender=str(msg.get("sender", "")),
        tool_name=str(msg.get("tool_name", "")),
        description=str(msg.get("description", "")),
        input_preview=str(msg.get("input_preview", "")),
        created=now,
        deadline=now + APPROVAL_TIMEOUT,
    )
    fut = APPROVALS.add(req)
    prompt = req.as_prompt()
    if GUARDIANS:
        for gid in sorted(GUARDIANS):
            await _notify_guardian(gid, prompt)
    else:
        logger.warning("[agent_channel] 未配置监护人，高危请求将默认拒绝")
    logger.info(
        f"[agent_channel] 待批 {rid}：{req.chat_id} {req.tool_name} "
        f"（{APPROVAL_TIMEOUT:.0f}s 超时）"
    )
    try:
        allow = await asyncio.wait_for(fut, timeout=APPROVAL_TIMEOUT)
    except asyncio.TimeoutError:
        allow = False
        APPROVALS.drop(rid)
        if GUARDIANS:
            for gid in sorted(GUARDIANS):
                await _notify_guardian(gid, f"{rid} 超时，已默认拒绝")
    logger.info(
        f"[agent_channel] 审计：{rid} {req.chat_id} {req.tool_name} "
        f"→ {'allow' if allow else 'deny'}"
    )
    writer = BRIDGES.get(req.chat_id)
    if writer is None:
        logger.warning(f"[agent_channel] {req.chat_id} 桥已断，裁决无法回送")
        return
    try:
        writer.write(
            (
                json.dumps(
                    {
                        "type": "permission_decision",
                        "request_id": rid,
                        "behavior": "allow" if allow else "deny",
                    },
                    ensure_ascii=False,
                )
                + "\n"
            ).encode("utf-8")
        )
        await writer.drain()
    except Exception as exc:  # noqa: BLE001
        logger.warning(f"[agent_channel] 裁决回送失败（{req.chat_id}）：{exc!r}")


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
