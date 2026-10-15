#!/bin/bash
# 沙盒裁决 E0 预检（只读）：环境能力与依赖。用法：bash probe.sh
echo "== id =="
id
echo "== claude =="
claude --version
echo "== bwrap =="
bwrap --version
echo "== socat =="
socat -V 2>&1 | head -1
echo "== ripgrep =="
rg --version | head -1
echo "== seccomp 状态（2=被过滤）=="
grep -i seccomp /proc/self/status
echo "== userns：unshare -U =="
unshare -U true && echo "unshare OK" || echo "unshare FAIL($?)"
echo "== bwrap 最小复现（挂新 /proc，预期失败）=="
bwrap --ro-bind / / --proc /proc true && echo "bwrap-proc OK" || echo "bwrap-proc FAIL($?)"
echo "== bwrap 弱化复现（不挂新 /proc）=="
bwrap --ro-bind / / true && echo "bwrap-plain OK" || echo "bwrap-plain FAIL($?)"
echo "== uid_map =="
cat /proc/self/uid_map
echo "== userns 内核侧鉴别：max_user_namespaces =="
cat /proc/sys/user/max_user_namespaces 2>&1
echo "== userns 内核侧鉴别：unprivileged_userns_clone（Debian 系专有键）=="
cat /proc/sys/kernel/unprivileged_userns_clone 2>/dev/null || echo "（无此键：非 Debian 系补丁内核）"
echo "== apparmor userns 限制（可能不存在）=="
sysctl kernel.apparmor_restrict_unprivileged_userns 2>&1 | head -1
