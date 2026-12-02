# smoke-channel — Python 冒烟 Channel Server 实测包

> 目标：在 **Linux 服务器 + tmux 交互式**环境下验证四件事：
> ① Python MCP server 能否被 Claude Code 注册为 channel；
> ② 事件能否成功注入会话；
> ③ `reply` 工具能否回传；
> ④ 协议修订协商行为（决定 `mcp` 库钉版策略）。
>
> 配套参考材料见 `notes/`（claude-comms 拆解 / 官方规范核对 / fakechat 结构）。
> 以下路径以 `/opt/smoke` 为例，可自行更改。

## 0. 环境预检（只读）

```bash
claude --version                    # 需要 v2.1.80+；行为分界在 v2.1.211 / v2.1.234（本机参考 2.1.293）
tmux -V && uv --version && python3 --version
claude --help | grep -i channel; echo "exit=$?"   # 预览期两个 flag 不在 --help 里，属正常
claude -p "ok" >/dev/null && echo "API/认证通畅"    # 自定义 API 环境先确认能正常对话
```

- 自定义 API（base_url 网关）环境：这是本测试的**关键变量之一**——channel 门禁在此环境是否放行，正是要验证的。
- claude 版本低于 v2.1.80 时先升级。

## 1. 版本策略（为什么钉 `mcp<2`）

- `mcp` 2.0.0 挪走了 `mcp.server.fastmcp`（FastMCP 迁移），并实现协议修订 `2026-07-28`——v2 runtime 会**拒绝注册协商该修订的 channel server**（官方原文，见 `notes/spec-notes.md` §4）。
- 钉 `mcp<2`（离线解析到 **1.30.0**）的握手会请求 `2026-07-28` 但自动降级应答 `2025-11-25`（SDK 的 `SUPPORTED_PROTOCOL_VERSIONS` 不含新修订）——"不支持该修订的 server 走较早握手照常注册"正是我们要测的路径。先例 claude-comms 同样钉 `mcp<2`。
- 已在 mcp 1.30.0 上离线验证：capability 声明 ✓；`tools/list`/`tools/call` reply ✓；tick 与控制文件两条事件路径发出正确帧 ✓；`permission_request` 未知通知被 SDK warning 后丢弃、进程不崩 ✓；stdin EOF 干净退出 ✓。

## 2. 部署

文件清单：

- `/opt/smoke/smoke_channel.py`（本目录同名文件）
- `/opt/smoke/proj/.mcp.json`（由 `mcp.json.example` 复制；`server:` 名 = 其 `mcpServers` 键）
- 证据目录 `/opt/smoke/obs/`；日志镜像 `/tmp/smoke_channel.jsonl`

依赖安装（二选一，方案 A 已离线验证）：

```bash
# A（uv，免建环境）
uv run --no-project --with "mcp<2" python /opt/smoke/smoke_channel.py   # 首次会下载依赖
# B（pip）
python3 -m venv /opt/smoke/.venv && /opt/smoke/.venv/bin/pip install "mcp<2"
```

方案 B 的 `.mcp.json`：`"command": "/opt/smoke/.venv/bin/python", "args": ["/opt/smoke/smoke_channel.py"]`。
用户级替代：把 server 写进 `~/.claude.json` 的 `mcpServers`（须绝对路径）。

## 3. 离线预检（先跑通再上交互；兼作依赖预热）

```bash
printf '%s\n' \
 '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"probe","version":"0"}}}' \
 '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
 '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
| uv run --no-project --with "mcp<2" python /opt/smoke/smoke_channel.py
```

预期：stdout 出两行 JSON 应答（initialize 结果含 `experimental={"claude/channel":{}}`；tools 含 `reply`）。stderr 为 JSONL 日志。

## 4. 操作步骤（tmux）

```bash
mkdir -p /opt/smoke/proj /opt/smoke/obs
# 放好 smoke_channel.py 与 .mcp.json 后：
tmux new-session -d -s smoke -c /opt/smoke/proj
tmux split-window -t smoke -h 'tail -n0 -f /tmp/smoke_channel.jsonl'   # 证据窗格
tmux send-keys -t smoke 'claude --dangerously-load-development-channels server:smoke-channel' Enter
sleep 4; tmux capture-pane -pt smoke -e -S -500 > /opt/smoke/obs/A1.txt
```

观察点（每步先 `capture-pane -pt smoke -e` 存档再按键）：

1. **MCP 同意框**："New MCP server found in this project: smoke-channel" → 选 "Use this MCP server"（选项次序 [待验证]）。
2. **dev channels 全屏警告**：选 "I am using this for local development"（选 Exit 则退出）。按键先试 `tmux send-keys -t smoke Down Enter`；不生效依次试 `j`+Enter、`Tab`+Enter、数字/字母项、`y`（确切按键序列 [待验证]，以捕获原文为准）。该确认是**逐会话**的（"The bypass is per-entry."）。
3. **注册成功信号**：启动横幅 "Channels (experimental) messages from server:smoke-channel inject directly in this session ..."（确切措辞 [待验证]）；会话内 `/mcp` 应可见 smoke-channel（[待验证]）。
4. 首个 tick（默认 15 秒）后，在会话输入："把最近收到的 channel 事件按 seq/ts/reason/来源原样列出"。
5. reply 验证：输入 "调用 mcp__smoke-channel__reply，chat_id=smoke，text=hello-1"（工具暴露名 [待验证]），过权限框后应答应为 "sent"。
   **首个 reply 送达后 tick 自动停止**（日志出现 `ev: tick_stopped`）——此后仅 ctl 手动触发会产生新事件，避免干扰后续观察。
