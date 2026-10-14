#!/usr/bin/env python3
"""防抖合批缓冲（纯逻辑，不依赖 nonebot——可独立运行自测）。

设计 §5：连发消息在窗口内合并为一个批次，整批全量原文投递（不摘要、不预筛）。
直接运行本文件可看一次演示自测：uv run python plugins/agent_channel/core.py
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable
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


if __name__ == "__main__":
    asyncio.run(_demo())
