#!/usr/bin/env bash
# CLASHCTL_CORE_SHIM —— 内核转发层：让 clashctl / 服务管理器在 mihomo 与 concord 之间切换
#
# 由 contrib/core-switch/install.sh 安装到 <home>/bin/mihomo。
# 真实内核放在 <home>/bin/cores/：
#   bin/cores/mihomo   原 mihomo 二进制
#   bin/cores/concord  concord 内核（可选）
#
# 内核选择（先命中者生效）：
#   <工作目录>/.active-core        实例级覆盖
#   <home>/resources/.active-core  全局默认
#   都没有 → mihomo
#
# 为什么必须 exec -a：clashctl 用 `pgrep -fa <home>/bin/mihomo` 判活、
# `pkill -9 -f <home>/bin/mihomo` 停止。若直接 exec 真实内核，argv[0] 会变成
# concord 的参数形态，这两条全部失配，表现为「代理关不掉」。
set -uo pipefail

SELF="$0"
SELF_ABS="$(readlink -f "$SELF")"
HERE="$(dirname "$SELF_ABS")"
BASE="$(dirname "$HERE")"
CORE_DIR="$HERE/cores"
GLOBAL_STATE="$BASE/resources/.active-core"

# ---- 解析 mihomo 风格参数（clashctl / 服务管理器只用到这些） ----
dir=""
file=""
check=0
args=("$@")
i=0
while [ "$i" -lt "${#args[@]}" ]; do
  a="${args[$i]}"
  case "$a" in
    -d|--directory) i=$((i+1)); dir="${args[$i]:-}" ;;
    -f|--config|-c) i=$((i+1)); file="${args[$i]:-}" ;;
    -t|--test)      check=1 ;;
  esac
  i=$((i+1))
done
[ -z "$dir" ] && dir="$BASE/resources"

# ---- 选内核 ----
core=""
for st in "$dir/.active-core" "$GLOBAL_STATE"; do
  if [ -r "$st" ]; then
    core="$(head -n1 "$st" | tr -d '[:space:]')"
    [ -n "$core" ] && break
  fi
done
[ -z "$core" ] && core="mihomo"

case "$core" in
  concord)
    CORE_BIN="$CORE_DIR/concord"
    [ -x "$CORE_BIN" ] || { echo "[core-shim] 缺少 concord 内核: $CORE_BIN" >&2; exit 1; }
    # concord 的 home 必须独立于工作目录：run 会把 profile 复制成 <home>/config.yaml
    CHOME="${CONCORD_HOME:-$dir/.concord-home}"
    mkdir -p "$CHOME"
    # 缺 geodata / 规则缓存会加载失败，从工作目录就手边复制
    for f in Country.mmdb GEOIP.metadb GEOIP.dat geoip.dat geosite.dat GeoSite.dat; do
      [ -f "$dir/$f" ] && [ ! -e "$CHOME/$f" ] && cp -f "$dir/$f" "$CHOME/$f"
    done
    [ -d "$dir/rules" ] && [ ! -e "$CHOME/rules" ] && cp -r "$dir/rules" "$CHOME/rules"
    if [ "$check" = 1 ]; then
      exec -a "$SELF" "$CORE_BIN" -t -c "$file"
    else
      exec -a "$SELF" "$CORE_BIN" run -c "$file" -d "$CHOME"
    fi
    ;;
  mihomo|*)
    CORE_BIN="$CORE_DIR/mihomo"
    [ -x "$CORE_BIN" ] || { echo "[core-shim] 缺少 mihomo 内核: $CORE_BIN" >&2; exit 1; }
    exec -a "$SELF" "$CORE_BIN" "$@"
    ;;
esac
