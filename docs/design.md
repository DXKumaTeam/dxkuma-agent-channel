# dxkuma-agent-channel · 设计文档 v1

> **状态**：v1（2026-10-14 草案；**2026-10-15 M1 真机闭环，归档**）。来源＝27 题逐题确认（2026-10-10）＋冒烟实测（2026-10-14，证据见 `experiments/smoke-channel/RESULTS-2026-10-14.md`）＋M1d 真机（操作与回填见 `docs/m1d-runbook.md`）。仓在 GRASP/nostr 三地托管（relay.ngit.dev ＋ gitnostr.com ＋ code.srcz.one）。
> **一句话**：给 Claude Code 做一个基于 nonebot2 ＋ OneBot v11 的 Channel，同时作为 daemon 为每个聊天创建独立工作区与会话。

## 1. 定位

- **产品**：迪拉熊的下一个形体——面向字面所有人（含陌生人私聊）的**虚拟人设 Agent**；公共存在，非私人工具。
- **技术路线**：严格官方 Channel 形态（官方协议／官方 MCP／官方 settings），一切以"能被 `claude --channels` 加载"为准——这同时是将来与 reef（与 Claude Code 高度兼容的新 harness）对接的兼容面；**现在不为 reef 预置抽象**。
- **与既有线的关系**：dxkuma-bot 不再提供任何 agentic 能力（其余功能照常）；arise 挂起；本项目独立演进。
- **QQ 号**：新号独立（自有 NapCat 连接）；是否最终接管旧号后议。
- **规模节奏**：小而精——初期 1-3 个群 ＋ 少量私聊，目标上限约 10 群；容量与护栏按此调优、保持可扩。

## 2. 产品形态

### 2.1 人格模型：一人格·多场合

- 同一个人格设定贯穿所有聊天；每个聊天是它的"场合"，会话与上下文彼此独立。
- **跨聊天的长期记忆属于它自己**（认识的人、经历的事），可跨场合回忆。
- 落盘模型：**家目录**（本我层：persona、长期记忆、日记）＋ **每聊天场合工作区**（独立 cwd）＋ **本我会话**（家目录中的常驻会话，负责记忆整理与跨场合同步；场合"要记住的"经统一入口转发给它）。
- 人格内容＝迪拉熊延续（素材沿 `dxkuma/prompt/system.md` ＋ `ARISE-MIGRATION.md` 路径改写；旧人设"禁通识/编程"的能力边界段需与新 CC 能力重对账）——**内容层另行处理**。（2026-10-14 实证：各注入载体的真实落点与装配约束——"不走全局 setting"、红线走 `--append-system-prompt`（系统层尾）、风格走 output style、记忆走 CLAUDE.md——见 `experiments/prompt-capture/RESULTS-2026-10-14.md`。**装配已由 daemon 落地（2026-10-16；2026-12-04 改链接）**：style→`output-styles/` 符号链接（指向 persona 源；CC 枚举 `--follow` 且做链接判定，实测可加载）＋user settings 单键（实测 outputStyle 只认该作用域）、core→`--append-system-prompt-file`、memory→工作区 `CLAUDE.md` @导入。**链接是装配产物，勿删**（删掉＝整层风格丢失、人设崩；重跑 daemon `prepare`/`ensure` 即重建链接）。**生效时机**：CC 的风格表是进程内缓存（`allOutputStyles` 纯 Map 无 TTL，仅配置类事件清）——文件缺失或内容改动都**不保证即时生效**（实测：删文件后恢复，首句仍平，靠后某次配置失效才重读，与是否重启无关）。daemon 在 style 内容变化时会强制重写 settings.json 触发 `clearOutputStyles`，故改完 style 跑一次 `prepare` 即可下一回合生效；**core.md 是启动参数，改动必须重启会话**；拿不准就重启——重启永远确定生效。）

### 2.2 行为姿态：看得见·自己定

- **感知**：群消息**全量原文注入**（不摘要、不预筛）＋**防抖合批**（连发合并为一个回合）；@它／回复它／私聊触发必回；其余消息它看得见，**插不插话自主裁量**（频率上限在入口侧实施）。
- **对外是"社交手"**：消息／媒体／查询／轻互动（戳、回应、点赞）；**无管理权力**（踢人、禁言等管理类不映射为工具）。
- **对内完整 CC 能力**（文件／命令／网络／技能／长任务），受沙盒与网络白名单约束（见 §4）。
- **AI 身份**：外部呈现（账号层）有标注；对话内**始终非 AI persona**——不主动宣称，被直接问到时以角色方式回应（应答口径写进 persona，避免临场乱答）。

