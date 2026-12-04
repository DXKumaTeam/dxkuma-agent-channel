# M1d 服务器侧操作指南（最小闭环联调：QQ ↔ 入口 ↔ 桥 ↔ CC）

目标：在服务器容器内跑通 —— **群里发一条消息 → 迪拉熊会话收到 → 自主回复 → 回复出现在群里**。

前置（多数在冒烟阶段已就绪）：UBI10 镜像（`ghcr.io/dxkumateam/dxkuma-agent-channel:latest`）、容器内可用
tmux/CC（镜像自带）、宿主持久化的 `.claude.json`（含 channels 缓存注入——冒烟时已做）、NapCat
（OneBot V11 协议端）、方舟环境变量。

## 0. 取码与落位

```bash
# 服务器上任选目录；仓库在 GRASP 三地（本仓为公开仓）
git clone nostr://dxkuma.bot/relay.ngit.dev/dxkuma-agent-channel /opt/agent-channel
# 之后的更新：git -C /opt/agent-channel pull
```

## 1. 起容器（1Panel WebUI；挂载：仓库 + 配置卷）

（1Panel「创建容器」表单没有 env-file 入口——键值对字段即其等价物；`env_file:` 只属「编排」(compose)
体系。密钥推荐根本不进 env：见 1B。公开仓提示：文中 key 位置均为占位符，真值不得写入本仓任何文件。）

1Panel → 容器 → 创建容器：

- 镜像：`ghcr.io/dxkumateam/dxkuma-agent-channel:latest`
- 命令：`sleep infinity`（保活；入口留空）
- 重启策略：总是
- 端口：`127.0.0.1:18080 → 8080`（仅当 OneBot 端需从容器外连入时；建议只绑本机，宿主端口避开 dxkuma-bot 的 8080）
- 挂载：
  - 宿主目录 `/opt/agent-channel` → `/opt/agent-channel`
  - 卷 `kuma-claude-config` → `/home/kuma/.claude-config`
  - 宿主 `.claude.json`（单文件）→ `/home/kuma/.claude.json`——沿用冒烟那份（channels 缓存已注入）
- 环境变量（方舟 key 不放这里，见 1B）：
  - `ANTHROPIC_BASE_URL` = `https://ark.cn-beijing.volces.com/api/compatible`
    （官方 Messages API 文档示例端点为 `…/api/compatible/v1/messages`，CC 会自行追加 `/v1/messages`；
    文档：https://docs.volcengine.com/docs/ark/messages-api ）
  - `CLAUDE_CODE_MAX_OUTPUT_TOKENS` = `131072`（当前模型输出/思考各 256k；thinking 与回复共享该额度——旧 32k 输出模型的 32000 收敛已放宽）
  - `ANTHROPIC_MODEL` = `<你方舟账号已开通的模型 ID>`（**403 `AccessDenied`（"…do not have access to the requested resource / messages_api"）= 该 Key 对请求的模型无访问权**——首跑实测：没设/设错即 403，换对模型即通；非密钥/端点问题）
  - `ANTHROPIC_DEFAULT_HAIKU_MODEL` = `<后台小任务模型 ID>`（建议一并设；没有小模型就填与主模型相同）
  - `CLAUDE_CODE_MAX_CONTEXT_TOKENS` = `1048576`（1024k 窗口；方舟模型 ID 不在 CC 注册表，不设则按 200k 假设——"Model … isn't recognized · context assumed to be 200k tokens"告警的正解）
  - `MCP_TIMEOUT` = `120000`（毫秒；CC 对 MCP server 启动的容忍，默认 `30000`——桥冷启动超时的保险，见 §2B）
  - `ENABLE_TOOL_SEARCH`（可选；默认不设）：开启会让"未豁免的"MCP 工具走按需检索。**桥条目已内建 `alwaysLoad: true`（reply 常显、不受影响）**——曾经的坑（2026-10-16 实证：开启后全 `mcp__*` 被延迟化、reply 不被调用）已由此修复。若要开启：复测确认工具表里仍有 `mcp__dxkuma-channel__reply`（方舟对 `tool_reference` 的支持仍未验）
  - `DRIVER` = `~fastapi`（仅 OneBot 适配器；dxkuma-bot 的 `~httpx+~websockets` 是 QQ 官方适配器需要，本项目不用）
  - `HOST` = `0.0.0.0`（容器内绑定；OneBot 端连入需要——可达性由网络层收口）
  - `PORT` = `8080`
  - `ONEBOT_V11_ACCESS_TOKEN` = `<给 OneBot 端反向连接用的令牌>`（适配器 2.4.6 的别名名；对应 dxkuma-bot 的 onebot.token；口令级别——不入库、不粘贴）

