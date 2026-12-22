#!/usr/bin/env bash
# scene 子命令冒烟测试：加载器能加载 clashscene；scene --help 能输出；未知 action 被拒；
# 不依赖内核/网络（在隔离的假安装目录里 source 加载器）。
set -euo pipefail

TEST_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_DIR=$(cd -- "$TEST_DIR/.." && pwd -P)
WORK_DIR=$(mktemp -d)
trap '/usr/bin/rm -rf -- "$WORK_DIR"' EXIT

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

HOME_DIR="$WORK_DIR/home"
mkdir -p "$HOME_DIR/scripts"
cp -r "$REPO_DIR/scripts/lib" "$HOME_DIR/scripts/lib"
cp -r "$REPO_DIR/scripts/cmd" "$HOME_DIR/scripts/cmd"
cp -r "$REPO_DIR/scripts/scene" "$HOME_DIR/scripts/scene"
printf '1\n' >"$HOME_DIR/.clashctl-format"
: >"$HOME_DIR/.env"
printf 'CLASHCTL_KERNEL=mihomo\n' >>"$HOME_DIR/.env"

export CLASHCTL_HOME="$HOME_DIR"
export CLASHCTL_SRC="$HOME_DIR"
export CLASHCTL_KERNEL=mihomo
export INIT_TYPE=nohup
# shellcheck source=/dev/null
. "$HOME_DIR/scripts/cmd/clashctl.sh"

declare -F clashscene >/dev/null 2>&1 || fail 'subcommand not loaded: clashctl scene (clashscene undefined)'
declare -F _scene_probe >/dev/null 2>&1 || fail 'helper not loaded: _scene_probe'
[ -f "$HOME_DIR/scripts/scene/scene_probe.py" ] || fail 'python helper missing: scene_probe.py'
[ -f "$HOME_DIR/scripts/scene/scene_verify.py" ] || fail 'python helper missing: scene_verify.py'
declare -F _scene_verify >/dev/null 2>&1 || fail 'helper not loaded: _scene_verify'

clashctl scene --help >"$WORK_DIR/help.out" 2>&1 || fail 'clashctl scene --help failed'
grep -q 'scene probe' "$WORK_DIR/help.out" || fail 'scene help missing probe line'
grep -q 'scene verify' "$WORK_DIR/help.out" || fail 'scene help missing verify line'

if clashctl scene not-an-action >"$WORK_DIR/bad.out" 2>&1; then
    fail 'unknown scene action was accepted'
fi
grep -q '未知 scene 子命令' "$WORK_DIR/bad.out" || fail 'unknown scene action had no diagnosis'

# scene cron 只打印，不写系统；行里必须带 CLASHCTL_HOME（cron 环境没有它）
clashctl scene cron >"$WORK_DIR/cron.out" 2>&1 || fail 'clashctl scene cron failed'
grep -q 'clashctl scene refresh' "$WORK_DIR/cron.out" || fail 'scene cron missing refresh line'
grep -q 'CLASHCTL_HOME=' "$WORK_DIR/cron.out" || fail 'scene cron line missing CLASHCTL_HOME'

printf 'ok\n'
