#!/usr/bin/env python3
"""clash-scene-probe —— 探测每个节点在每个场景下的可达性与延迟（无损）

用 mihomo 的 GET /proxies/<node>/delay?url=<scene>：按节点测指定 URL，
不切换当前出口、不影响在用流量。

为什么这样写：
  · **按节点串行**测 6 个场景，并发只开在节点之间 —— 早先版本 8 并发 × 6 场景同时打同一节点，
    把探测自己压垮，出现 `netflix 0/32` 这种假阴性，会把好节点误判为不可用。
  · **双采样**取较小延迟、任一次成功即算可达 —— 单次采样噪声极大
    （同一批节点 YouTube 可达数在 20~29 间跳）。
  · **可达率门禁**：任一场景可达率 < 30% 判定为探测异常，退出码 2，调用方保留上一轮数据、
    不改配置。宁可沿用旧分组，也不要用坏数据把好节点踢出去。

吞吐（大流量能力）由真实下载单独测（clash-scene-throughput，走副本实例），
本脚本只更新延迟矩阵，已有的吞吐字段原样保留。

退出码：0 正常 / 1 内核 API 不可达 / 2 探测异常（可达率过低，数据不可信）
"""
import json, urllib.request, urllib.parse, concurrent.futures, time, re, os, sys

# ---- 集成路径参数化（clashctl fork）：状态落 $CLASHCTL_HOME/data/scene ----
_HOME = os.environ.get("CLASHCTL_HOME") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA = os.environ.get("CLASH_DATA_DIR") or os.path.join(_HOME, "data")
SCENE_DIR = os.environ.get("SCENE_DIR") or os.path.join(_DATA, "scene")

API = os.environ.get("CLASH_API") or "http://127.0.0.1:9090"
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
OUT = os.path.join(SCENE_DIR, "probe.json")

SCENES = {
    "openai":    "https://chatgpt.com/cdn-cgi/trace",
    "anthropic": "https://claude.ai/",
    "gemini":    "https://gemini.google.com/",
    "netflix":   "https://www.netflix.com/title/81215567",
    "youtube":   "https://www.youtube.com/generate_204",
    "github":    "https://github.com/JoeMartini/clashctl",
    # Nintendo：Switch 走代理，联机对延迟敏感。
    # 注意不能用 ctest.cdn.nintendo.net —— 它挑 UA（NX NIFM/），实测返回 000，当健康检查会永远失败。
    "nintendo":  "https://www.nintendo.com/",
    # 常用服务组与游戏组的判据端点（实测经代理均可 200）
    "telegram":  "https://telegram.org/",
    "twitter":   "https://x.com/",
    "games":     "https://store.steampowered.com/",
}
JUNK_PSEUDO = re.compile(r"(剩余流量|套餐到期|重置剩余|官网|建议|更新)")
IPV6 = re.compile(r"IPv6", re.I)
GROUP_TYPES = ("Selector", "URLTest", "Fallback", "LoadBalance", "Relay", "Direct", "Reject", "Compatible", "Pass")
US_RE = re.compile(r"(美国|洛杉矶|圣克拉拉|凤凰城|西雅图|纽约|达拉斯|硅谷|芝加哥|波特兰|迈阿密|亚特兰大|圣何塞)")

MIN_REACH_RATIO = 0.3     # 场景可达率下限，低于此判定探测异常
GATE_EXEMPT = {"nintendo"}  # 例外：Switch 端点数少、可达率天然偏低，不该因此判定整个探测异常
TRIES = 2                 # 每场景采样次数
TMO = 8000                # 单次探测超时 ms
NODE_CONCURRENCY = 4      # 并发只开在节点之间；单节点内部串行

def api_get(path, timeout=25):
    return json.loads(urllib.request.urlopen(
        urllib.request.Request(API + path, headers={"Authorization": f"Bearer {SEC}"}), timeout=timeout).read())

def delay(name, url):
    q = urllib.parse.urlencode({"url": url, "timeout": TMO})
    try:
        return api_get(f"/proxies/{urllib.parse.quote(name, safe='')}/delay?{q}", timeout=TMO / 1000 + 8).get("delay")
    except Exception:
        return None

def sample(name, url):
    vals = [delay(name, url) for _ in range(TRIES)]
    ok = [v for v in vals if v is not None]
    return min(ok) if ok else None

def probe_node(name):
    return name, {s: sample(name, u) for s, u in SCENES.items()}

def rate(n):
    m = re.search(r"(?:^|\|)(\d+)(?:倍率|x)", n, re.I)
    return int(m.group(1)) if m else 1

try:
    pr = api_get("/proxies")["proxies"]
except Exception as e:
    print(f"[exit1] 无法连接内核 API：{e}"); sys.exit(1)

nodes = [n for n, v in pr.items() if v.get("type") not in GROUP_TYPES]
testable = [n for n in nodes if not JUNK_PSEUDO.search(n) and not IPV6.search(n)]
if len(testable) < 5:
    print(f"[exit2] 可测节点仅 {len(testable)} 个，数据不可信"); sys.exit(2)

t0 = time.time()
res = {}
with concurrent.futures.ThreadPoolExecutor(max_workers=NODE_CONCURRENCY) as ex:
    for f in concurrent.futures.as_completed([ex.submit(probe_node, n) for n in testable]):
        try:
            n, r = f.result(); res[n] = r
        except Exception as e:
            print(f"  节点探测异常：{e}")

ok = {s: sum(1 for n in res if res[n].get(s)) for s in SCENES}
print(f"探测完成 {len(res)} 节点 × {len(SCENES)} 场景，用时 {time.time()-t0:.0f}s")
for s, c in ok.items():
    print(f"  {s:10s} 可达 {c}/{len(res)}")

bad = [s for s, c in ok.items()
       if s not in GATE_EXEMPT and c / max(len(res), 1) < MIN_REACH_RATIO]
if bad:
    print(f"[exit2] 场景 {bad} 可达率低于 {MIN_REACH_RATIO:.0%}，判定探测异常 → 保留上一轮数据，不改配置")
    sys.exit(2)

old = {}
if os.path.exists(OUT):
    try: old = json.load(open(OUT)).get("results", {})
    except Exception: old = {}

out = {"probed_at": time.strftime("%F %T"), "scenes": SCENES, "results": {}}
for n, r in res.items():
    rec = dict(r)
    rec["rate"] = rate(n)
    rec["slow"] = "勿跑大流量" in n
    rec["us"] = bool(US_RE.search(n))
    for k in ("kbps", "bytes", "complete"):
        if n in old and k in old[n]: rec[k] = old[n][k]
    out["results"][n] = rec
_tmp = OUT + ".tmp"
with open(_tmp, "w") as _fh:
    json.dump(out, _fh, ensure_ascii=False, indent=1)
os.replace(_tmp, OUT)
print(f"已写入 {OUT}")
