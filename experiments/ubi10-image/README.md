# dxkuma-agent-channel · UBI10 基础镜像

> ⚠️ **2026-10-10 迁移注记**：构建物料（Containerfile 与 GitHub Actions 流水线）**已迁往独立构建仓**（含脚本安装 Claude Code 与 ripgrep 修正）；**2026-12-03 起再并入本仓 `image/`（原 silly_mcnulty 仓归档）**。本目录保留设计背景与历史草稿，**勿作为构建源**（会漂移）。

**两用定位**：先服务 `../smoke-channel/` 的冒烟实测（干净环境），随后按生产需要演进——不重建第二套。
产物：`Containerfile`（podman / docker 通用）。本机没有容器运行时，构建在服务器或有 podman/docker 的机器上做。

## 0. 版本锚点（钉死，勿漂移）

| 组件                        | 锚点                        | 备注                                                                                                                               |
| --------------------------- | --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| Python                      | **3.15.0**（2026-10-09 GA） | UBI 仓库最高 3.14；走 uv 托管（`linux-gnu` 构建，glibc 2.17 基线，UBI10 的 2.39 无碍）                                             |
| uv                          | **0.13.0**（2026-10-09）    | 首个 "Add CPython 3.15.0"；uv 可用 Python 列表按版本冻结，**必须 ≥ 0.13.0**                                                        |
| Claude Code                 | 官方 dnf 仓库 `rpm/stable`  | native binary（不依赖 Node、不自更新）；`dnf upgrade claude-code` 升级                                                             |
| tmux / bubblewrap / ripgrep | 从 `almalinux:10` COPY      | **UBI10 仓库没有这三个**（RHEL10 本体有但 UBI 子集剔除）；Alma10 同 el10 / glibc 2.39 兼容                                         |
| socat / git / nodejs 等     | UBI appstream/baseos        | socat ✓、git ✓ 均在；**本镜像不需要 Node**（`@anthropic-ai/sandbox-runtime` 是 CC 内置的，只在"可选 seccomp filter"时才要 npm 装） |

## 1. 构建

```bash
podman build -f Containerfile -t dxkuma/agent-channel-base:dev .    # docker 同理
```

构建期自证断言（任一失败即构建失败）：`ldd` 无缺库、各组件版本可跑、`uv run --python 3.15.0` 可用。
注意：CC binary 需要 **AVX**（构建机与宿主 CPU 都要有；否则 `Illegal instruction`，无 native 绕过方案）。

## 2. 运行（冒烟实测场景）

```bash
podman run -it --rm --name kuma-smoke \
  -v "$PWD/../smoke-channel":/opt/smoke \
  -v kuma-claude-config:/home/kuma/.claude-config \
  -e ANTHROPIC_BASE_URL="$ANTHROPIC_BASE_URL" \
  -e ANTHROPIC_AUTH_TOKEN="$ANTHROPIC_AUTH_TOKEN" \
  dxkuma/agent-channel-base:dev
```

容器内按 `/opt/smoke/README.md` §3/§4 执行（离线预检 → tmux 交互式跑 `--dangerously-load-development-channels`）。
tmux 就绪：`tmux new -s smoke -c /opt/smoke`；从宿主观察/接管：`podman exec -it kuma-smoke tmux attach -t smoke`。

**登录与配置**：只挂 `~/.claude` 不保登录（状态分 `~/.claude/` 与 `~/.claude.json` 两处）——本镜像用
`CLAUDE_CONFIG_DIR=/home/kuma/.claude-config` 收拢到一处，把卷挂到它即可。

## 3. 容器内 bwrap / userns 验证（只读，四条）

```sh
cat /proc/sys/user/max_user_namespaces                 # 0 = userns 被禁（宿主需允许）
unshare -U --map-current-user true                     # EPERM = 被 seccomp 拦（第一层）
bwrap --ro-bind / / --dev /dev --proc /proc -- true    # 挂 proc 失败 = /proc 被 runc 掩码（第二层）
grep " /proc" /proc/self/mountinfo | wc -l             # >1 通常 = /proc 被掩码（线索，非充分）
```

## 4. 两条路线（生产化时的裁决点——冒烟不受影响）

- **路线 A「容器即沙盒」**（官方 devcontainer 支持模式）：非 root + 容器边界 + egress 防火墙（容器网络策略），**不套内层沙盒**。
  参考：code.claude.com/docs/en/sandbox-environments。
- **路线 B「嵌套沙盒」**：CC 沙盒在容器内运行。需要：
  - settings 设 `sandbox.enableWeakerNestedSandbox: true`（官方修复 `/proc` 挂载问题；官方明说"显著削弱安全"，仅当容器本身是边界时用）；
  - podman：`--security-opt unmask=/proc/*`（podman 默认 seccomp 放行 unshare/mount/clone）；docker：`--security-opt seccomp=unconfined` + `apparmor=unconfined`（Ubuntu 宿主）+ `systempaths=unconfined`。
  - **已记录硬伤**：容器内**非 root** 跑新版 CC，apply-seccomp 二次嵌套 userns 写 `/proc/self/setgroups` 得 EACCES——内核硬限制，seccomp/apparmor/cap 都救不了（claude-code #48304 closed as not planned；#56345 证实 `enableWeakerNestedSandbox` 对它无效）。以 root 跑容器内 CC 与 CLI 限制冲突（root 下拒 `--dangerously-skip-permissions`）。
  - **连锁影响（重要）**：`autoAllowBashIfSandboxed`（沙盒内命令自动放行）依赖"沙盒成立"——若走路线 A（无内层沙盒），则"沙盒+auto 放行"的机制不存在，**治理层（监护人制下"哪些命令免批"）要重新设计**。
- 不要设 `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`（会把 `enableWeakerNestedSandbox` 静默强制回 false，claude-code #73786）。

## 5. 待验证清单（构建/首跑时确认）

- [ ] `ldd` 断言全过；若 tmux/bwrap 缺库，按需补：`COPY --from=el10-tools /usr/lib64/<lib> /usr/lib64/`
- [ ] claude dnf repo 字段与 GPG key 导入在实际构建机的行为（若 `gpgcheck` 报错，按报错调整 repo 字段）
- [ ] UBI10 未被官方点名支持 CC（按"RHEL10 用户空间"推断可行）——首跑 `claude -p "ok"` 确认
- [ ] 自定义 API 环境下 channel 门禁（与 smoke-channel §8 记录表第 1 项合并验证）
- [ ] 宿主 userns 策略：RHEL 系默认允许非特权 userns；若宿主加固过（`max_user_namespaces=0`）需先放开
