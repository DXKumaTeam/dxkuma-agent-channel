#!/usr/bin/env python3
"""防抖合批缓冲与待批请求表（纯逻辑，不依赖 nonebot——可独立运行自测）。

设计 §5：连发消息在窗口内合并为一个批次，整批全量原文投递（不摘要、不预筛）。
设计 §4：高危动作经监护人批准——待批请求先答生效、超时默认拒绝。
直接运行本文件可看演示自测：uv run python plugins/agent_channel/core.py
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Callable

Flush = Callable[[str, list[str]], Awaitable[None]]


class Debouncer:
    """按 chat 独立计时的防抖合批器。

    feed() 后窗口内再有同 chat 消息则重新计时；窗口静默达时整批交给 flush。
    """

    def __init__(self, window: float, flush: Flush) -> None:
        self._window = window
        self._flush = flush
        self._buffers: dict[str, list[str]] = {}
        self._tasks: dict[str, asyncio.Task] = {}

    def feed(self, chat_id: str, text: str) -> None:
        self._buffers.setdefault(chat_id, []).append(text)
        old = self._tasks.pop(chat_id, None)
        if old is not None:
            old.cancel()
        self._tasks[chat_id] = asyncio.get_running_loop().create_task(
            self._fire(chat_id)
        )

    async def _fire(self, chat_id: str) -> None:
        try:
            await asyncio.sleep(self._window)
        except asyncio.CancelledError:
            return  # 被新消息重置；缓冲留在原处由新任务接管
        batch = self._buffers.pop(chat_id, [])
        self._tasks.pop(chat_id, None)
        if batch:
            await self._flush(chat_id, batch)


# ---------------- 待批请求表（监护人制，设计 §4） ----------------
@dataclass
class PendingApproval:
    """一条等待监护人裁决的高危动作请求。"""

    request_id: str  # CC 生成的短码（小写字母，如 "abcde"）
    chat_id: str  # 触发该动作的聊天（g:群号 / p:QQ号）
    chat_label: str  # 可读的聊天名（推给监护人看）
    sender: str  # 触发回合的发送者（昵称（QQ号）；替代人触发时为空）
    tool_name: str
    description: str
    input_preview: str
    created: float
    deadline: float

    def as_prompt(self) -> str:
        """推给监护人私聊的审批报文（纯文本）。"""
        left = max(0, int(self.deadline - time.time()))
        return (
            "【需要批准】\n"
            f"请求号：{self.request_id}\n"
            f"场合：{self.chat_label}（{self.chat_id}）\n"
            f"触发者：{self.sender or '（未知）'}\n"
            f"动作：{self.tool_name}\n"
            f"说明：{self.description or '（无）'}\n"
            f"预览：{self.input_preview or '（无）'}\n"
            f"回复「#批准 {self.request_id}」或「#拒绝 {self.request_id}」；"
            f"{left} 秒后默认拒绝。"
        )


class ApprovalTable:
    """待批请求登记表：同一请求号只被裁决一次（先答生效）。

    CC 侧同样保证同 ID 只 resolve 一次（request_id 在 Map 里删除），
    这里先删再回调，两层一致。超时默认拒绝由调用方用 wait_for 实现。
    """

    def __init__(self) -> None:
        self._pending: dict[str, PendingApproval] = {}
        self._waiters: dict[str, asyncio.Future[bool]] = {}

    def add(self, req: PendingApproval) -> asyncio.Future[bool]:
        """登记请求，返回等待裁决的 Future（True=允许）。"""
        key = req.request_id.lower()
        fut: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        self._pending[key] = req
        self._waiters[key] = fut
        return fut

    def resolve(self, request_id: str, allow: bool) -> bool:
        """裁决一个请求；不存在或已裁决返回 False（不覆盖先答）。"""
        key = request_id.lower()
        req = self._pending.pop(key, None)
        fut = self._waiters.pop(key, None)
        if req is None or fut is None or fut.done():
            return False
        fut.set_result(allow)
        return True

    def drop(self, request_id: str) -> None:
        """超时/放弃：移出表（Future 由调用方处理）。"""
        key = request_id.lower()
        self._pending.pop(key, None)
        self._waiters.pop(key, None)

    def get(self, request_id: str) -> PendingApproval | None:
        return self._pending.get(request_id.lower())


# ---------------- 自测演示 ----------------
async def _demo() -> None:
    got: list[tuple[str, list[str]]] = []

    async def flush(chat: str, batch: list[str]) -> None:
        got.append((chat, batch))

    d = Debouncer(window=0.3, flush=flush)
    t0 = time.monotonic()
    d.feed("g:1", "第一条")
    await asyncio.sleep(0.1)
    d.feed("g:1", "第二条")  # 重置窗口
    await asyncio.sleep(0.1)
    d.feed("g:1", "第三条")
    d.feed("p:2", "别的聊天")  # 独立计时
    await asyncio.sleep(0.5)

    assert got, "flush 未被调用"
    g1 = next(b for c, b in got if c == "g:1")
    p2 = next(b for c, b in got if c == "p:2")
    assert g1 == ["第一条", "第二条", "第三条"], g1
    assert p2 == ["别的聊天"], p2
    assert len(got) == 2, got  # noqa: PLR2004  # 演示：g:1 与 p:2 各一批
    print(  # noqa: T201  # 演示自测的输出
        f"OK 防抖合批：g:1 合并 {len(g1)} 条、p:2 独立 1 条、"
        f"耗时 {time.monotonic() - t0:.2f}s（窗口 0.3s）"
    )

    # 待批请求表：先答生效、重复裁决无效
    table = ApprovalTable()
    req = PendingApproval(
        request_id="abcde",
        chat_id="g:1",
        chat_label="测试群",
        sender="某人（123456）",
        tool_name="Bash",
        description="echo hi",
        input_preview="echo hi",
        created=time.time(),
        deadline=time.time() + 600,
    )
    fut = table.add(req)
    assert table.resolve("abcde", allow=True), "首次裁决应生效"
    assert not table.resolve("abcde", allow=False), "重复裁决应无效"
    assert fut.result() is True
    assert table.resolve("zzzzz", allow=True) is False, "未知请求号应无效"
    print("OK 待批请求表：先答生效、重复/未知裁决均无效")  # noqa: T201


if __name__ == "__main__":
    asyncio.run(_demo())
