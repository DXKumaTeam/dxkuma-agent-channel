#!/usr/bin/env python3
# ruff: noqa: T201  # CLI 工具：控制台输出即其界面
"""会话调控（M1c，设计 §3.2「统一会话调控 daemon」）。

平台无关模块（不 import nonebot，Q8）；M1c 实现最小面：
- prepare_workspace(chat_id)：为聊天准备工作区，生成 .mcp.json（指向桥，
  并以 env 注入 DXKUMA_CHAT_ID——§9-3 的会话↔channel 绑定载体）；
- ensure_session(chat_id)：工作区就绪后确保 tmux 常驻会话在跑（不存在则新建并
  在其中启动 CC）。

环境变量：
  DXKUMA_HOME        家目录根（默认 ~/.kuma）
  DXKUMA_BRIDGE_PY   桥脚本路径（默认：本仓 bridge/channel_server.py）
  DXKUMA_BRIDGE_PYTHON  桥的 python——默认指向镜像预装 venv
                     （/opt/dxkuma-bridge/venv/bin/python，毫秒级 spawn）；
                     该路径不存在时回落 `uv run --no-project --with "mcp<2"`
  DXKUMA_CLAUDE_CMD  CC 启动命令（默认 claude --dangerously-load-development-channels
                     server:dxkuma-channel）
  DXKUMA_INGRESS_HOST / DXKUMA_INGRESS_PORT  透传给桥（默认 127.0.0.1 / 8791）

CLI：uv run python plugins/agent_channel/daemon.py prepare <chat_id> |
     ensure <chat_id> | list
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HOME = Path(os.environ.get("DXKUMA_HOME", str(Path.home() / ".kuma")))
_DEFAULT_BRIDGE = Path(__file__).resolve().parents[2] / "bridge" / "channel_server.py"
BRIDGE_PY = Path(os.environ.get("DXKUMA_BRIDGE_PY", str(_DEFAULT_BRIDGE)))
BRIDGE_PYTHON = os.environ.get(
    "DXKUMA_BRIDGE_PYTHON", "/opt/dxkuma-bridge/venv/bin/python"
)
CLAUDE_CMD = os.environ.get(
    "DXKUMA_CLAUDE_CMD",
    "claude --dangerously-load-development-channels server:dxkuma-channel",
)
INGRESS_HOST = os.environ.get("DXKUMA_INGRESS_HOST", "127.0.0.1")
INGRESS_PORT = os.environ.get("DXKUMA_INGRESS_PORT", "8791")

SESSION_PREFIX = "kuma-"


def session_name(chat_id: str) -> str:
    return SESSION_PREFIX + hashlib.sha1(chat_id.encode("utf-8")).hexdigest()[:10]


def workspace_dir(chat_id: str) -> Path:
    return HOME / "chats" / chat_id.replace(":", "_")


def prepare_workspace(chat_id: str) -> Path:
    """准备（幂等）工作区与 .mcp.json，返回工作区路径。"""
    ws = workspace_dir(chat_id)
    ws.mkdir(parents=True, exist_ok=True)
    env = {
        "DXKUMA_CHAT_ID": chat_id,
        "DXKUMA_INGRESS_HOST": INGRESS_HOST,
        "DXKUMA_INGRESS_PORT": INGRESS_PORT,
    }
    if Path(BRIDGE_PYTHON).exists():
        # 镜像预装的桥专用 venv（毫秒级 spawn；由 silly_mcnulty 构建）
        server: dict = {"command": BRIDGE_PYTHON, "args": [str(BRIDGE_PY)], "env": env}
    else:
        # 回落 uv 临时环境（无缓存/未预热时可能超 CC 的 MCP 启动超时）
        server = {
            "command": "uv",
            "args": [
                "run",
                "--no-project",
                "--with",
                "mcp<2",
                "python",
                str(BRIDGE_PY),
            ],
            "env": env,
        }
    mcp = {"mcpServers": {"dxkuma-channel": server}}
    (ws / ".mcp.json").write_text(
        json.dumps(mcp, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    return ws


def session_running(name: str) -> bool:
    return (
        subprocess.run(
            ["tmux", "has-session", "-t", name], capture_output=True, check=False
        ).returncode
        == 0
    )


def ensure_session(chat_id: str) -> dict:
    """确保该聊天的 tmux 常驻会话在跑（不存在则新建并启动 CC）。"""
    ws = prepare_workspace(chat_id)
    name = session_name(chat_id)
    if session_running(name):
        return {
            "chat_id": chat_id,
            "session": name,
            "workspace": str(ws),
            "created": False,
        }
    if shutil.which("tmux") is None:
        raise RuntimeError(  # noqa: TRY003
            "tmux 不可用（M1c 的会话托管依赖 tmux；开发机请在容器/服务器侧验证）"
        )
    subprocess.run(["tmux", "new-session", "-d", "-s", name, "-c", str(ws)], check=True)
    subprocess.run(["tmux", "send-keys", "-t", name, CLAUDE_CMD, "Enter"], check=True)
    return {"chat_id": chat_id, "session": name, "workspace": str(ws), "created": True}


def list_sessions() -> list[str]:
    out = subprocess.run(
        ["tmux", "list-sessions", "-F", "#S"],
        capture_output=True,
        text=True,
        check=False,
    )
    if out.returncode != 0:
        return []
    return [s for s in out.stdout.splitlines() if s.startswith(SESSION_PREFIX)]


def _main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "prepare":
        ws = prepare_workspace(sys.argv[2])
        print(f"workspace ready: {ws}")
    elif cmd == "ensure":
        print(json.dumps(ensure_session(sys.argv[2]), ensure_ascii=False, indent=2))
    elif cmd == "list":
        print(json.dumps(list_sessions(), ensure_ascii=False))
    else:
        print(__doc__)


if __name__ == "__main__":
    _main()
