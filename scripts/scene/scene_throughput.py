#!/usr/bin/env python3
"""clash-scene-throughput —— 逐节点真下载测「大流量能力」（吞吐），走副本实例

为什么必须单独测：延迟不能预测吞吐。实测 `香港原生IP-2|勿跑大流量` delay 183ms（中等），
真下载 6MB 时 rc=28 只下到 3.4MB 就超时（790kbps，倒数第一）—— 差 40 倍。
大流量场景（GitHub / YouTube / Netflix）必须按真实吞吐排序，否则会把「延迟好看但传不动」的线路排前。

为什么不碰主链路：起一个独立副本实例（独立端口/独立 -d 目录），在副本上切 global 模式逐节点下载。
生产 7890/9090/1053 完全不受影响。

结果合并进 ~/.hermes/state/clash-scene-probe.json 的 kbps / bytes / complete 字段（clash-scene-groups 读它）。
"""
import json, os, re, shutil, subprocess, sys, time, urllib.request

# ---- 集成路径参数化（clashctl fork）：状态落 $CLASHCTL_HOME/data/scene ----
_HOME = os.environ.get("CLASHCTL_HOME") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA = os.environ.get("CLASH_DATA_DIR") or os.path.join(_HOME, "data")
SCENE_DIR = os.environ.get("SCENE_DIR") or os.path.join(_DATA, "scene")

V2 = _HOME
KERNEL = os.environ.get("CLASH_KERNEL_BIN") or os.path.join(V2, "bin", "mihomo")
WORK = os.path.join(SCENE_DIR, "probe-inst")
STATE = SCENE_DIR
PROBE = os.path.join(STATE, "probe.json")
URL = os.environ.get("CLASH_THROUGHPUT_URL") or (
    "https://codeload.github.com/%s/tar.gz/refs/heads/master"
    % (os.environ.get("CLASHCTL_UPDATE_REPO") or "JoeMartini/clashctl"))
MP, EC, DNSP = 19870, 25090, 1054
def _api_secret():
    """API secret 不在脚本里硬编码：优先环境变量，其次读当前 runtime.yaml / mixin.yaml。"""
    v = os.environ.get("CLASH_API_SECRET")
    if v:
        return v.strip()
    for _p in (os.path.join(_DATA, "runtime.yaml"),
               os.path.join(_DATA, "mixin.yaml")):
        try:
            _m = re.search(r'^secret:\s*["\']?([^\s"\']+)', open(_p).read(), re.M)
            if _m:
                return _m.group(1)
        except OSError:
            pass
    return ""


SEC = _api_secret()
TMO = 35
JUNK = re.compile(r"(剩余流量|套餐到期|重置剩余|官网|建议|更新|IPv6)")
GROUP_TYPES = ("Selector", "URLTest", "Fallback", "LoadBalance", "Relay", "Direct", "Reject", "Compatible", "Pass")

def api(path, host=EC, timeout=20, method="GET", body=None):
    req = urllib.request.Request(f"http://127.0.0.1:{host}{path}",
                                 data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {SEC}", "Content-Type": "application/json"},
                                 method=method)
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read() or b"{}")

def curl(proxy, url, tmo, extra=None):
    p = subprocess.run(["curl", "-sS", "-m", str(tmo), "-o", "/dev/null",
                        "-w", "%{http_code}|%{size_download}|%{time_total}|%{speed_download}",
                        "--proxy", proxy, url] + (extra or []), capture_output=True, text=True)
    parts = (p.stdout or "").strip().split("|")
    d = {"rc": p.returncode, "stderr": (p.stderr or "")[:100]}
    if len(parts) >= 4:
        d.update({"http": parts[0], "bytes": int(float(parts[1] or 0)),
                  "time": float(parts[2] or 0), "kbps": round(float(parts[3] or 0) * 8 / 1000)})
    return d

# ---- 0) 基线：经主链路下载一次，得到"完整字节数" ----
print("基线下载（经主链路 7890）…", flush=True)
base = curl("http://127.0.0.1:7890", URL, 60)
BASE = base.get("bytes") or 0
print(f"  基线 bytes={BASE} time={base.get('time')}s kbps={base.get('kbps')}", flush=True)
if BASE < 1000:
    print("[exit1] 基线下载失败，无法判定完整性"); sys.exit(1)