注（当前模型规格：上下文 1024k / 最大输出 256k / 最大思考 256k）：会话窗口预算=1024k（auto-compact
在该窗口内工作；未识别模型的默认假设只有 200k，务必设 `CLAUDE_CODE_MAX_CONTEXT_TOKENS`）；输出与
思考各 256k——`CLAUDE_CODE_MAX_OUTPUT_TOKENS=131072` 给 thinking+回复留共享额度（不设即默认 128000，
均远低于 256k 上限、无超限风险）。
挂进容器的文件在容器内对 CC 全部可读——`.claude.json` 若含账号凭据，先换最小化副本（须保留缓存
注入，否则门复发）。不要设 `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`（镜像已含 GB_DISK 保险）。

镜像跟 `latest` 通道构建（2026-12-03 = **2.1.335**）：拉取/重建后先在容器内 `claude --version` 核对；
latest 漂移出新版本时按 §5 同口径复验（channels 门、工具表、reply 链路）。

### 1B. 密钥：`apiKeyHelper`（推荐——密钥不进任何 env；本机 2.1.299 已实测）

容器起来后、**§3 首次启动 CC 之前**，1Panel → 容器 → 终端（默认 kuma 身份）执行一次：

```bash
umask 077
read -rsp '方舟 key（不回显）: ' K; printf '%s' "$K" > /home/kuma/.claude-config/ark.key; unset K; echo ok
printf '%s\n' '{"apiKeyHelper": "cat /home/kuma/.claude-config/ark.key"}' > /home/kuma/.claude-config/settings.json
# （settings.json 若已存在且有其他内容，把 apiKeyHelper 这一项手工并进去）
```

原理与实测：CC 调 helper 取认证值——本机（claude 2.1.299 + 本地捕获服务器）实测其输出**同时**以
`x-api-key` 与 `Authorization: Bearer` 两种头发送：官方 Messages API 文档示例用 `x-api-key`，此前
冒烟链路用 Bearer（`ANTHROPIC_AUTH_TOKEN`）——双头对两种校验形态都能命中。密钥由此不进容器 env /
`docker inspect` / 1Panel 表单与库 / shell history。

兜底（首条消息若报认证错）：在 1A 环境变量里补 `ANTHROPIC_AUTH_TOKEN=<方舟 key>`（冒烟已证形式；
官方文档形态对应 `ANTHROPIC_API_KEY`——同一把 key 的两种带头方式，**只设其一**、不要同设），按需
重建容器；其泄露面 = 容器 inspect + 1Panel 库/界面（env-file 同样挡不住 inspect；WebUI 输入不经
shell history）。
（若容器终端为 root 身份，属主可能不对，补：`chown kuma:kuma /home/kuma/.claude-config/ark.key /home/kuma/.claude-config/settings.json`。）

### 1C. CLI 等价（podman/docker，供脚本化参考）

```bash
read -rsp '方舟 key（不回显）: ' ARK_KEY; echo
(umask 077; printf 'ANTHROPIC_AUTH_TOKEN=%s\n' "$ARK_KEY" > ~/.config/kuma/ark.env); unset ARK_KEY
docker run -d --name dxkuma-agent \
  -v /opt/agent-channel:/opt/agent-channel \
  -v kuma-claude-config:/home/kuma/.claude-config \
  -v <宿主 .claude.json 所在目录>:/home/kuma/.claude.json \
  -e ANTHROPIC_BASE_URL=<方舟 Anthropic 兼容端点> \
  --env-file ~/.config/kuma/ark.env \
  -e CLAUDE_CODE_MAX_OUTPUT_TOKENS=32000 \
  ghcr.io/dxkumateam/dxkuma-agent-channel:latest
# 命令行里没有明文（history/粘贴安全）；env-file 挡不住 inspect。
```

## 2. 起入口（OneBot 端反向连入）

（bot 配置项见 §1 环境变量：driver / host / port / onebot_access_token——与 dxkuma-bot 的对应项对齐；
nonebot 原生读取环境变量，无需配置文件；改动 = 改 1Panel 环境变量并重建容器。）

```bash
docker exec -it dxkuma-agent bash
cd /opt/agent-channel

uv run python bot.py          # 首次会自动装依赖
# ✅ 期望日志：
#   Succeeded to load plugin "agent_channel"
#   [agent_channel] 入口已监听 127.0.0.1:8791（防抖窗口 0.8s）
#   （OneBot 端连入后：OneBot V11 | Bot <QQ号> connected）
```

