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
  DXKUMA_PERSONA_DIR 人格素材目录（默认 ~/.kuma/persona）——style.md（output style；
                     frontmatter 的 name 即激活名）/ core.md（红线，以
                     --append-system-prompt-file 注入系统提示词尾部）/ memory.md
                     （记忆层，经工作区 CLAUDE.md @导入）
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
PERSONA_DIR = Path(os.environ.get("DXKUMA_PERSONA_DIR", str(HOME / "persona")))
CC_CONFIG_DIR = Path(os.environ.get("CLAUDE_CONFIG_DIR", str(Path.home() / ".claude")))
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
        # 镜像预装的桥专用 venv（毫秒级 spawn；由本仓 image/ 构建）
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
    # 常显：tool search（若开启）下豁免"MCP 工具延迟化"——reply 始终在首批工具表
    # （.mcp.json 条目 schema 的合法键；工具级等价物为 _meta["anthropic/alwaysLoad"]）
    server["alwaysLoad"] = True
    mcp = {"mcpServers": {"dxkuma-channel": server}}
    (ws / ".mcp.json").write_text(
        json.dumps(mcp, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    _prepare_persona(ws)
    return ws


def _style_name(style_file: Path) -> str | None:
    """读 style.md frontmatter 的 name:（outputStyle 激活名就是它，实测如此）。"""
    try:
        head = style_file.read_text(encoding="utf-8").splitlines()[:12]
    except OSError:
        return None
    for line in head:
        if line.startswith("name:"):
            return line.partition(":")[2].strip().strip("\"'") or None
    return None


def _prepare_persona(ws: Path) -> None:
    """人格装配（幂等；素材缺失则跳过对应层）。

    - 记忆层：ws/CLAUDE.md 骨架（已存在则不覆盖——场合自己的补充保留）；
    - 风格层：style.md → CC 的 output-styles/（符号链接，源始终是 persona 目录——
      CC 的枚举用 --follow 且做链接判定，实测可加载；不再是副本），并把 outputStyle
      键并入 user settings.json（实测：该键只认 user/managed 作用域——项目与
      --settings 均无效——故这是唯一的装配点；单键 merge，不动其它键如 apiKeyHelper）。
    """
    claudemd = ws / "CLAUDE.md"
    if not claudemd.exists():
        claudemd.write_text(
            "# 场合工作区\n\n"
            "长期记忆与人格素材（daemon 生成骨架；本文件可自由扩写，不会被覆盖）：\n\n"
            f"@{PERSONA_DIR / 'memory.md'}\n",
            encoding="utf-8",
        )
    style = PERSONA_DIR / "style.md"
    name = _style_name(style) if style.exists() else None
    if name:
        styles_dir = CC_CONFIG_DIR / "output-styles"
        styles_dir.mkdir(parents=True, exist_ok=True)
        link = styles_dir / "dxkuma.md"
        link.unlink(missing_ok=True)  # 迁移：旧版是拷贝，一并换成链接
        link.symlink_to(style.resolve())
        # CC 的风格表是进程内缓存（allOutputStyles：纯 Map 无 TTL，仅配置失效时清）。
        # 内容变了就强制重写 settings.json 触发 clearOutputStyles，下一回合即重读；
        # 不这么做要等某次无关的配置事件或重启才生效。
        _activate_style(name, force=_style_changed(style, styles_dir / ".style.sha256"))
    else:
        print(f"[daemon] 警告：{style} 缺失或无 frontmatter name，跳过风格层")


def _style_changed(style: Path, stamp: Path) -> bool:
    """style 内容相对上次装配是否变化（跨进程用摘要标记；记录后返回 True）。"""
    digest = hashlib.sha256(style.read_bytes()).hexdigest()
    try:
        old = stamp.read_text(encoding="utf-8").strip()
    except OSError:
        old = ""
    if digest == old:
        return False
    stamp.write_text(digest, encoding="utf-8")
    return True


def _activate_style(name: str, *, force: bool = False) -> None:
    """把 outputStyle 单键并入 user settings.json（幂等；解析失败则不碰文件）。

    force=True 时即使值未变也重写文件——靠 mtime 变化触发 CC 的 settings 监听
    （clearOutputStyles → 风格表失效）。"""
    settings_file = CC_CONFIG_DIR / "settings.json"
    data: dict = {}
    if settings_file.exists():
        try:
            data = json.loads(settings_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            print(f"[daemon] 警告：{settings_file} 解析失败，跳过 outputStyle 装配")
            return
    if data.get("outputStyle") == name and not force:
        return
    data["outputStyle"] = name
    settings_file.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def claude_cmd() -> str:
    """会话实际启动命令 = CLAUDE_CMD +（存在时）红线注入。"""
    cmd = CLAUDE_CMD
    core = PERSONA_DIR / "core.md"
    if core.exists():
        cmd += f" --append-system-prompt-file {core}"
    return cmd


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
    subprocess.run(["tmux", "send-keys", "-t", name, claude_cmd(), "Enter"], check=True)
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