# ---- 1) 准备副本实例 ----
if os.path.exists(WORK): shutil.rmtree(WORK)
os.makedirs(WORK)
for f in os.listdir(f"{V2}/resources"):
    src, dst = f"{V2}/resources/{f}", f"{WORK}/{f}"
    if f.endswith((".dat", ".mmdb")):
        shutil.copy2(src, dst)
    elif f == "rules" and os.path.isdir(src):
        shutil.copytree(src, dst)
shutil.copy2(f"{V2}/data/runtime.yaml", f"{WORK}/probe.yaml")
subprocess.run([f"{V2}/bin/yq", "-i",
                f'.mixed-port={MP} | .["external-controller"]="127.0.0.1:{EC}" | .dns.listen="127.0.0.1:{DNSP}" '
                f'| .allow-lan=false | .["log-level"]="warning"',
                f"{WORK}/probe.yaml"], check=True)

# ---- 2) 校验并启动 ----
r = subprocess.run([f"{KERNEL}", "-d", WORK, "-f", f"{WORK}/probe.yaml", "-t"],
                   capture_output=True, text=True)
if r.returncode != 0:
    print("[exit1] 副本配置校验失败：", r.stdout[-300:], r.stderr[-300:]); sys.exit(1)
proc = subprocess.Popen([f"{KERNEL}", "-d", WORK, "-f", f"{WORK}/probe.yaml"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
try:
    for i in range(20):
        try:
            api("/version", timeout=4); break
        except Exception:
            time.sleep(1)
    else:
        print("[exit1] 副本实例未就绪"); sys.exit(1)
    print(f"副本实例就绪（{MP}/ {EC}）", flush=True)
    api("/configs", method="PATCH", body={"mode": "global"})

    try:
        nodes = [n for n, v in api("/proxies")["proxies"].items() if v.get("type") not in GROUP_TYPES]
    except Exception as e:
        print(f"[exit1] 无法取节点：{e}"); sys.exit(1)
    testable = [n for n in nodes if not JUNK.search(n)]

    results = {}
    for i, n in enumerate(testable, 1):
        try:
            api("/proxies/GLOBAL", method="PUT", body={"name": n})
        except Exception as e:
            results[n] = {"rc": None, "err": str(e)[:60]}; continue
        time.sleep(0.4)
        d = curl(f"http://127.0.0.1:{MP}", URL, TMO)
        d["complete"] = bool(d.get("rc") == 0 and d.get("bytes") == BASE)
        results[n] = d
        print(f"  [{i}/{len(testable)}] {n[:32]:32s} rc={d.get('rc')} bytes={d.get('bytes')} "
              f"{d.get('time',0):.1f}s {d.get('kbps')}kbps {'OK' if d['complete'] else '!!'}", flush=True)
finally:
    proc.terminate()
    try: proc.wait(timeout=10)
    except Exception: proc.kill()

# ---- 3) 合并进 probe json ----
if not os.path.exists(PROBE):
    print("[exit2] 缺少 clash-scene-probe.json，先跑一次探测"); sys.exit(2)
data = json.load(open(PROBE))
updated = 0
for n, d in results.items():
    if n not in data["results"]:
        continue
    rec = data["results"][n]
    # 测不到就是 0/False：不能保留上一轮的高 kbps，否则 gen 仍把坏节点排前
    rec["kbps"] = int(d.get("kbps") or 0)
    rec["bytes"] = int(d.get("bytes") or 0)
    rec["complete"] = bool(d.get("complete"))
    if "rc" in d:
        rec["rc"] = d["rc"]
    updated += 1
data["throughput_at"] = time.strftime("%F %T")
data["throughput_url"] = URL
data["throughput_base"] = BASE
_tmp = PROBE + ".tmp"
with open(_tmp, "w") as _fh:
    json.dump(data, _fh, ensure_ascii=False, indent=1)
os.replace(_tmp, PROBE)

good = [n for n, d in results.items() if d.get("complete")]
broken = [(n, d) for n, d in results.items() if not d.get("complete")]
print(f"\n吞吐测试完成：完整 {len(good)}/{len(results)}，已合并 {updated} 条到 probe json")
for n, d in broken:
    print(f"  断/残 {n[:32]:32s} rc={d.get('rc')} bytes={d.get('bytes')} kbps={d.get('kbps')}")
shutil.rmtree(WORK, ignore_errors=True)