OneBot 端（新号的 NapCat/Lagrange）：加一个**反向 WS** 客户端——与 dxkuma-bot 相同方向（OneBot 端连入 bot）：
`ws://<bot 可达地址>:8080/onebot/v11/ws`，令牌填 `ONEBOT_V11_ACCESS_TOKEN` 的值；
NapCat 与 bot 不在同一 docker 网络时，用 §1 的端口映射 + 宿主可达地址。

## 2B. 桥依赖（新镜像已预装 venv——本步仅旧镜像/兜底需要）

（自 2026-10-15 起构建的镜像预装 `/opt/dxkuma-bridge/venv`（含 `mcp<2`）——daemon 生成的 `.mcp.json`
会**自动优先**直启该 venv 的 python（毫秒级 spawn）。仅当镜像较旧、该 venv 缺失时，才回落
`uv run --no-project --with "mcp<2"`——此时新容器冷下载可能超 CC 的 MCP 启动容忍（默认 30s，
`MCP_TIMEOUT` 可放宽），现象=入口日志"无桥连接，丢弃"且会话里 MCP 启动失败。
注意回落路径下 CC spawn 桥时 cwd=聊天工作区——**吃不到仓库 pyproject 里配的清华源**，需先补用户级镜像再预热。）

```bash
# 旧镜像兜底（容器内，§2 的 shell 里直接跑）：
mkdir -p ~/.config/uv
cat > ~/.config/uv/uv.toml <<'EOF'
[[index]]
url = "https://pypi.tuna.tsinghua.edu.cn/simple"
default = true
EOF

# 预热（第一遍下载依赖、第二遍应秒回；与 CC 的 spawn 共用同一份缓存）
uv run --no-project --with "mcp<2" python -c "import mcp, anyio; print('bridge deps ready')"
```

（若桥曾在超时后放弃过：`tmux kill-session -t kuma-<hash>` 后重跑 §3 的 ensure，让 CC 重新 spawn。）

## 3. 为该聊天起 CC 会话（daemon ensure）

```bash
# 另开一个 exec；chat_id 用群号：g:<群号>
docker exec -it dxkuma-agent bash -lc 'cd /opt/agent-channel && \
  DXKUMA_HOME=/home/kuma/.kuma uv run python plugins/agent_channel/daemon.py ensure "g:<群号>"'
# ✅ 输出 created:true + 工作区路径；该工作区 .mcp.json 已指向桥并注入 DXKUMA_CHAT_ID

# 首次进 CC 会话过两个框（一次性）：
docker exec -it dxkuma-agent bash -lc 'tmux attach -t $(tmux ls | grep kuma- | head -1 | cut -d: -f1)'
#  1) MCP 同意框（"使用此 MCP 服务器"）
#  2) dev 警告框 —— 直接 Enter（默认选中"我正在使用此进行本地开发"）
# 分离：Ctrl-b d
```

## 3B. 权限中继（M2）：监护人审批

高危动作（沙盒外命令、越界写等）的批准请求将推送到**监护人私聊**，监护人回
「#批准 <请求号>」/「#拒绝 <请求号>」，先答生效；超时（默认 600s）默认拒绝。仅私聊、
仅监护人名单内的 QQ 号可裁决（群里发的无效）。

部署前提（三件，缺一请求不会出现）：

1. **feature-flag**：宿主 `.claude.json` 的 `cachedGrowthBookFeatures` 增补
   `"tengu_harbor_permissions": true`（沿用既有 channels 缓存注入，**别动**已有的
   `tengu_harbor: true`）。在**宿主**上改挂载源文件，先备份：

```bash
cp ~/.claude.json ~/.claude.json.bak-m2   # 实际路径按 §1 的挂载源调整
python3 - <<'EOF'
import json, pathlib
p = pathlib.Path.home() / ".claude.json"
d = json.loads(p.read_text())
d.setdefault("cachedGrowthBookFeatures", {})["tengu_harbor_permissions"] = True
p.write_text(json.dumps(d, indent=2))
EOF
```

2. **监护人**：入口容器 env 增 `DXKUMA_GUARDIANS=<QQ号,逗号分隔>`；超时可选用
   `DXKUMA_APPROVAL_TIMEOUT`（秒，默认 600）。改环境变量后重建/重启入口容器，
   让 bot.py 重读。
3. **代码与重启**：`git -C /opt/agent-channel pull` 后，先按 §3 的 `prepare`（其中有
   风格装配），再 `tmux kill-session -t kuma-<hash>`、重跑 `ensure`——**桥是 CC 的子进程**，
   桥代码更新与 flag 都只在 CC 重启后生效（MCP 同意框若复现，Enter 过）。

