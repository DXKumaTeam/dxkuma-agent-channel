# 复核报告：自建 channel「第一天怎么跑起来」（官方文档原文核对）

来源：code.claude.com/docs/en/channels、/channels-reference；第 4 点协商原文另见 /mcp（channels 两页只给半句，链接指向 mcp 页）。

**1. 测试路径 --dangerously-load-development-channels**

- 两种形式【明确】（channels-reference「Test during the research preview」原文示例）：`claude --dangerously-load-development-channels plugin:yourplugin@yourmarketplace`（"Testing a plugin you're developing"）与 `claude --dangerously-load-development-channels server:webhook`（"Testing a bare .mcp.json server (no plugin wrapper yet)"）。
- server 形式前置【明确】：服务器须先注册进 MCP 配置——项目级 `.mcp.json`（同目录、相对路径 `"args": ["./webhook.ts"]`）或用户级 `~/.claude.json`（用完整绝对路径）。名字匹配：`server:<name>` 即 `mcpServers` 的键（示例 `"webhook"` → `server:webhook`）；文档只给示例、无独立"匹配规则"文字【未确证（规则原文）】。
- plugin 形式前置【未确证】：两页未写 dev 插件的本地配置文件放哪；`plugin:<name>@<marketplace>` 指向已装插件，未见本地目录形式。
- 提示交互【明确】："Claude Code first shows a full-screen warning dialog listing the development channels you're loading. Select **I am using this for local development** to continue, or **Exit** to quit."——是全屏对话框里选选项，非"按某键"；具体按键未记【未确证：按键】。只在启动时；`-p`/Agent SDK 下 "Claude Code ignores the flag and the channel doesn't register"；"The bypass is per-entry."
- 补充【明确】：首次还会另问 MCP 同意（"New MCP server found in this project: webhook" → "Use this MCP server"）；启动提示行为 `Channels (experimental) messages from server:webhook inject directly in this session · restart without --dangerously-load-development-channels to stop`；preview 期两 flag 不在 `claude --help`；`channelsEnabled` 组织策略仍生效，`allowedChannelPlugins: []` 可被 dev flag 绕过（"can still bypass that block for local testing"）。

**2. 事件报文与 reply 工具**

- 通知【明确】：method `notifications/claude/channel`；params `content`（string）+ `meta`（可选 Record<string,string>，键只允许字母/数字/下划线，含连字符的键 "silently dropped"）。SDK 片段：`await mcp.notification({ method: 'notifications/claude/channel', params: { content: '...', meta: { severity: 'high', run_id: '1234' } } })`；到达形态 `<channel source="your-channel" severity="high" run_id="1234">…</channel>`。
- 裸 JSON-RPC 帧【未确证】：文档只有 SDK 调用与到达的 `<channel>` 文本，无线级 JSON-RPC 报文。
- reply【明确】：标准 MCP 工具名 `reply`，inputSchema 必填 `chat_id`+`text`，返回 `{ content: [{ type: 'text', text: 'sent' }] }`（ListToolsRequestSchema/CallToolRequestSchema）。"Claude Code doesn't acknowledge notifications"——`await` 只保证写入传输层；事件排队、"delivered together on the next turn"。

**3. 权限中继**

- 声明【明确】：`capabilities.experimental['claude/channel/permission']` 设 `{}` 声明；省略或 `false` 退出（"Before v2.1.234, Claude Code treated `false` as declared."）。
- 报文【明确】：出站 `notifications/claude/channel/permission_request`，params 四字段 `request_id`（"Five lowercase letters drawn a-z without l"）、`tool_name`、`description`、`input_preview`；回执 `notifications/claude/channel/permission`，`request_id`+`behavior: 'allow'|'deny'`。回复正则示例 `/^\s*(y|yes|n|no)\s+([a-km-z]{5})\s*$/i`。
- 条件【明确】：v2.1.234+ 且已注册为 channel、已 opt-in、已认证发送者；本地对话框始终开着、先到先得；project trust 与 MCP 同意对话框不中继；v2.1.211+ 清洗两字段（3500 code points），v2.1.234+ 凭据掩码 `[REDACTED]`。

**4. 协议修订协商**

- channels 页原文【明确】："On the v2 MCP client runtime, a channel can also fail to register because Claude Code doesn't register a channel server that negotiates protocol revision 2026-07-28"（链接 /docs/en/mcp#push-messages-with-channels）。
- mcp 页原文【明确】："On the v2 runtime, a channel server that negotiates MCP protocol revision 2026-07-28 can't deliver channel messages, so Claude Code doesn't register it as a channel. A channel server that doesn't support that revision connects on the earlier handshake and registers as before. Claude Code asks stdio servers for that revision by default. To keep a stdio channel server on the earlier handshake, set MCP_PROTOCOL_NEGOTIATION to legacy, which keeps every server on it."
- 即 `MCP_PROTOCOL_NEGOTIATION=legacy` 让所有服务器回较早 handshake（不只 channel），针对 v2 runtime；另有 `auto|legacy` 与 `MCP_SDK_GENERATION=v1|v2`（/docs/en/env-vars）。

**5. Package as a plugin（概述）**

- 【明确】包成 plugin、发布到 marketplace；用户 `/plugin install` 装、以 `--channels plugin:<name>@<marketplace>` 逐会话启用。"A channel published to your own marketplace still needs --dangerously-load-development-channels to run, since it isn't on the approved allowlist." 默认 allowlist 仅 claude-plugins-official；"The community marketplace is not on the channel allowlist." 官方 listing 需 Anthropic 伙伴接口；Team/Enterprise 管理员可用 `allowedChannelPlugins` 收编。
- 【未确证】：该节未列具体打包文件结构/manifest 字段，仅指向 plugins overview 页。

URLs：https://code.claude.com/docs/en/channels（#research-preview、#enterprise-controls）、https://code.claude.com/docs/en/channels-reference（#test-during-the-research-preview、#notification-format、#expose-a-reply-tool、#relay-permission-prompts、#package-as-a-plugin）、https://code.claude.com/docs/en/mcp（#push-messages-with-channels）、https://code.claude.com/docs/en/env-vars（MCP_PROTOCOL_NEGOTIATION、MCP_SDK_GENERATION）。