### 2.3 上下文与模型

- 会话上下文：**纯 auto-compact、不干预**（不做主动轮换）；崩溃恢复用 `--resume`；连续性由家目录记忆兜底而非上下文。
- 模型：**全场同档**（场合／本我／内部任务统一）——已选定：方舟现行档（上下文 1024k／输出·思考各 256k；须设 `ANTHROPIC_MODEL` 为该账号**已开通**的模型 ID——`403 AccessDenied` 即"模型访问权"问题，非密钥/端点）。
- 计费与认证：**火山方舟 Message API**（Anthropic 兼容端点；`ANTHROPIC_BASE_URL` 指向方舟 + 方舟 key）——**在线服务不使用中转网关**；daemon 侧做用量计账与预算护栏；密钥走 `apiKeyHelper`（密钥不进 env；双头形态方舟直连已实证接受）。

## 3. 架构

### 3.1 官方 Channel 协议要点（已实测确认）

- channel ＝ 本机 stdio MCP server，由 CC 作为**子进程**拉起；声明 `capabilities.experimental["claude/channel"] = {}` 即注册通知侦听器；可选声明 `claude/channel/permission`（权限中继）。
- 事件：`notifications/claude/channel`（`content` ＋ `meta`；meta 每键成为 `<channel>` 标签属性；键限字母/数字/下划线，连字符键被静默丢弃）。**meta 里的 `chat_id` 是模型路由回复的钥匙**（实测：模型据此自主调用 reply）。
- 回发：标准 MCP `reply` 工具；**无 ack**（会话未注册/被拦时事件静默丢弃）→ 需在入口侧自建投递对账。
- 加载：`claude --dangerously-load-development-channels server:<mcp.json 键名>`（预览期自建通道的唯一入口）；**仅交互式**（`-p`/Agent SDK 下该 flag 被忽略）。

### 3.2 五角色拓扑（全部同机：自建 Linux 服务器）

```
统一 nonebot2 入口 ⇄ 各聊天 channel ⇄ 各场合会话（tmux 常驻 · 独立工作区）
      ⇅ 发令/回报            ⇅ stdio（由 CC spawn）
统一会话调控 daemon ⇄────────┘（会话/工作区：创建·恢复·销毁·健康）
本我会话（家目录常驻 · 挂 channel · 记忆整理与转发）
```

- **统一入口**：唯一 OneBot v11 连接；收发光、防抖批投递、频率闸、审计、平台工具执行（单点）。
- **各聊天 channel**：每聊天一个（被所属会话 spawn 的薄桥进程），经本地 IPC 连回入口交换事件与工具调用。
- **各场合会话**：每聊天一个 tmux 常驻 CC 交互式会话，独立工作区 cwd。
- **统一会话调控 daemon**：nonebot 进程内常驻组件；按平台无关模块编写（不 import nonebot），留将来剥离成独立进程的缝。
- **本我会话**：家目录常驻、挂 channel。

### 3.3 会话托管与容器

- **tmux** 托管（persistent terminal）：daemon 以 `tmux new-session -d` 创建；nonebot 重启不杀会话，daemon 重启后重扫接管；必要时人可 attach 观察。
- **UBI10 基础镜像**（构建物料在本仓 `image/`——原 `Yushu2606/silly_mcnulty` 仓 2026-12-03 并入并归档；Actions 自动构建推送 `ghcr.io/dxkumateam/dxkuma-agent-channel`）：
  - Claude Code 跟 `latest` 通道（构建时解析；2026-12-03 解析为 **2.1.335**，二进制复验 channels 门／alwaysLoad／GB 磁盘缓存路径均在；禁自更新，升级＝重建镜像）；
  - Python **3.15**（uv 0.13.0 托管；`UV_PYTHON_DOWNLOADS=manual`——`never` 会连显式安装一起拒绝）；
  - tmux/bubblewrap 从 almalinux:10 多阶段 COPY（UBI 仓库无此二进）；**运行时依赖需显式 dnf**（libevent/ncurses-libs/systemd-libs/libcap/libselinux/libgcc——UBI 仓库有但基础镜像未预装）；
  - ripgrep 15.2.0（官方 musl 静态，钉 sha256）；非 root 用户 `kuma`；`CLAUDE_CONFIG_DIR` 收拢登录与配置；
  - **桥专用 venv** 预装 `/opt/dxkuma-bridge/venv`（含 `mcp<2`）——daemon 生成的 `.mcp.json` 自动优先直启（毫秒级 spawn），缺失才回落 uv（2026-10-15 起）；
  - 入口脚本：有 tty 落 bash／无 tty `sleep infinity` 保活；部署平台（command/entrypoint 字段型）command 填 `sleep infinity`。
