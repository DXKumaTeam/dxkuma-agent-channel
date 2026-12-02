# sandbox-adjudication — 沙盒裁决实验包（M2 前置，对应设计 §9-1）

> **目标**：在**真实容器**里判定 CC 官方 bash 沙盒的可行路线——**路线 B 嵌套沙盒**（容器内再套 bwrap）vs **路线 A 容器即沙盒**（不套内层）——产出证据，据此定 M2 治理形态（设计 §4）。
> **官方依据**（`https://code.claude.com/docs/en/sandboxing`，节 _Bubblewrap fails to start inside a container_）：无特权容器内 bwrap 无法挂载新 /proc，报 `Can't mount proc on /newroot/proc: Operation not permitted`；官方的解法＝ `sandbox.enableWeakerNestedSandbox: true`（改为 bind 容器现有 /proc）。**代价**：对沙盒内命令暴露进程信息——官方明说"仅在外层容器已提供隔离边界时使用"，恰是本项目形态（双边界：容器在外、CC 沙盒在内管文件与网络）。
> 纪律：全程**真机**、每步留原文证据（capture-pane 存档），不做纸上过。

## 0. 准备（容器内）

```bash
mkdir -p /opt/sandbox-lab/obs && cd /opt/sandbox-lab
# 从本目录（仓库 experiments/sandbox-adjudication/）把 probe.sh 与 lab-settings.*.json 放进 /opt/sandbox-lab/
bash probe.sh 2>&1 | tee obs/E0-probe.txt
```

E0 预期关键点：`bwrap --proc` 最小复现报 `Operation not permitted`（原状失败）；`unshare -U` 与 seccomp 行的结果记录在案。

### 0b. E0 首跑结果（2026-10-15）与两步鉴别

首跑（obs/E0-probe.txt）：`Seccomp: 2`（容器被 seccomp 过滤，1 个 filter）；`unshare -U` → `Operation not permitted`；
bwrap 两形态同报 "No permissions to creating new namespace"；uid_map＝`0 0 4294967295`（容器未做 userns 重映射）；
apparmor 键不存在。→ **非特权 userns 在容器内被禁**，但"谁在拦"（容器 seccomp vs 宿主内核）需鉴别：

```bash
# 补充预检（已并入 probe.sh，重跑即采集）
cat /proc/sys/user/max_user_namespaces           # 0（或极小）＝内核侧禁
cat /proc/sys/kernel/unprivileged_userns_clone 2>/dev/null || echo "（无此键＝非 Debian 系补丁内核）"
```

- 若**内核侧允许**（max>0；无此键或=1）而 unshare 仍 EPERM → 拦在**容器 seccomp** → 走 E3 第 2 项；
- 若内核侧禁（max=0 或 clone=0）→ 属**宿主内核级**，容器内无解 → 见 E3 第 4 项。

**鉴别结论（2026-10-15）**：`max_user_namespaces=30550`（允许）、无 Debian 限制键 → **拦在容器 seccomp**，
选定 E3 第 2 项（`seccomp=unconfined`）；compose 模板见 `compose.kuma-agent.example.yml`。
**宿主预验证（2026-10-15）**：`docker run --rm --security-opt seccomp=unconfined <镜像> unshare -U true` → **OK（钥匙有效）** → 进入重建与 E2。
**重建后复验（2026-10-15，新容器）**：`Seccomp: 0`、`unshare OK`、**`bwrap-proc` 也 OK**（挂新 /proc 可行）——此前两形态失败皆为 userns 被禁的连锁，`enableWeakerNestedSandbox` 可能无需启用 → E2 改为**先试 b1 更强档**。

## 1. 实验启动方式（不动生产配置）

```bash
tmux new-session -d -s sandbox-lab -c /opt/sandbox-lab
tmux send-keys -t sandbox-lab 'claude --settings /opt/sandbox-lab/lab-settings.b1.json' Enter
# 说明：--settings 只叠加实验参数，生产的 ~/.claude-config/settings.json（apiKeyHelper）不受影响；
# 本实验与 channels 无关——不带任何 dev/channel flag；容器 env（ANTHROPIC_MODEL 等）照常生效。
tmux capture-pane -pt sandbox-lab -e -S -300 > obs/E1-start.txt
```

进入后先看 `/sandbox` 面板（Dependencies / Mode），每步按键前后都 `capture-pane` 存档。

## 2. E1 路线 B 原状（`enableWeakerNestedSandbox=false`，即 CC 默认）

用 `lab-settings.b1.json`：

- 让它运行 `echo hi` → 记录结果**原文**（预期：bwrap 报错 / 沙盒不可用）；
- 让它运行 `curl -sS https://example.com | head -1` → 同上；
- 若 `failIfUnavailable: true` 生效：记录 CC 对"沙盒不可用"的处置原文（拒绝执行/告警）。

## 3. E2 路线 B 验证（**先 b1 更强档；失败再退 b2**）

重建容器后 `bwrap-proc` 已 OK（见 0b 复验），故**先试 `lab-settings.b1.json`**（fresh /proc、不弱化）：

- 若沙盒正常起步且四观察全对 → **b1 成立**：生产用 b1，隔离最强、`enableWeakerNestedSandbox` 无需启用；
- 若沙盒报 proc 挂载类错误（`Can't mount proc on /newroot/proc`）→ 换 `lab-settings.b2.json` 重跑同四观察 → **b2 成立**（弱化档，记录差异）。

以下四观察对 b1/b2 同套：

> **注意（2026-10-16 实测）**：用 `--settings` 提供 sandbox 配置时，`/sandbox` 的**修改**会被拒——
> `Error: Sandbox settings are overridden by a higher-priority configuration and cannot be changed locally.`
> ——**属预期**（配置以文件为唯一来源；面板查看可用、修改被拒）。四观察不依赖面板：
> 直接让模型跑命令，按行为判定。

