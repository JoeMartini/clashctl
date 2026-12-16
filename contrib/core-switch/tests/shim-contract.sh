#!/usr/bin/env bash
# shim 契约测试：保证转发层在 mihomo / concord 两套 CLI 之间翻译正确，
# 且 argv[0] 保持为调用路径（clashctl 的 pgrep/pkill -f 依赖这一点）。
#
# 用法：
#   bash contrib/core-switch/tests/shim-contract.sh
#   SHIM_CONTRACT_KERNEL=/path/to/real/mihomo bash contrib/core-switch/tests/shim-contract.sh
#
# 说明：参数翻译可以用 bash 脚本桩验证；但 argv[0] 只能用真实 ELF 内核验证——
# 脚本桩经 shebang 执行时，bash 会把 $0 重置成脚本路径，exec -a 的效果看不出来。
set -uo pipefail

SRC_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT

pass=0; fail=0
ok()   { printf '  ✅ %s\n' "$1"; pass=$((pass+1)); }
bad()  { printf '  ❌ %s\n' "$1"; fail=$((fail+1)); }
skip() { printf '  ⏭️  %s\n' "$1"; }
check(){ case "$2" in *"$3"*) ok "$1";; *) bad "$1 (实际: ${2//$'\n'/ })";; esac; }

mkdir -p "$T/bin/cores" "$T/resources" "$T/other"
install -m 755 "$SRC_DIR/core-shim.sh" "$T/bin/mihomo"
ln -sfn mihomo "$T/bin/concord"

# 桩内核：把收到的 argv 原样打印出来（用于参数翻译断言）
for k in mihomo concord; do
  cat >"$T/bin/cores/$k" <<'STUB'
#!/usr/bin/env bash
printf 'ARGS=%s\n' "$*"
STUB
  chmod 755 "$T/bin/cores/$k"
done

CFG="$T/resources/runtime.yaml"; : >"$CFG"

echo "== 1) mihomo 模式：参数原样透传"
echo mihomo >"$T/resources/.active-core"
out=$("$T/bin/mihomo" -d "$T/resources" -f "$CFG")
check "-d/-f 原样透传" "$out" "ARGS=-d $T/resources -f $CFG"

echo "== 2) concord 模式：启动翻译成 run -c … -d <home>"
echo concord >"$T/resources/.active-core"
out=$("$T/bin/mihomo" -d "$T/resources" -f "$CFG")
check "翻译为 run -c/-d" "$out" "ARGS=run -c $CFG -d $T/resources/.concord-home"

echo "== 3) concord 模式：校验翻译成 -t -c <file>"
out=$("$T/bin/mihomo" -d "$T/resources" -f "$CFG" -t)
check "翻译为 -t -c" "$out" "ARGS=-t -c $CFG"

echo "== 4) 经 bin/concord 符号链接调用同样可用（KERNEL_NAME 校验路径）"
out=$("$T/bin/concord" -d "$T/resources" -f "$CFG")
check "符号链接路径可用" "$out" "ARGS=run -c $CFG"

echo "== 5) 实例级状态覆盖全局状态"
echo mihomo >"$T/other/.active-core"
out=$("$T/bin/mihomo" -d "$T/other" -f "$CFG")
check "实例级 mihomo 覆盖全局 concord" "$out" "ARGS=-d $T/other -f $CFG"

echo "== 6) 缺失内核时报错而非静默"
rm -f "$T/bin/cores/concord"
err=$(echo concord >"$T/resources/.active-core"; "$T/bin/mihomo" -d "$T/resources" -f "$CFG" 2>&1); rc=$?
check "打印缺失内核" "$err" "缺少 concord 内核"
[ "$rc" -ne 0 ] && ok "退出码非 0 ($rc)" || bad "退出码应为非 0"

echo "== 7) argv[0] 保持（需要真实 ELF 内核）"
if [ -n "${SHIM_CONTRACT_KERNEL:-}" ] && [ -x "${SHIM_CONTRACT_KERNEL}" ]; then
  install -m 755 "$SHIM_CONTRACT_KERNEL" "$T/bin/cores/mihomo"
  echo mihomo >"$T/resources/.active-core"
  printf 'mixed-port: 17891\nmode: rule\nproxies: []\nrules:\n  - MATCH,DIRECT\n' >"$CFG"
  "$T/bin/mihomo" -d "$T/resources" -f "$CFG" >"$T/kernel.log" 2>&1 &
  pid=$!
  sleep 3
  cmdline=$(tr '\0' ' ' <"/proc/$pid/cmdline" 2>/dev/null || true)
  if [ -n "$cmdline" ]; then
    check "进程 argv[0] 保持为调用路径" "$cmdline" "$T/bin/mihomo"
    check "参数仍为 -d/-f 形态" "$cmdline" "-d $T/resources -f $CFG"
  else
    skip "进程已退出，无法读取 cmdline（见 $T/kernel.log）"
    sed -n '1,5p' "$T/kernel.log"
  fi
  kill "$pid" 2>/dev/null
else
  skip "未提供 SHIM_CONTRACT_KERNEL（真实 ELF 内核），argv[0] 断言跳过"
fi

echo
printf '结果：%d 通过 / %d 失败\n' "$pass" "$fail"
[ "$fail" -eq 0 ] || exit 1