- **镜像/环境红线**：不设 `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC`（会禁用 feature-flag 拉取 → channels 不可用）；设 `CLAUDE_CODE_GB_DISK_CACHE_WHEN_TELEMETRY_OFF=1`（受限网络下读磁盘 flag 缓存）。

## 4. 治理与安全

- **监护人制 ＋ 危险分层**：低危动作自动放行；**高危（命令执行越界、文件越界写入、系统级）仅监护人批准**——请求推送到 owner／授权管理员私聊（含**触发上下文**：哪个聊天、谁触发），**多监护人先答生效**，超时 10 分钟默认拒绝。群管理类动作因工具面收窄不在此映射内。
- **命令执行放行**：官方沙盒 ＋ `autoAllowBashIfSandboxed`（`failIfUnavailable: true` 必设——否则沙盒起不来会静默裸跑）。
- **网络白名单两层**：bash 内网络走沙盒 `network.allowedDomains` ＋ `strictAllowlist`；WebFetch/WebSearch 走 permissions 的 `WebFetch(domain:…)`（不受沙盒管）。
- **滥用防护**：**频率闸（入口侧令牌桶，参考 arise 沉默预算形态，覆盖全部触发源）× 成本预算（daemon 侧计账）分离**；黑名单＋审计日志（谁、何时、触发了什么）。PAD/意愿/情感模型**不在本项目**（拟由 CC 的用户输入前 hook 机制实现）。
- **权限中继实现选型（已定，2026-12-04——协议自 CC 2.1.335 反编译核对）**：
  - **线协议**：CC→server 通知 `notifications/claude/channel/permission_request`（`request_id / tool_name / description / input_preview`，ID 为 5 位小写字母）；server→CC 通知 `notifications/claude/channel/permission`（`request_id / behavior: allow|deny`）。同 ID 只 resolve 一次（先答生效）。**注册门槛**：feature-flag `tengu_harbor_permissions`（默认 false，`cachedGrowthBookFeatures` 注入）＋ server 同时声明 `claude/channel` 与 `claude/channel/permission` 且 `protocolEra !== "modern"`。
  - **SDK 路线问题**：mcp<2 对未注册的自定义通知在校验阶段直接丢弃（`Failed to validate notification`），只注册 handler 拦不住。
  - **采用**：**read_stream 入口截获**——桥用一层异步迭代包装（`_PermissionTap`）在帧进入 SDK 校验前识别 `permission_request`，转入口侧监护人流程，帧本身吞掉；裁决经同一 TCP 回来，再由桥以 `PermissionNotification` 回送 CC。不改 SDK、不 fork，同时与已实证的会话捕获同属请求级注入点。
  - **触发上下文**：permission_request 不带"谁触发"——入口在事件 meta 里下发最近发送者，桥随请求补齐，审批报文含场合与触发者。
- **容器 vs 沙盒裁决（已定，2026-10-16）：取路线 B「嵌套沙盒」**——真机全绿（证据卡 `experiments/sandbox-adjudication/RESULTS-2026-10-16.md`）：容器 `security_opt: ["seccomp:unconfined"]`（拦截者为容器 seccomp，非内核）＋ settings `sandbox.enabled / failIfUnavailable / autoAllowBashIfSandboxed / enableWeakerNestedSandbox: true` ＋ `network.allowedDomains`——沙盒内自动放行、文件边界（`/etc`、`~` 均 Read-only FS）、网络白名单代理（deny 附 `<sandbox_violations>` 主机名）逐项实证；曾记录的 #48304/#56345 类硬伤在本组合**未复现**。
  - 记档代价：`seccomp=unconfined`＝容器层少一道内核滤器（硬化项 → M4，可换自定义白名单）；`enableWeakerNestedSandbox`＝沙盒内见容器现有 /proc（官方限定"外层容器即边界"场景，即本形态）。
  - 路线 A 保留为兜底（若将来组合失效）；其"无沙盒免批"缺口以本实验对照为准。

## 5. 感知与投递（入口侧）

