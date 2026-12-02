# fakechat 结构（最简官方 channel）与 `server:<name>` 形式

## 1. fakechat 结构与角色

根目录 `C:\Users\root\.claude\plugins\marketplaces\claude-plugins-official\external_plugins\fakechat\`：

- `.claude-plugin/plugin.json`（13 行）：仅 `name/description/version/keywords`，**无 channels、无 userConfig**。
- `.mcp.json`（8 行）：声明 MCP server，这是唯一"注册"入口。
- `server.ts`（296 行）：全部逻辑（MCP server + Bun HTTP/WS 服务）。
- `package.json`：`"bin": "./server.ts"`，`scripts.start = "bun install --no-summary && bun server.ts"`（L8）；依赖仅 `@modelcontextprotocol/sdk`。
- `bun.lock`、`.npmrc`（仅 `registry=https://registry.npmjs.org/`）、`LICENSE`、`README.md`（安装/启动命令、工具表）。

**server.ts 流程**

- 常量：`PORT`（默认 8787）、状态目录 `~/.claude/channels/fakechat/{inbox,outbox}`（L20-23）。无 .env（telegram 才有：`~/.claude/channels/telegram/.env`，server.ts L31，内容未读）。
- 初始化与 capability（L59-65）：`new Server({name:'fakechat',version:'0.1.0'},{capabilities:{tools:{}, experimental:{'claude/channel':{}}}, instructions:\`...\`})`。即 channel 能力 = MCP initialize 结果里的 `experimental["claude/channel"]`。
- 工具注册（L67-92）：`ListToolsRequestSchema` 返回 `reply`（text/reply_to/files）与 `edit_message`；执行在 `CallToolRequestSchema`（L94-131）。
- 事件发送（L135-148）`deliver()`：`mcp.notification({method:'notifications/claude/channel', params:{content, meta:{chat_id:'web', message_id, user:'web', ts, ...(file?{file_path} )}}})`；注释明确 file_path 只放 meta 防止伪造。
- `mcp.connect(new StdioServerTransport())`（L133）后 `Bun.serve` 提供 `/ws`、`/files/*`、`/upload`、`/`（L150-208）。

## 2. .mcp.json / plugin.json 写法

fakechat 与 telegram 的 `.mcp.json` 逐字节相同：

```json
{
  "mcpServers": {
    "<name>": {
      "command": "bun",
      "args": ["run", "--cwd", "${CLAUDE_PLUGIN_ROOT}", "--shell=bun", "--silent", "start"]
    }
  }
}
```

无 `env` 块；telegram server.ts L33-34 注释解释原因："Plugin-spawned servers don't get an env block"，凭证改放 `~/.claude/channels/telegram/.env`（L35-42 手工解析进 process.env）。plugin.json **没有** `channels` 字段——channel 声明只在服务端 capability 里，目录里没有任何 plugin.json 含 `channels` 或 `userConfig`（全库 grep 为空）。marketplace.json L1476-1480 / L3616-3620 也只有 name/description/category/source。

## 3. telegram 对照

- capability（L391-405）：`experimental:{'claude/channel':{}, 'claude/channel/permission':{}}` —— 第二个是权限中继可选声明（注释：只有能认证发送方的 server 才能声明）。
- 工具（L454-526）：`reply/react/download_attachment/edit_message`，reply 的 inputSchema 多了 `chat_id/format`。
- 事件（L970-986）：`notifications/claude/channel`，meta 键：`chat_id, message_id, user, user_id, ts, image_path, attachment_kind/file_id/size/mime/name`；反向收 `notifications/claude/channel/permission_request`（L427-452）并回 `notifications/claude/channel/permission`（L779-782）。

## 4. `server:<name>` 形式（据本机 CLI 二进制）

证据：本机 `claude` 2.1.293 的 bundle（256MB，无行号，按字节偏移引用）。

- 解析：`--channels <servers...>` 与 `--dangerously-load-development-channels <servers...>` 都要求带标签；`plugin:` 走 `{kind:"plugin",name,marketplace}`，`server:` 走 `{kind:"server",name}`，未打标签则报 "entries must be tagged: … server:<name> — manually configured MCP server"。
- **server:<name> 的 name = 一个已配置的 MCP server 名**：校验其属于作用域 `["enterprise","managed","user","project","local"]` 的 servers 名集合；不在集合 → "no MCP server configured with that name"；有该 server 但**未加 dev 标记 → "server: entries need --dangerously-load-development-channels"**。前置配置即把 server 写进这些作用域（项目根 `.mcp.json`、`~/.claude.json` 等；`.mcp.json` 按项目目录逐级读取）。插件自带的 `.mcp.json` 不算 `server:` —— 其运行时名为 `plugin:<插件名>:<serverKey>`（`mcp__plugin_..._...__` 前缀），由 `plugin:` 分支匹配。
- 注册判定：先查 capability `e?.experimental?.["claude/channel"]`，再查 provider/策略；`kind==="server"` 且 `!dev` → skip（"not on the approved channels allowlist"），`dev` → register；`plugin:` 走 `allowedChannelPlugins` 白名单。dev 标记由启动确认框产生（确认文案 "I am using this for local development"）。
- 对比 `plugin:<name>@<marketplace>`：需插件已安装且 marketplace 名匹配（否则 "you asked for plugin:X but the installed plugin is Y"），非 dev 时还须在 `allowedChannelPlugins` 白名单内。

结论：`--channels server:x` 会被判 skip；想跑本地 server 必须用 `--dangerously-load-development-channels server:<.mcp.json 里的 key>`，且该 server 必须先声明 `experimental['claude/channel']`。
