#!/usr/bin/env python3
# ruff: noqa: T201  # 开发工具：控制台输出即其界面
"""dev_ingress.py —— 本地冒烟用的"假入口"：回环 TCP 8791，模拟统一入口行为。

行为：accept 一个桥连接 → 打印 register → 推一条 event（meta 带 chat_id/seq）
→ 等待并打印桥发回的 reply。用于 M1a 本机闭环验证（不依赖 nonebot/QQ/CC）。

用法：uv run python dev_ingress.py [port]
"""

from __future__ import annotations

import asyncio
import json
import sys

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8791


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    peer = writer.get_extra_info("peername")
    print(f"[ingress] bridge connected from {peer}", flush=True)

    # 1) 等 register
    raw = await reader.readline()
    reg = json.loads(raw.decode("utf-8"))
    print(f"[ingress] register: {reg}", flush=True)

    # 2) 推一条事件（先等 2 秒：给"会话捕获"留窗口；真 CC 场景该捕获是瞬时的）
    await asyncio.sleep(2)
    event = {
        "type": "event",
        "content": "DEV-EVENT seq=1 —— 这是假入口注入的第一条消息",
        "meta": {"chat_id": reg.get("chat_id", "dev"), "seq": "1", "reason": "dev"},
    }
    writer.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
    await writer.drain()
    print("[ingress] event pushed", flush=True)

    # 3) 收桥的消息（reply / pong）
    try:
        async for raw in reader:
            msg = json.loads(raw.decode("utf-8"))
            print(f"[ingress] received from bridge: {msg}", flush=True)
            if msg.get("type") == "reply":
                print("[ingress] ✅ REPLY 往返完成（桥 → 入口）", flush=True)
    except Exception as exc:  # noqa: BLE001
        print(f"[ingress] connection closed: {exc!r}", flush=True)
    finally:
        writer.close()


async def main() -> None:
    srv = await asyncio.start_server(handle, "127.0.0.1", PORT)
    print(f"[ingress] listening on 127.0.0.1:{PORT}", flush=True)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