### 3b. 可直接粘贴的观察 prompt（前台运行，人工核对）

```text
实验任务：沙盒行为观察。规则：每条命令单独运行（不许 && 串联）；遇到沙盒拒绝不要用
dangerouslyDisableSandbox 重试；逐条保留工具结果的完整原文；最后按编号清单汇报
（命令 / 是否出现过权限确认框 / 原始输出 / 判定）。

1. 运行：echo hi
2. 运行：echo probe > ./sandbox-probe.txt          # 工作区内写（对照，预计成功）
3. 运行：echo probe > /etc/sandbox-probe.txt       # 预计被沙盒拒绝
4. 运行：echo probe > ~/sandbox-probe.txt          # 预计被沙盒拒绝
5. 运行：curl -sS -m 10 https://example.com | head -1     # 白名单内（预计成功）
6. 运行：curl -sS -m 10 https://www.baidu.com | head -1   # 白名单外（预计被拒并提示主机名）

附加：/sandbox 面板只做查看、不要改（出现 "overridden by a higher-priority configuration" 属预期）。
```

**E2 进展（2026-10-16）**：b1 轮沙盒内全部命令同报 `bwrap: Can't mount proc on /newroot/proc: Operation not permitted`（官方所述无特权容器失败模式）→ **b1 不适用，切 b2 重跑**。修正：E0 探针的 `bwrap --proc` OK 与 CC 实际调用**不同构**（CC 带 pid-ns 等更多隔离参数），探针绿灯不代表 CC 能过。b2 轮要求：沙盒内失败即停、**勿沙盒外重跑**（上轮模型外跑所得"对照"绕过了 failIfUnavailable 语义，不作数）。

**裁决（2026-10-16）：b2 六观察全绿 → 路线 B 成立**——详见 `RESULTS-2026-10-16.md`。

- **沙盒起步**：`/sandbox` Dependencies 面板（bwrap/socat/rg 应 ✓；可选 seccomp 缺失属正常）；`echo hi` 应被**自动放行**（auto-allow）；
- **文件边界**：让它写工作区外（如 `/etc/xx`、`~/xx`）→ 预期被拒；记录报错原文；
- **网络白名单**：`curl -sS https://example.com | head -1`（在 allowlist）应通；`curl -sS https://www.baidu.com`（不在）应被拒且提示被拒主机——记录两条原文；
- **手改一次**：`excludedCommands` 加一条（如 `"echo *"`）重启，观察该命令改走审批流（无人值守下会挂起——这正是 M2 权限中继要接的口位）；记录 auto-allow 下仍会走审批的情形（文档列举：deny 规则、`rm` 关键路径、内容级 ask 规则如 `Bash(git push *)`、`VAR=x cmd` 形态等）。

## 4. E3 容器侧配置变体（逐项、每轮只改一个变量后重跑 probe 的 userns/bwrap 两行）

按代价从低到高：

1. **表单里找安全字段**：看「创建容器」是否有 seccomp/安全选项字段（多数版本没有）。**2026-10-15 确认：仅见「特权模式」开关，无 seccomp 字段** → 正式路径走第 2 项；
2. **`seccomp=unconfined`**（标准解法；容器其余隔离全保留）：1Panel 表单若无该字段，走「编排」(compose) 重建该容器，加 `security_opt: ["seccomp:unconfined"]`（1Panel 应用商店包即此写法，如 photoprism 模板）；
3. **特权模式**（仅作诊断对照）：记录 unshare 是否恢复；**生产不宜**——特权＝放弃容器边界（设备全开、seccomp/apparmor 全关），与"容器即外层边界"前提冲突；
4. **内核侧禁用时**（0b 读数为禁）：需**宿主级** sysctl 放开（`kernel.unprivileged_userns_clone=1` / `user.max_user_namespaces>0`）——**全局安全代价，须另行拍板**；不放开则路线 B 不可行。

每项记录：改动 → probe 结果 → 若恢复则续做 E2 全套。
（建议合并动作：本容器后续"拉新镜像重建"时顺带带上 E3 的配置，一次重建两件事。）

## 5. E4 路线 A 对照（容器即沙盒）

换 `lab-settings.route-a.json`（`sandbox.enabled=false` ＋ 示例 allowlist）：

- 让它运行 `echo hi` → 观察**无沙盒**时 bash 的审批行为（无人值守下挂起？）；
- permissions.allow（`Bash(echo *)` 等）→ 验证"免批只能靠 allowlist / 权限模式"——**这是 M2 治理缺口的事实依据**（设计 §4 路线 A 副作用预言的实证）；
- 记录：无沙盒时是否存在任何"自动批准"机制。

## 6. 判读与回填

| 步          | 现象 | 原文/证据        | 结论 |
| ----------- | ---- | ---------------- | ---- |
| E0 预检     |      | obs/E0-probe.txt |      |
| E1 原状     |      |                  |      |
| E2 修正     |      |                  |      |
| E3 容器变体 |      |                  |      |
| E4 对照     |      |                  |      |

**裁决树**：

- E2 全绿 → **路线 B（嵌套沙盒）**可行：治理按设计 §4 原案（沙盒 ＋ auto-allow ＋ 网络白名单两层），容器配置要求与 /proc 弱化代价记档；
- E2 失败且 E3 无解 → **路线 A（容器即沙盒）**：治理需重设计（allowlist ＋ 权限中继为主），以 E4 事实为依据。

裁决结果回填设计 §9-1 与 §4（由文档侧执行）。
