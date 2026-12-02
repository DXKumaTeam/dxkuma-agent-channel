#!/usr/bin/env python3
"""capture_server.py — 最小 Anthropic API mock：记录每个请求的 body（完整原样），供抓取
Claude Code 真实请求（system prompt / tools / messages 全量）。

用法：
    uv run python capture_server.py <输出目录>   # 默认 ./captures，监听 127.0.0.1:8899
    # 另一端：
    ANTHROPIC_BASE_URL=http://127.0.0.1:8899 CLAUDE_CONFIG_DIR=<干净目录> claude -p "hi"

- 只落盘请求 **body**（不记录任何 header，auth 不经手）。
- 回应固定 500（请求已落盘即可；CC 会报错退出，属预期）。
- 每个请求存为 <时间戳>-<路径>.json，同名冲突时自动加序号。
"""

from __future__ import annotations

import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "captures")
OUT.mkdir(parents=True, exist_ok=True)


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        stamp = time.strftime("%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"
        # sanitize：路径里的 ? 等字符是 Windows 非法文件名（Linux 也统一规范化）
        name = (
            re.sub(r"[^A-Za-z0-9._-]+", "_", self.path.strip("/")).strip("_") or "root"
        )
        f = OUT / f"{stamp}-{name}.json"
        f.write_bytes(body)
        print(f"captured {len(body)}B -> {f}", flush=True)
        payload = b'{"type":"error","error":{"type":"api_error","message":"capture-only mock"}}'
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:  # 静音默认日志
        pass


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", 8899), Handler)
    print(f"listening on 127.0.0.1:8899, dumping to {OUT}/", flush=True)
    srv.serve_forever()
