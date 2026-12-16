#!/usr/bin/env bash
# 安装 / 卸载「内核可切换」层
#
# 安装做的事：把 bin/mihomo 真身移到 bin/cores/mihomo，把转发层放到 bin/mihomo，
# 装上 bin/clashcore 切换命令，并按需安装面板静态服务。
# 卸载做的事：把真身移回原位并清掉本层文件。
#
# 用法：
#   bash contrib/core-switch/install.sh                 # 装切换层（当前内核保持 mihomo）
#   bash contrib/core-switch/install.sh --concord-bin /path/to/concord
#   bash contrib/core-switch/install.sh --with-ui --ui-port 9091
#   bash contrib/core-switch/install.sh --status
#   bash contrib/core-switch/install.sh --uninstall
#
# 环境变量：CLASHCTL_HOME 可指定 clashctl 目录（默认取本脚本所在仓库根）
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HOME_DIR="${CLASHCTL_HOME:-$(cd -- "$SCRIPT_DIR/../.." && pwd)}"
CONCORD_BIN=""
UI_PORT=9091
WITH_UI=0
ACTION=install

usage() {
  sed -n '2,16p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

while [ $# -gt 0 ]; do
  case "$1" in
    --home) HOME_DIR="${2:-}"; shift 2 ;;
    --concord-bin) CONCORD_BIN="${2:-}"; shift 2 ;;
    --ui-port) UI_PORT="${2:-}"; shift 2 ;;
    --with-ui) WITH_UI=1; shift ;;
    --status) ACTION=status; shift ;;
    --uninstall) ACTION=uninstall; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数: $1"; usage; exit 1 ;;
  esac
done

BIN="$HOME_DIR/bin"
RES="$HOME_DIR/resources"
CORES="$BIN/cores"
KERNEL="$BIN/mihomo"
SHIM_MARK='CLASHCTL_CORE_SHIM'
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
UNIT_NAME="clash-ui.service"

die() { echo "❌ $*" >&2; exit 1; }
info() { echo "  $*"; }

is_shim() { [ -f "$KERNEL" ] && head -n2 "$KERNEL" 2>/dev/null | grep -q "$SHIM_MARK"; }
is_elf() { [ -f "$1" ] && [ "$(head -c4 "$1" 2>/dev/null | od -An -tx1 | tr -d ' \n')" = "7f454c46" ]; }

need_home() {
  [ -d "$BIN" ] || die "找不到内核目录: $BIN（用 --home 指定 clashctl 目录）"
  [ -d "$RES" ] || die "找不到配置目录: $RES"
}

do_status() {
  if [ -x "$BIN/clashcore" ]; then
    exec "$BIN/clashcore" status
  fi
  echo "切换层未安装（缺少 $BIN/clashcore）"
  is_shim && echo "但 bin/mihomo 已是转发层，建议重跑 install.sh" || info "bin/mihomo: $(is_elf "$KERNEL" && echo 真实内核 || echo 未知)"
}

do_uninstall() {
  need_home
  if [ -f "$UNIT_DIR/$UNIT_NAME" ]; then
    systemctl --user stop "$UNIT_NAME" 2>/dev/null && info "已停止 $UNIT_NAME"
    systemctl --user disable "$UNIT_NAME" 2>/dev/null
    if head -n1 "$UNIT_DIR/$UNIT_NAME" 2>/dev/null | grep -q 'managed by clashctl core-switch'; then
      rm -f "$UNIT_DIR/$UNIT_NAME" && info "已移除 $UNIT_DIR/$UNIT_NAME"
    else
      info "$UNIT_DIR/$UNIT_NAME 不是本层生成的，保留"
    fi
  fi
  if is_shim; then
    if is_elf "$CORES/mihomo"; then
      mv -f "$CORES/mihomo" "$KERNEL" && info "已把 mihomo 真身移回 $KERNEL"
    else
      die "bin/mihomo 是转发层，但 $CORES/mihomo 不是可执行内核，拒绝删除转发层（避免内核丢失）"
    fi
  else
    info "bin/mihomo 不是转发层，跳过恢复"
  fi
  rm -f "$BIN/concord" "$BIN/clashcore"
  rm -f "$UNIT_DIR/UNIT_NAME"
  info "已删除 bin/concord、bin/clashcore"
  info "保留 $CORES（内含 concord 等内核）与 $RES/.active-core，如需彻底清理请手动删除"
  echo "✅ 卸载完成"
}

do_install() {
  need_home
  mkdir -p "$CORES"

  if is_shim; then
    info "检测到 bin/mihomo 已是转发层，跳过内核搬迁"
  elif is_elf "$KERNEL"; then
    if is_elf "$CORES/mihomo"; then
      die "bin/cores/mihomo 已存在，且 bin/mihomo 仍是真实内核；请先确认哪个是你想保留的"
    fi
    mv -f "$KERNEL" "$CORES/mihomo" || die "移动内核失败"
    info "mihomo 真身已移至 $CORES/mihomo"
  else
    die "bin/mihomo 既不是转发层也不是可执行内核"
  fi

  install -m 755 "$SCRIPT_DIR/core-shim.sh" "$KERNEL" || die "安装转发层失败"
  info "转发层已安装: $KERNEL"
  ln -sfn mihomo "$BIN/concord"
  info "符号链接已建立: bin/concord → mihomo"
  install -m 755 "$SCRIPT_DIR/clashcore" "$BIN/clashcore" || die "安装切换命令失败"
  info "切换命令已安装: $BIN/clashcore"

  if [ -n "$CONCORD_BIN" ]; then
    [ -x "$CONCORD_BIN" ] || die "concord 内核不可执行: $CONCORD_BIN"
    install -m 755 "$CONCORD_BIN" "$CORES/concord" || die "安装 concord 内核失败"
    info "concord 内核已安装: $CORES/concord"
  elif [ ! -x "$CORES/concord" ]; then
    info "提示：未提供 concord 内核（--concord-bin），当前只能用 mihomo"
  fi

  if [ ! -f "$RES/.active-core" ]; then
    printf 'mihomo\n' >"$RES/.active-core"
    info "已写入默认内核状态: resources/.active-core = mihomo"
  else
    info "沿用现有内核状态: $(head -n1 "$RES/.active-core")"
  fi

  if [ "$WITH_UI" = 1 ]; then
    [ -d "$RES/dist" ] || die "找不到面板静态文件目录: $RES/dist"
    mkdir -p "$UNIT_DIR"
    sed -e "s#@PORT@#$UI_PORT#g" -e "s#@DIST_DIR@#$RES/dist#g" \
      "$SCRIPT_DIR/clash-ui.service.in" >"$UNIT_DIR/$UNIT_NAME" || die "生成服务单元失败"
    systemctl --user daemon-reload 2>/dev/null
    systemctl --user enable --now "$UNIT_NAME" 2>/dev/null || info "systemctl --user 不可用，单元已写到 $UNIT_DIR/$UNIT_NAME"
    info "面板静态服务: http://<host>:$UI_PORT/（后端填 http://<host>:9090 与 secret）"
  fi

  echo "✅ 安装完成"
  echo
  echo "下一步："
  echo "  $BIN/clashcore status           # 看当前内核与探测端口"
  echo "  $BIN/clashcore concord          # 切到 concord（会重启内核，断网数秒）"
  echo "  $BIN/clashcore mihomo           # 切回 mihomo"
}

case "$ACTION" in
  install) do_install ;;
  uninstall) do_uninstall ;;
  status) do_status ;;
esac
