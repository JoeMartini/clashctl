#!/usr/bin/env bash

# shellcheck disable=SC1091  # 独立 source（测试）时补载依赖；经 clashctl.sh 加载时已存在。
declare -F _clashctl_run_in_bash >/dev/null 2>&1 || . "${BASH_SOURCE[0]%/*}/../lib/shell.sh"

clashmixin() {
    if ! _clashctl_in_bash; then
        _clashctl_run_in_bash clashmixin "$@"
        return
    fi
    case "$1" in
    -h | --help)
        mixin_help
        return 0
        ;;
    -e)
        "${EDITOR:-vim}" "$CLASH_CONFIG_MIXIN" && {
            _merge_config_restart && _okcat "配置更新成功，已重启生效"
        }
        ;;
    -f | --file)
        local file=${2:-}
        [ -n "$file" ] || { _errorcat '用法: clashctl mixin --file <文件>'; return 1; }
        [ -f "$file" ] || { _errorcat "文件不存在: $file"; return 1; }
        local backup="${CLASH_CONFIG_MIXIN}.bak-file-$(date +%Y%m%d-%H%M%S)"
        cp -a "$CLASH_CONFIG_MIXIN" "$backup" 2>/dev/null || true
        cp -- "$file" "$CLASH_CONFIG_MIXIN" || return 1
        local rc=0
        _merge_config_restart || rc=$?
        if [ "$rc" -eq 0 ]; then
            _okcat "配置更新成功，已重启生效"
            return 0
        fi
        # rc=1: 合并/校验失败，runtime 未变 → 还还原 mixin 即一致
        # rc=2: 合并成功(runtime 已变)但重启失败 → 还 mixin 后需再合并一次让 runtime 跟上
        cp -a "$backup" "$CLASH_CONFIG_MIXIN" 2>/dev/null || true
        if [ "$rc" -eq 2 ]; then
            _merge_config_restart >/dev/null 2>&1 || true
        fi
        _errorcat "配置更新失败(rc=$rc)，已回滚 mixin（备份 $backup）"
        return "$rc"
        ;;
    -r)
        less "$CLASH_CONFIG_RUNTIME"
        ;;
    -c)
        less "$CLASH_CONFIG_BASE"
        ;;
    *)
        less "$CLASH_CONFIG_MIXIN"
        ;;
    esac
}

mixin_help() {
    cat <<EOF

- 查看 Mixin 配置：$CLASH_CONFIG_MIXIN
  clashctl mixin

- 编辑 Mixin 配置
  clashctl mixin -e

- 查看原始订阅配置：$CLASH_CONFIG_BASE
  clashctl mixin -c

- 查看运行时配置：$CLASH_CONFIG_RUNTIME
  clashctl mixin -r

EOF
}
