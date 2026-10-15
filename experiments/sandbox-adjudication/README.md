# sandbox-adjudication — 沙盒裁决实验包（M2 前置，对应设计 §9-1）

> **目标**：在**真实容器**里判定 CC 官方 bash 沙盒的可行路线——**路线 B 嵌套沙盒**（容器内再套 bwrap）vs **路线 A 容器即沙盒**（不套内层）——产出证据，据此定 M2 治理形态（设计 §4）。
> **官方依据**（`https://code.claude.com/docs/en/sandboxing`，节 *Bubblewrap fails to start inside a container*）：无特权容器内 bwrap 无法挂载新 /proc，报 `Can't mount proc on /newroot/proc: Operation not permitted`；官方的解法＝ `sandbox.enableWeakerNestedSandbox: true`（改为 bind 容器现有 /proc）。**代价**：对沙盒内命令暴露进程信息——官方明说"仅在外层容器已提供隔离边界时使用"，恰是本项目形态（双边界：容器在外、CC 沙盒在内管文件与网络）。
> 纪律：全程**真机**、每步留原文证据（capture-pane 存档），不做纸上过。

## 0. 准备（容器内）

```bash
mkdir -p /opt/sandbox-lab/obs && cd /opt/sandbox-lab
# 从本目录（仓库 experiments/sandbox-adjudication/）把 probe.sh 与 lab-settings.*.json 放进 /opt/sandbox-lab/
bash probe.sh 2>&1 | tee obs/E0-probe.txt
```

E0 预期关键点：`bwrap --proc` 最小复现报 `Operation not permitted`（原状失败）；`unshare -U` 与 seccomp 行的结果记录在案。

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

## 3. E2 路线 B 修正（`enableWeakerNestedSandbox=true`）

改指 `lab-settings.b2.json` 重启（同 §1 步骤）：

- **沙盒起步**：`/sandbox` Dependencies 面板（bwrap/socat/rg 应 ✓；可选 seccomp 缺失属正常）；`echo hi` 应被**自动放行**（auto-allow）；
- **文件边界**：让它写工作区外（如 `/etc/xx`、`~/xx`）→ 预期被拒；记录报错原文；
- **网络白名单**：`curl -sS https://example.com | head -1`（在 allowlist）应通；`curl -sS https://www.baidu.com`（不在）应被拒且提示被拒主机——记录两条原文；
- **手改一次**：`excludedCommands` 加一条（如 `"echo *"`）重启，观察该命令改走审批流（无人值守下会挂起——这正是 M2 权限中继要接的口位）；记录 auto-allow 下仍会走审批的情形（文档列举：deny 规则、`rm` 关键路径、内容级 ask 规则如 `Bash(git push *)`、`VAR=x cmd` 形态等）。

## 4. E3（仅当 E2 仍失败）容器侧配置变体

在 1Panel 给该容器逐项试（每轮只改一个变量、重复 E2 最小用例）：

1. seccomp 放行（若平台有该字段 / `--security-opt seccomp=unconfined` 等价物）；
2. 其它 userns 相关选项。

记录哪一项解封；若平台不支持任何一项 → 判路线 B 不可行。

## 5. E4 路线 A 对照（容器即沙盒）

换 `lab-settings.route-a.json`（`sandbox.enabled=false` ＋ 示例 allowlist）：

- 让它运行 `echo hi` → 观察**无沙盒**时 bash 的审批行为（无人值守下挂起？）；
- permissions.allow（`Bash(echo *)` 等）→ 验证"免批只能靠 allowlist / 权限模式"——**这是 M2 治理缺口的事实依据**（设计 §4 路线 A 副作用预言的实证）；
- 记录：无沙盒时是否存在任何"自动批准"机制。

## 6. 判读与回填

| 步 | 现象 | 原文/证据 | 结论 |
|---|---|---|---|
| E0 预检 | | obs/E0-probe.txt | |
| E1 原状 | | | |
| E2 修正 | | | |
| E3 容器变体 | | | |
| E4 对照 | | | |

**裁决树**：

- E2 全绿 → **路线 B（嵌套沙盒）**可行：治理按设计 §4 原案（沙盒 ＋ auto-allow ＋ 网络白名单两层），容器配置要求与 /proc 弱化代价记档；
- E2 失败且 E3 无解 → **路线 A（容器即沙盒）**：治理需重设计（allowlist ＋ 权限中继为主），以 E4 事实为依据。

裁决结果回填设计 §9-1 与 §4（由文档侧执行）。