- 防抖窗口合批 ＋ 全量原文注入；事件无 ack → 入口自建投递对账（投递记录 → reply 回报闭环）。
- 频率闸覆盖全部触发源（@/私聊在内，常态宽裕，仅异常刷屏触顶）；黑名单与配额从紧到松可调。

## 6. 实测结论摘要（2026-10-14 冒烟 ＋ 2026-10-15 M1d 真机）

> 完整证据与操作细节：`experiments/smoke-channel/RESULTS-2026-10-14.md`（冒烟）；`docs/m1d-runbook.md`（M1d 操作与 §6 回填）。

- **四件套全绿**：①注册（dev 警告框是唯一确认框，**默认选中「1. I am using this for local development」，`Enter` 一键过**；MCP 同意框仅首次）②投递 ③**自主 reply 闭环**（模型从 meta 取 chat_id 自主回执）④协议（默认组与 legacy 组**均协商 `2025-11-25`** 且注册照常——**部署不带 `MCP_PROTOCOL_NEGOTIATION`**）。
- **channels 门**（"not currently available"）机制与解法：门＝feature-flag `tengu_harbor`（拉取走 `api.anthropic.com`）；坑＝`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` 禁拉取（claude-code#42982）＋受限网络拉不到 flags；解法＝向 `~/.claude.json` **注入 `cachedGrowthBookFeatures`**（读路径不校验身份、无年龄校验）＋ 镜像 `GB_DISK_CACHE_WHEN_TELEMETRY_OFF=1`。**"自定义 API ＋ 离线服务器 ＋ 官方 channel 形态"由此证明可行。**
- 客户端实证：冒烟时 CC 2.1.299（clientInfo 声明 roots/elicitation）；现版本随 `latest`（2026-12-03 = 2.1.335）；spawn→首个请求近乎瞬时。

**M1d 真机闭环（2026-10-15）**：

- **闭环达成**：QQ 群 →（防抖合批）→ 桥 → CC 自主 `reply` → 群，两回合 ~7s／~15s；**chat_id 绑定链实证**（daemon 注入 env → 桥 register → 路由/回发全通；§9-3 可勾）。
- **403＝模型访问权**：`AccessDenied（…messages_api）`的"资源"即**模型**——`ANTHROPIC_MODEL` 须为账号已开通的模型 ID；换模型即通，端点与 `apiKeyHelper` 双头均未动（方舟直连接受该形态）。
- **桥冷启动三题**：CC 的 MCP 启动容忍默认 30s（`MCP_TIMEOUT` 毫秒制）｜`--no-project` 仍读仓库内 pyproject 索引，但桥 cwd＝工作区、吃不到 → 容器用户级 `~/.config/uv/uv.toml`｜**终态＝镜像预装 venv**（已实施并构建绿）。
- 未识别模型窗口默认按 200k 假设 → `CLAUDE_CODE_MAX_CONTEXT_TOKENS`（现行 1048576）；非第一方端点默认禁用 MCP tool search → `ENABLE_TOOL_SEARCH=true`（前提：端点转发 `tool_reference`）。

**latest 复验（2026-12-04）**：2.1.335（`latest` 通道构建）真机闭环再次全绿——注册／投递／自主 reply 均成立；`alwaysLoad` 下 `mcp__dxkuma-channel__reply` 常显且被实际调用（2026-10-16 的吞工具坑未回归）。证据卡 `experiments/retest-2.1.335/RESULTS-2026-12-04.md`；§9-9 关闭。

## 7. 里程碑（第一版真实通道）

- **M1 最小闭环** ✅（2026-10-15 真机达成）：入口收消息 → 防抖 → 路由至该聊天常驻会话（真实 channel server 替换 smoke 件）→ 自主回复 → 回发 QQ。含 daemon 起 tmux、chat_id 路由、工作区骨架。
- **M2 治理**（实现完成，待真机验证）：权限中继（read_stream 截获形态，见 §4）、监护人制（批准请求 → 私聊，`#批准`/`#拒绝` 指令，先答生效、超时默认拒绝、审计）、收窄后的平台工具面。（前置＝§9-1 沙盒裁决已完成，已开工。）
- **M3 多聊天＋记忆**：工作区矩阵（家目录/场合）、本我会话、"要记住的"转发、频率闸/成本计账。
- **M4 加固**：多会话并发、崩溃恢复、审计、部署固化。

每步**真机验证**（容器内、沿用 smoke 模式与证据链），不做纸上过。

## 8. 范围外与另行

