# M1d 服务器侧操作指南（最小闭环联调：QQ ↔ 入口 ↔ 桥 ↔ CC）

目标：在服务器容器内跑通 —— **群里发一条消息 → 迪拉熊会话收到 → 自主回复 → 回复出现在群里**。

前置（多数在冒烟阶段已就绪）：UBI10 镜像（`ghcr.io/yushu2606/silly_mcnulty:latest`）、容器内可用
tmux/CC（镜像自带）、宿主持久化的 `.claude.json`（含 channels 缓存注入——冒烟时已做）、NapCat
（OneBot V11 协议端）、方舟环境变量。

## 0. 取码与落位

```bash
# 服务器上任选目录；仓库在 GRASP 三地（本仓为公开仓）
git clone nostr://dxkuma.bot/relay.ngit.dev/dxkuma-agent-channel /opt/agent-channel
# 之后的更新：git -C /opt/agent-channel pull
```

## 1. 起容器（挂载：仓库 + 配置卷）

```bash
# 密钥卫生（公开仓：<方舟 key> 只是占位符——真值不得写入本仓任何文件）：
#   真值只落宿主 0600 文件、经 --env-file 注入——命令行里没有明文（不进 shell history、
#   整条命令可安全粘贴排查）；但 env-file 挡不住 `podman inspect`（值仍持久进容器配置）——
#   贴命令可以，贴 inspect / `env` 输出不行。若走部署面板 env 字段：值存面板侧，
#   先确认其访问范围与日志。正式部署时换 podman secret + settings.json 的 apiKeyHelper
#   （密钥不进环境、不进 inspect；切换后发条消息验证）。
mkdir -p ~/.config/kuma
read -rsp '方舟 key（不回显）: ' ARK_KEY; echo
(umask 077; printf 'ANTHROPIC_API_KEY=%s\n' "$ARK_KEY" > ~/.config/kuma/ark.env)
unset ARK_KEY

podman run -d --name kuma-agent \
  -v /opt/agent-channel:/opt/agent-channel \
  -v kuma-claude-config:/home/kuma/.claude-config \
  -v <宿主 .claude.json 所在目录>:/home/kuma/.claude.json \
  -e ANTHROPIC_BASE_URL=<方舟 Anthropic 兼容端点> \
  --env-file ~/.config/kuma/ark.env \
  -e CLAUDE_CODE_MAX_OUTPUT_TOKENS=32000 \
  ghcr.io/yushu2606/silly_mcnulty:latest
# 注（方舟模型规格：上下文 128k / 最大输出 32k / 最大思考 32k；TPM 5000k、RPM 30k）：
#   CC 对未识别模型的默认 max_tokens=128000 超出方舟输出上限——须以本变量显式收敛到 32k；
#   128k 上下文即会话窗口预算（auto-compact 在该窗口内工作）；TPM/RPM 对"小而精"规模非常宽裕。
# 说明：.claude.json 单文件 bind（沿用冒烟那份——channels 缓存已注入）。挂进容器的文件在
#   容器内对 CC 全部可读——若其中含账号凭据，先换成最小化副本（须保留缓存注入，否则门复发）。
# 不要设 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC（镜像已含 GB_DISK 保险）
```

## 2. 容器内：配 OneBot 连接并起入口

```bash
podman exec -it kuma-agent bash
cd /opt/agent-channel

# nonebot 的 OneBot 适配器连接配置（NapCat 正向 WS 地址；与 dxkuma-bot 同款写法）
cat > .env <<'EOF'
DRIVER=~fastapi
HOST=127.0.0.1
PORT=8080
ONEBOT_WS_URLS=["ws://<NapCat 地址>:3001"]
EOF
# （.env 已被 .gitignore 的 .env* 覆盖；WS 地址若含 access_token 与密钥同待遇——不入库、不粘贴）

uv run python bot.py          # 首次会自动装依赖
# ✅ 期望日志：
#   Succeeded to load plugin "agent_channel"
#   [agent_channel] 入口已监听 127.0.0.1:8791（防抖窗口 0.8s）
#   （以及 OneBot 适配器的连接日志）
```

## 3. 为该聊天起 CC 会话（daemon ensure）

```bash
# 另开一个 exec；chat_id 用群号：g:<群号>
podman exec -it kuma-agent bash -lc 'cd /opt/agent-channel && \
  DXKUMA_HOME=/home/kuma/.kuma uv run python plugins/agent_channel/daemon.py ensure "g:<群号>"'
# ✅ 输出 created:true + 工作区路径；该工作区 .mcp.json 已指向桥并注入 DXKUMA_CHAT_ID

# 首次进 CC 会话过两个框（一次性）：
podman exec -it kuma-agent bash -lc 'tmux attach -t $(tmux ls | grep kuma- | head -1 | cut -d: -f1)'
#  1) MCP 同意框（"使用此 MCP 服务器"）
#  2) dev 警告框 —— 直接 Enter（默认选中"我正在使用此进行本地开发"）
# 分离：Ctrl-b d
```

## 4. 发消息触发（观察闭环）

在群里发一条 @它 或任意消息，然后在容器里看三处日志/屏幕：

```bash
# 入口侧（bot.py 的输出里）：防抖批投递日志；无桥时会 warn "无桥连接"
# 桥侧（CC 的 debug 日志）：/home/kuma/.claude-config/debug/*.txt 里 "event_send"
podman exec kuma-agent bash -lc 'tail -5 /home/kuma/.claude-config/debug/*.txt 2>/dev/null'
# CC 会话屏幕（应能看到事件与它的自主回复动作）：
podman exec -it kuma-agent tmux attach -t <kuma-xxx>
```

**期望链条**：群消息 →（防抖 0.8s 合批）→ 桥 `event_send` → CC 收到 `<channel …>` 事件 →
它自主调用 `reply` → bot.py 日志中 `send_msg` 发出 → **群里出现它的回复**。

## 5. 判定与排查

| 现象 | 判读 |
|---|---|
| 群里回复出现 | ✅ **M1 最小闭环达成** |
| bot.py 日志 "无桥连接" | 第 3 步没跑或桥未连上（桥日志查 `ingress_connected`） |
| CC 里无事件 | 桥 `event_send` 有但 CC 无感 → 检查 dev 警告框是否已在会话内确认 |
| 回发失败 | bot.py 日志 "无在线 bot" → NapCat WS 未连上（查 .env 的 ONEBOT_WS_URLS） |

## 6. 记录表（回填）

| # | 检查项 | 结果 |
|---|---|---|
| 1 | bot.py 起（插件+入口监听） | |
| 2 | NapCat 连接（bot 在线） | |
| 3 | daemon ensure（tmux+CC 起，两框过掉） | |
| 4 | 群消息 → 桥 event_send | |
| 5 | CC 自主 reply → 群收到 | |
| 6 | 单向耗时与观感（防抖是否自然） | |

坑提示（冒烟阶段的已知项，均已在镜像/文档中处理）：channels 门（缓存注入＋变量）、dev 框默认
Enter、平台 command 字段 `sleep infinity`。