验证要点（可用「让它在工作区外写个文件」等方式触发）：

- 监护人私聊收到【需要批准】报文（含请求号、场合、触发者、工具、预览）；
- `#批准 <id>` → 动作继续执行，回执"已批准"；另一监护人再发同号 → "无效或已过期"
  （先答生效）；入口日志有 `审计：<id> … → allow` 行；
- `#拒绝 <id>` → 动作中止、模型收到拒绝；超时路径 → 默认拒绝并给监护人发"超时"通知。

## 4. 发消息触发（观察闭环）

在群里发一条 @它 或任意消息，然后在容器里看三处日志/屏幕：

```bash
# 入口侧（bot.py 的输出里）：防抖批投递日志；无桥时会 warn "无桥连接"
# 桥侧（CC 的 debug 日志）：/home/kuma/.claude-config/debug/*.txt 里 "event_send"
docker exec dxkuma-agent bash -lc 'tail -5 /home/kuma/.claude-config/debug/*.txt 2>/dev/null'
# CC 会话屏幕（应能看到事件与它的自主回复动作）：
docker exec -it dxkuma-agent tmux attach -t <kuma-xxx>
```

**期望链条**：群消息 →（防抖 0.8s 合批）→ 桥 `event_send` → CC 收到 `<channel …>` 事件 →
它自主调用 `reply` → bot.py 日志中 `send_msg` 发出 → **群里出现它的回复**。

## 5. 判定与排查

| 现象                                                                   | 判读                                                                                                                                    |
| ---------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| 群里回复出现                                                           | ✅ **M1 最小闭环达成**                                                                                                                  |
| bot.py 日志 "无桥连接"                                                 | 第 3 步没跑、桥未连上，或**桥冷启动超时**（新镜像已预装 venv、不会发生；旧镜像见 §2B；`MCP_TIMEOUT` 兜底）——超时后需 kill 会话再 ensure |
| CC 里无事件                                                            | 桥 `event_send` 有但 CC 无感 → 检查 dev 警告框是否已在会话内确认                                                                        |
| 回发失败                                                               | bot.py 日志 "无在线 bot" → OneBot 端未连入（查 ONEBOT_V11_ACCESS_TOKEN、反向 WS 地址与端口可达性）                                      |
| CC 报 `API Error: 403 AccessDenied（…messages_api）`                   | **模型**不在该 Key 可用范围 → 换账号已开通的模型 ID（`ANTHROPIC_MODEL`）——非密钥/端点问题（首跑实测）                                   |
| CC 告警 "Model … isn't recognized · context assumed to be 200k tokens" | 预期（方舟模型 ID 不在 CC 注册表）→ `CLAUDE_CODE_MAX_CONTEXT_TOKENS=1048576` 校正窗口                                                   |
| 高危动作不产生审批请求                                                 | ①flag `tengu_harbor_permissions` 未注入且 CC 未重启（§3B-1/3）②CC 未走本桥（工具表无 `mcp__dxkuma-channel__reply`）③该动作本就在放行面内      |
| 监护人收不到报文                                                       | `DXKUMA_GUARDIANS` 未设/设错或入口未重启（§3B-2）；入口日志应有 `待批 <id>`                                                               |
| 回「#批准」回"无效或已过期"                                            | 请求号打错、已被他人先答、或已超时；以监护人收到的原报文请求号为准                                                                        |

## 6. 记录表（2026-10-15 首跑回填）

| #   | 检查项                                | 结果                                  |
| --- | ------------------------------------- | ------------------------------------- |
| 1   | bot.py 起（插件+入口监听）            | ✅                                    |
| 2   | NapCat 连接（bot 在线）               | ✅                                    |
| 3   | daemon ensure（tmux+CC 起，两框过掉） | ✅                                    |
| 4   | 群消息 → 桥 event_send                | ✅                                    |
| 5   | CC 自主 reply → 群收到                | ✅（16:21、16:22 两回合）             |
| 6   | 单向耗时与观感（防抖是否自然）        | ~7s / ~15s（含防抖 0.8s）；观感可接受 |
| 7   | 2026-12-04 latest 复验（2.1.335）：群消息→自主 reply→群收到 | ✅（证据卡 experiments/retest-2.1.335/RESULTS-2026-12-04.md） |

坑提示（冒烟阶段的已知项，均已在镜像/文档中处理）：channels 门（缓存注入＋变量）、dev 框默认
Enter、平台 command 字段 `sleep infinity`。首跑新增（已并入上文）：桥冷启动（§2B）、403=模型访问权、
未识别模型窗口假设（`CLAUDE_CODE_MAX_CONTEXT_TOKENS`）。