- PAD／情感／意愿模型（拟由 CC 用户输入前 hook 实现，与本项目无关）。
- 人格内容层（persona 迁移写作、家目录与 CLAUDE.md 模板）。
- reef 对接（纯官方契约，将来由 reef 侧承担）。

## 9. 待决清单

1. ~~沙盒裁决实验（容器即沙盒 vs 嵌套）~~ **已裁决（2026-10-16）：路线 B 成立**——容器 `seccomp=unconfined` ＋ settings 四键（含 `enableWeakerNestedSandbox: true`）三件套；证据卡 `experiments/sandbox-adjudication/RESULTS-2026-10-16.md`；
2. ~~本仓托管与协作栈~~ **已定并完成（2026-10-14）**：GRASP/nostr——dev@dxkuma.bot 身份建仓；relay.ngit.dev ＋ gitnostr.com ＋ code.srcz.one 三家 grasp；公开；
3. ~~会话↔channel 的 **chat_id 绑定**实测（daemon spawn 会话时的 env 继承链）~~ **已实测通过（2026-10-15 M1d）**：注入即登记、路由/回发全链通；
4. **多会话并发**路由实测（可在 M3 自然覆盖）；
5. ~~权限中继的 SDK 路线实测（§4）~~ **实现已定（2026-12-04），真机待验**：read_stream 截获 ＋ 监护人流程（`#批准`/`#拒绝`、先答生效、超时默认拒绝、审计）；部署前提=flag `tengu_harbor_permissions` ＋ `DXKUMA_GUARDIANS`。
6. ~~方舟 Message API 兼容性实测~~ **已测通过（2026-10-14，完全正常）**：CC 2.1.299 的全部专有扩展字段（`context_management` / `safeguards` / `output_config` / `thinking`、messages 内 `role:"system"` 消息）均被方舟兼容层接受。
7. 图片/媒体消息的注入形态：当前以 CQ 占位文本进 CC——"真·看图"路线（下载→CC 可读路径/多模态）后议；
8. ~~`ENABLE_TOOL_SEARCH=true` 在方舟端的实际行为（端点是否转发 `tool_reference`）~~ **已定论并已修复（2026-10-16）**：tool search 会把未豁免的 MCP 工具延迟化（`ToolSearch`＋`DeferredToolPlaceholder` 指纹）→ reply 曾被吞；**修复＝桥条目的 `.mcp.json` 内建 `alwaysLoad: true`（server 级常显；工具级等价物 `_meta["anthropic/alwaysLoad"]`）**——变量可开可不开，开启后需复测工具表。
9. ~~CC `latest` 版本真机复验~~ **已通过（2026-12-04）**：2.1.335 下注册／投递／自主 reply 全链成立（证据卡 `experiments/retest-2.1.335/RESULTS-2026-12-04.md`）；latest 漂移出新版本时仍按同口径复验。

## 附 A. 关键事实速查（实现期红线）

- 协议：Python 侧钉 `mcp<2`（1.30.0）；请求新修订时 SDK 自动降级应答 `2025-11-25`。
- uv：镜像内 `UV_PYTHON_DOWNLOADS=manual`；`never` 会拒显式安装。
- 平台字段：`command=sleep infinity`；entrypoint 可留空（镜像自带）。
- 多写手纪律：动 `image/`（会触发镜像构建）前先 `git log/fetch`；构建已并入本仓，不再有第二仓。
- 日志阅读：JSON-RPC 帧转录与业务行交错属正常；旧版 smoke 的 `waiting_for_first_request` 是假信号（新版已修）。
- 受限网络下所有"要拉官方资源"的环节都要先问：能不能经缓存/镜像/中转过（本环境已验证的路径优先）。
- **认证/模型（M1d）**：403 `AccessDenied` ＝ 模型访问权（`ANTHROPIC_MODEL` 设账号已开通 ID）；`apiKeyHelper` 双头被方舟直连接受。
- **MCP 启动（M1d）**：容忍默认 30s（`MCP_TIMEOUT`）；桥已 venv 化（镜像预装 `/opt/dxkuma-bridge/venv`）。
- **uv 索引（M1d）**：桥 spawn cwd＝聊天工作区（吃不到仓库 pyproject 索引）→ 容器需用户级 `~/.config/uv/uv.toml`。
- **窗口/检索（M1d）**：`CLAUDE_CODE_MAX_CONTEXT_TOKENS`（现行 1048576）；`ENABLE_TOOL_SEARCH=true`（前提 `tool_reference` 转发）。
- 验收单：`docs/m1d-runbook.md` §6（2026-10-15 首跑回填）。