6. 手动触发：`echo probe >> /tmp/smoke_channel.ctl`；需要人工交互时 `tmux attach -t smoke`（分离 `C-b d`）。重启实验用 `exit` 后重发步骤 3 命令。

## 5. 判定标准（证据链，不看"似乎没报错"）

> 教训（claude-comms issue #66）：曾有人跑了约 10 小时以为注入生效，实际 stdio server 从未启动且全无报错——所以以两侧日志交叉对账为准。

| 判定               | 特征                                                                                                                                                                 |
| ------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 已 spawn + 握手    | `/tmp/smoke_channel.jsonl` 出现 `ev=start`、`ev=rx_frame`(initialize，看 `params.protocolVersion` 请求值)、`ev=tx_frame`(initialize 结果，看协商值与 `experimental`) |
| 已注册（服务端侧） | 只能证明"声明了能力 + 连接正常"；正面证据在 CLI 侧（横幅、注入生效）                                                                                                 |
| 投递成功           | `ev=event_written seq=N` 且下一轮会话出现 `<channel source="smoke-channel" seq="N" ...>SMOKE-EVENT seq=N...`（属性形态 [待验证]）；以 seq 交叉对照                   |
| reply 成功         | `ev=reply_received chat_id=... text=...`                                                                                                                             |

## 6. 失败排查

- **无 `start` 行**：未被 spawn。手动跑方案 A 命令看报错；确认同意框已接受；`claude --debug`（stderr 重定向存证据）查 MCP 日志（[待验证]）。
- **有握手日志但无 `session_captured`**：`tools/list` 未到达，MCP 连接异常；对照 `tx_frame` 与 debug 日志。
- **注册失败（无横幅）**：① 查 `tx_frame` 的 initialize 结果 `protocolVersion`：若为 `2026-07-28`，做 §7 对照实验；② 用错入口——`--channels server:smoke-channel`（无 dev）会被 skip（注册判定要求 dev 标记，见 `notes/fakechat.md` §4），记录提示原文；③ 名称不匹配（`.mcp.json` 键名 vs `server:` 名）。
- **注册了但无注入**：先发任意消息（事件"合并到下一轮"投递）；ctl 触发勿早于横幅（竞态）；meta 键含连字符会被静默丢弃（本包键名合规）。
- **reply 无 `reply_received`**：工具未暴露（看注册）或工具名不同（[待验证]）；权限框被拒。

## 7. 协议修订对照实验

```bash
MCP_PROTOCOL_NEGOTIATION=auto   claude --dangerously-load-development-channels server:smoke-channel   # 基线
MCP_PROTOCOL_NEGOTIATION=legacy claude --dangerously-load-development-channels server:smoke-channel   # 对照
```

每组记录 `rx_frame` 请求修订 + `tx_frame` 应答修订 + 注册/投递结果。判读：基线请求 `2026-07-28` → 应答降级 `2025-11-25`（mcp 1.30 行为，已离线验证）且注册成功 ⇒ 降级握手可用；若基线注册失败而 legacy 成功 ⇒ 确认 v2 runtime 修订问题，常驻配置用 legacy。可选第三组：`MCP_SDK_GENERATION=v1|v2`。

## 8. 记录表（跑完回填）

| #   | 检查项       | 触发                              | 成功特征                                           | 结果 | 证据               |
| --- | ------------ | --------------------------------- | -------------------------------------------------- | ---- | ------------------ |
| 1   | 注册         | dev flag 启动                     | 横幅出现；tx 帧含 experimental；`session_captured` |      | obs/A*.txt、log 行 |
| 2   | 投递·tick    | 等待 15s                          | `event_written seq=N`；下一轮可复述同 seq          |      |                    |
| 3   | 投递·ctl     | 追加行到 ctl 文件                 | 同上，reason=ctl:...                               |      |                    |
| 4   | reply        | 让模型调用工具                    | 权限框批准；`reply_received`；模型报 sent          |      |                    |
| 5   | 权限中继     | 未声明（负实验注入 request）      | 无中继流量；SDK warning 丢弃                       |      |                    |
| 6   | 重启·无 flag | 普通 `claude`                     | 无横幅、无注入（server 侧仍 event_written）        |      |                    |
| 7   | 重启·有 flag | 再带 dev flag                     | 同 #1（bypass 逐会话，不持久）                     |      |                    |
| 8   | 协商·auto    | 见 §7                             | 记录请求/应答修订 + 结果                           |      |                    |
| 9   | 协商·legacy  | 见 §7                             | 同上，对照                                         |      |                    |
| 10  | 非 dev 入口  | `--channels server:smoke-channel` | 预期 skip（记录原文提示）                          |      |                    |

## 9. 已知未决点（[待验证] 清单）

- 两处对话框的按键序列与选项次序；横幅确切措辞；`<channel>` 属性形态与 `source` 取值；工具暴露名；`.mcp.json` 的 `env` 是否传入；legacy 对照的具体修订值；v2 runtime 对降级握手（`2025-11-25`）的接受度。
- 目标机 `mcp<2` 解析版本若非 1.30.0 且含 `2026-07-28` 支持，改装 `mcp==1.30.0` 复跑。
- **权限中继（后续实验）**：mcp 1.30 SDK 会丢弃未注册的自定义通知（离线验证过）——将来做 `claude/channel/permission` 需先验证「SDK 自定义通知类 + handler」路线，不行则改走 raw JSON-RPC 变体（参考 claude-comms `channel.py`）。
