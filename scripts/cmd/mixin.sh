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
        if [ -f "$CLASH_CONFIG_MIXIN" ]; then
            cp -a "$CLASH_CONFIG_MIXIN" "$backup" || { _errorcat "备份 mixin 失败，未做任何改动"; return 1; }
        fi
        cp -- "$file" "$CLASH_CONFIG_MIXIN" || return 1
        local rc=0
        _merge_config_restart || rc=$?
        if [ "$rc" -eq 0 ]; then
            _okcat "配置更新成功，已重启生效"
            _mixin_prune_file_backups
            return 0
        fi
        # rc=1: 合并/校验失败，runtime 未变 → 还原 mixin 即一致
        # rc=2: 合并成功(runtime 已变)但重启失败 → 还原 mixin 后再合并一次让 runtime 跟上
        if [ -f "$backup" ]; then
            if cp -a "$backup" "$CLASH_CONFIG_MIXIN"; then
                if [ "$rc" -eq 2 ]; then
                    _merge_config_restart >/dev/null 2>&1 || _errorcat "回滚后重新合并失败，请手动核对 mixin 与 runtime"
                fi
                _errorcat "配置更新失败(rc=$rc)，已回滚 mixin（备份 $backup）"
            else
                _errorcat "配置更新失败(rc=$rc)，且回滚 mixin 失败！请手动从 $backup 恢复"
            fi
        else
            _errorcat "配置更新失败(rc=$rc)；原本没有 mixin（无备份可回滚），当前 mixin 为提交内容"
        fi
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

# 只保留最近 5 份 --file 备份（否则每次落地都堆一份 .bak-file-*）
_mixin_prune_file_backups() {
    local f
    for f in $(ls -1t -- "${CLASH_CONFIG_MIXIN}".bak-file-* 2>/dev/null | tail -n +6); do
        rm -f -- "$f"
    done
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
