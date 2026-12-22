#!/usr/bin/env bash

# shellcheck disable=SC1091  # 独立 source（测试）时补载依赖；经 clashctl.sh 加载时已存在。
declare -F _clashctl_run_in_bash >/dev/null 2>&1 || . "${BASH_SOURCE[0]%/*}/../lib/shell.sh"

# clashscene —— 场景能力：能力矩阵探测 → 生成保序 fallback 场景组 → 有变化才落地；用量画像；配额守护
# 状态统一在 ${CLASH_DATA_DIR}/scene（data/ 不入库、不参与 update 替换）。
clashscene() {
    if ! _clashctl_in_bash; then
        _clashctl_run_in_bash clashscene "$@"
        return
    fi
    case "${1:-}" in
    -h | --help | "") scene_help ;;
    probe) _scene_probe ;;
    gen) _scene_gen ;;
    apply) _scene_apply ;;
    refresh) _scene_refresh ;;
    throughput) _scene_throughput ;;
    verify) shift; _scene_verify "$@" ;;
    status) _scene_status ;;
    report | usage) shift; _scene_report "$@" ;;
    quota) shift; _scene_quota "$@" ;;
    collect) _scene_collect ;;
    cron) _scene_cron ;;
    *)
        _ui_error "未知 scene 子命令: $1"
        scene_help
        return 1
        ;;
    esac
}

scene_help() {
    cat <<EOF

场景能力（探测能力矩阵 → 生成保序 fallback 场景组 → 有变化才落地）：

  clashctl scene probe        探测节点 × 10 场景（无损：只调 /proxies/<n>/delay）
  clashctl scene gen          从探测数据生成 next-mixin（6 个场景组 + mrs 规则集）
  clashctl scene apply        把 next-mixin 落地（备份 + 合并校验 + 重启；失败回滚）
  clashctl scene refresh      probe → gen → 滞后门禁 → apply（每日 cron 用）
  clashctl scene throughput   真下载吞吐测试（副本实例，不干扰生产链路）
  clashctl scene verify [--file F] [--strict] [--json]
                              内核级验活探针（副本实例 + /proxies/<n>/delay；
                              --file 可验尚未纳入生产的候选；退出码 0/2/1）
  clashctl scene status       展示场景组当前出口与成员数
  clashctl scene report [--top N] [--since YYYY-MM-DD]   使用画像（只读）
  clashctl scene quota [--check]                         订阅配额守护（--check 只报告不切）
  clashctl scene collect      前台运行用量采集器（systemd 常驻）
  clashctl scene cron         打印建议的 crontab 行（只打印，不改系统）

状态目录: ${CLASH_DATA_DIR}/scene
EOF
}

_scene_say() { printf '%s %s\n' "$(date '+%F %T')" "${2:-}" >>"$1"; }

_scene_python() {
    command -v python3 >/dev/null 2>&1 || { _ui_error 'scene 需要 python3（>=3.9）'; return 1; }
}

_scene_dir() {
    local d="${SCENE_DIR:-${CLASH_DATA_DIR}/scene}"
    mkdir -p -- "$d" || return 1
    printf '%s' "$d"
}

_scene_api_url() {
    local addr
    addr=$("$BIN_YQ" '.external-controller // ""' "$CLASH_CONFIG_RUNTIME" 2>/dev/null | tr -d '"')
    case $addr in
    "" | *:0) addr=127.0.0.1:9090 ;;
    0.0.0.0:*) addr="127.0.0.1:${addr##*:}" ;;
    esac
    printf 'http://%s' "$addr"
}

_scene_proxy_port() {
    local p
    p=$("$BIN_YQ" '.mixed-port // ""' "$CLASH_CONFIG_RUNTIME" 2>/dev/null | tr -d '"')
    printf '%s' "${p:-7890}"
}

# 给 python 子脚本准备环境（secret 用 _get_secret，不写进配置文件）
_scene_env() {
    local sd
    sd=$(_scene_dir) || return 1
    export SCENE_DIR="$sd"
    export CLASHCTL_HOME CLASH_DATA_DIR CLASH_API CLASH_API_SECRET CLASH_KERNEL_BIN CLASHCTL_UPDATE_REPO
    CLASH_API=$(_scene_api_url)
    CLASH_API_SECRET=$(_get_secret 2>/dev/null || true)
    CLASH_KERNEL_BIN="${BIN_KERNEL:-${CLASHCTL_HOME}/bin/mihomo}"
}

