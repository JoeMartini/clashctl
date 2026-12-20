#!/usr/bin/env bash
# 更新/安装源仓库：默认本 fork，格式必须 owner/repo（避免拼出坏 URL）
set -euo pipefail

TEST_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
REPO_DIR=$(cd -- "$TEST_DIR/.." && pwd -P)

fail() {
    printf 'FAIL: %s\n' "$*" >&2
    exit 1
}

# shellcheck source=/dev/null
. "$REPO_DIR/scripts/install-common.sh"

[ "$(_clashctl_update_repo)" = "JoeMartini/clashctl" ] || fail 'default repo should be JoeMartini/clashctl'
[ "$(CLASHCTL_UPDATE_REPO="" _clashctl_update_repo)" = "JoeMartini/clashctl" ] || fail 'empty repo should fall back to default'
[ "$(CLASHCTL_UPDATE_REPO="my-org/my.repo_1" _clashctl_update_repo)" = "my-org/my.repo_1" ] || fail 'valid owner/repo rejected'

for bad in "no-slash" "a/b/c" "/lead" "trail/" "has space/repo" "own/er!"; do
    if out=$(CLASHCTL_UPDATE_REPO="$bad" _clashctl_update_repo 2>/dev/null); then
        fail "invalid repo accepted: '$bad' -> '$out'"
    fi
done

# 单文件管道入口自带同一份校验（install-common.sh 此时还没加载）
grep -q '_install_bootstrap_repo' "$REPO_DIR/install.sh" || fail 'install.sh missing _install_bootstrap_repo'

printf 'ok\n'