_scene_probe() {
    _scene_python || return 1
    _scene_env || return 1
    python3 "${CLASHCTL_HOME}/scripts/scene/scene_probe.py"
}

_scene_gen() {
    _scene_python || return 1
    _scene_env || return 1
    python3 "${CLASHCTL_HOME}/scripts/scene/scene_groups.py"
}

_scene_apply() {
    local sd next
    sd=$(_scene_dir) || return 1
    next="$sd/next-mixin.yaml"
    [ -f "$next" ] || { _ui_error "缺少 $next（先跑 clashctl scene gen）"; return 1; }
    if diff -q "$next" "$CLASH_CONFIG_MIXIN" >/dev/null 2>&1; then
        _ui_info '已是目标内容，跳过落地'
        return 0
    fi
    clashmixin --file "$next"
}

_scene_refresh() {
    local sd log p i rc=0
    sd=$(_scene_dir) || return 1
    log="$sd/refresh.log"
    _scene_say "$log" "=== 开始"
    if ! _scene_probe >>"$log" 2>&1; then
        _ui_error "场景探测失败（内核 API 不可达或可达率过低），未改动配置：见 $log"
        return 1
    fi
    if ! _scene_gen >>"$log" 2>&1; then
        _ui_error "场景组生成被拒绝（某场景可用节点不足 3 个），已保留现有配置：见 $log"
        return 1
    fi
    if diff -q "$sd/next-mixin.yaml" "$CLASH_CONFIG_MIXIN" >/dev/null 2>&1; then
        _scene_say "$log" "与当前 mixin 一致，跳过落地（不重启内核）"
        return 0
    fi
    # 滞后门禁：只有「某组首位变了」或「某组成员数变化超过 20%（至少 3 个）」才落地
    python3 - "$sd/next-mixin.yaml" "$CLASH_CONFIG_MIXIN" <<'PY' || rc=$?
import re, sys
def sig(path):
    s = open(path).read(); out = {}
    for m in re.finditer(r'    - name: "([^"]+)"(.*?)(?=\n    - name: |\n  append:)', s, re.S):
        ns = [x.strip() for x in re.findall(r'^\s+- (.+?)(?:\s+#.*)?$', m.group(2), re.M)
              if not x.strip().startswith("name:")]
        out[m.group(1)] = (ns[0] if ns else "", len(ns))
    return out
a = sig(sys.argv[1]); b = sig(sys.argv[2])
first = [k for k in a if k in b and a[k][0] != b[k][0]]
size = [k for k in a if k in b and abs(a[k][1] - b[k][1]) > max(3, b[k][1] * 0.2)]
if not first and not size and a.keys() == b.keys():
    print("首位与规模均无实质变化，跳过落地"); sys.exit(0)
print(f"需落地：首位变化={first} 规模变化={size}"); sys.exit(1)
PY
    if [ "$rc" -eq 0 ]; then
        _scene_say "$log" "滞后门禁：无实质变化，跳过落地"
        return 0
    fi
    _scene_say "$log" "内容有变化 → 落地"
    if ! _scene_apply >>"$log" 2>&1; then
        _scene_say "$log" "!! 落地失败（详见 $log）"
        _ui_error "场景组落地失败（已回滚上一版）：见 $log"
        return 1
    fi
    # 验证而非信任：确认 mixin 真的写成 next-mixin 的内容（落地 ≠ 探活 204）
    if ! diff -q "$sd/next-mixin.yaml" "$CLASH_CONFIG_MIXIN" >/dev/null 2>&1; then
        _scene_say "$log" "!! 落地后 mixin 与 next-mixin 不一致"
        _ui_error "落地未生效（mixin 与 next-mixin 不一致）：见 $log"
        return 1
    fi
    p=""
    for i in 1 2 3 4 5 6; do
        sleep 2
        p=$(curl -sS -m 10 --noproxy "" -x "http://127.0.0.1:$(_scene_proxy_port)" -o /dev/null -w '%{http_code}' \
            https://www.gstatic.com/generate_204 2>/dev/null)
        if [ "$p" = "204" ]; then break; fi
    done
    _scene_say "$log" "落地完成 probe=$p"
    if [ "$p" != "204" ]; then
        _ui_error "场景组已更新，但探活=$p（见 $log 与 clashctl log）"
        return 1
    fi
    return 0
}

_scene_throughput() {
    _scene_python || return 1
    _scene_env || return 1
    python3 "${CLASHCTL_HOME}/scripts/scene/scene_throughput.py"
}

# 内核级验活探针：副本 mihomo 实例 + /proxies/<n>/delay（--file 可验候选，--json 给监视器）
_scene_verify() {
    _scene_python || return 1
    _scene_env || return 1
    # secret 用探针自己的随机值：不把生产 secret 传给探针实例，也不读它
    unset CLASH_API_SECRET
    python3 "${CLASHCTL_HOME}/scripts/scene/scene_verify.py" "$@"
}

_scene_status() {
    _scene_python || return 1
    _scene_env || return 1
    python3 - <<'PY'
import json, os, urllib.request
api = os.environ["CLASH_API"]; sec = os.environ.get("CLASH_API_SECRET", "")
try:
    pr = json.loads(urllib.request.urlopen(
        urllib.request.Request(api + "/proxies", headers={"Authorization": "Bearer " + sec}),
        timeout=15).read())["proxies"]
except Exception as e:
    print("无法连接内核 API:", e); raise SystemExit(1)
for k, v in pr.items():
    if v.get("type") == "Fallback" or k in ("GLOBAL",):
        print(f"  {k:12s} n={len(v.get('all') or []):3d} now={v.get('now', '-')}")
PY
}

_scene_report() {
    _scene_python || return 1
    _scene_env || return 1
    python3 "${CLASHCTL_HOME}/scripts/scene/scene_report.py" "$@"
}

_scene_collect() {
    _scene_python || return 1
    _scene_env || return 1
    # 常驻进程不能冻死 secret：collector 每次请求自己重读 runtime.yaml（secret 轮换后无需重启）
    unset CLASH_API_SECRET
    export -n CLASH_API_SECRET 2>/dev/null || true
    exec env -u CLASH_API_SECRET python3 "${CLASHCTL_HOME}/scripts/scene/scene_collector.py"
}

_scene_cron() {
    local home="${CLASHCTL_HOME}" sd
    sd=$(_scene_dir) || return 1
    printf '# clashctl scene —— 建议的 crontab（按需取用；本命令只打印，不改系统）\n'
    printf '# 必须带 CLASHCTL_HOME：cron 环境没有它，clashctl 会报「安装迁移未完成」\n'
    cat <<EOF
0 7 * * *    CLASHCTL_HOME=${home} /bin/bash -c '. "${home}/scripts/cmd/clashctl.sh" && clashctl scene refresh' >>${sd}/cron.log 2>&1
0 6 * * 0    CLASHCTL_HOME=${home} /bin/bash -c '. "${home}/scripts/cmd/clashctl.sh" && clashctl scene throughput' >>${sd}/cron.log 2>&1
0 9 * * *    CLASHCTL_HOME=${home} /bin/bash -c '. "${home}/scripts/cmd/clashctl.sh" && clashctl scene quota' >>${sd}/cron.log 2>&1
EOF
}

_scene_quota() {
    local check_only=0
    if [ "${1:-}" = "--check" ]; then check_only=1; fi
    _scene_python || return 1
    local sd log state threshold
    sd=$(_scene_dir) || return 1
    log="$sd/quota-guard.log"
    state="$sd/quota-guard.json"
    threshold="${QUOTA_THRESHOLD:-20}"
    case $threshold in "" | *[!0-9.]*) threshold=20 ;; esac
    local eval_out CUR="" TARGET="" DECISION="" SUMMARY=""
    eval_out=$(python3 - "$BIN_YQ" "$CLASH_PROFILES_META" "$threshold" <<'PY'
import subprocess, sys, json, datetime
yq, meta, threshold = sys.argv[1], sys.argv[2], float(sys.argv[3])
try:
    d = json.loads(subprocess.run([yq, "-o=json", ".", meta], capture_output=True, text=True).stdout)
except Exception:
    print("DECISION=noop"); print("SUMMARY='订阅元数据不可读'"); print("CUR='' TARGET=''"); sys.exit(0)
rows = []
for p in d.get("profiles") or []:
    name, url, ui = p.get("name"), p.get("url", ""), p.get("userinfo") or ""
    if url:
        try:
            import urllib.request
            req = urllib.request.Request(url, headers={"User-Agent": "clash-verge/v2.4.0"})
            with urllib.request.urlopen(req, timeout=25) as r:
                hdr = r.headers.get("subscription-userinfo")
            if hdr:
                ui = hdr
        except Exception:
            pass
    kv = {}
    for part in ui.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            kv[k.strip()] = v.strip()
    def g(k):
        try: return int(kv.get(k, 0))
        except Exception: return 0
    total, up, down = g("total"), g("upload"), g("download")
    used = up + down
    rows.append({"name": name, "total": total, "used": used, "remain": total - used if total else 0,
                 "pct": ((total - used) / total * 100) if total else None})
def q(s):
    return "'" + str(s).replace("'", "'\\''") + "'"
use = d.get("use")
cur = next((r for r in rows if r["name"] == use), None)
others = [r for r in rows if r["name"] != use and r["total"]]
best = max(others, key=lambda r: r["pct"]) if others else None
if not cur or cur["pct"] is None:
    print("DECISION=noop"); print(f"SUMMARY={q('当前订阅无用量信息（' + str(use) + '）')}"); print("CUR='' TARGET=''"); sys.exit(0)
summary = f"{cur['name']} 剩 {cur['remain']/1024**3:.1f}GiB ({cur['pct']:.1f}%)"
if best:
    summary += f" | 备选 {best['name']} 剩 {best['remain']/1024**3:.1f}GiB ({best['pct']:.1f}%)"
if cur["pct"] < threshold and best and best["pct"] > cur["pct"] + 10:
    print("DECISION=switch"); print(f"CUR={q(cur['name'])}"); print(f"TARGET={q(best['name'])}"); print(f"SUMMARY={q(summary)}")
elif cur["pct"] < threshold:
    print("DECISION=warn"); print(f"CUR={q(cur['name'])}"); print("TARGET=''"); print(f"SUMMARY={q(summary + ' | 两份都不充裕')}")
else:
    print("DECISION=keep"); print(f"CUR={q(cur['name'])}"); print("TARGET=''"); print(f"SUMMARY={q(summary)}")
PY
    ) || eval_out=""
    if [ -n "$eval_out" ]; then eval "$eval_out" 2>/dev/null || DECISION=""; fi
    case $DECISION in
    keep | noop | warn | switch) ;;
    *) DECISION="" ;;
    esac
    if [ -z "$DECISION" ]; then
        _scene_say "$log" "配额检查异常（未拿到合法决策），未做任何变更"
        echo "⚠️ 订阅配额检查失败（见 $log），未做任何变更"
        return 1
    fi
    _scene_say "$log" "check use='$CUR' decision=$DECISION :: $SUMMARY"
    printf '{"time":"%s","use":"%s","decision":"%s","target":"%s","summary":"%s"}\n' \
        "$(date '+%F %T')" "$CUR" "$DECISION" "$TARGET" "${SUMMARY//\"/}" >"$state"
    case $DECISION in
    keep | noop) return 0 ;;
    warn)
        echo "⚠️ 订阅配额偏低：$SUMMARY"
        echo "   已做：未切换（两份都不充裕）；需要你：考虑续费或调整用量"
        return 0
        ;;
    switch)
        if [ -z "$TARGET" ]; then
            _scene_say "$log" "!! 决策为 switch 但 TARGET 为空，跳过"
            echo "⚠️ 配额守护内部错误：目标订阅为空，未切换"
            return 1
        fi
        if [ "$check_only" = 1 ]; then
            echo "（--check）建议切换：$CUR → $TARGET"
            echo "   $SUMMARY"
            return 0
        fi
        local out p
        out=$(clashsub use "$TARGET" 2>&1) || out="(切换命令返回非 0)"
        sleep 4
        p=$(curl -sS -m 10 --noproxy "" -x "http://127.0.0.1:$(_scene_proxy_port)" -o /dev/null -w '%{http_code}' \
            https://www.gstatic.com/generate_204 2>/dev/null)
        _scene_say "$log" "switched to '$TARGET' probe=$p :: ${out:0:200}"
        echo "🔄 订阅已切换：$CUR → $TARGET（低于 ${threshold}% 阈值）"
        echo "   $SUMMARY"
        echo "   已做：clashctl sub use '$TARGET'，探活=$p"
        if [ "$p" != "204" ]; then
            echo "   需要你：探活异常，看 $log 与 clashctl log"
            return 1
        fi
        return 0
        ;;
    esac
}
