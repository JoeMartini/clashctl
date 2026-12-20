#!/usr/bin/env python3
"""clash-scene-groups —— 按实测能力矩阵生成场景组的完整 mixin.yaml

输入（实测数据，不是猜测）：
  ~/.hermes/state/clash-scene-probe.json    每节点 × 场景 的可达延迟（github/netflix/openai/anthropic/gemini/youtube）
  ~/.hermes/state/clash-github-download.json 每节点的真实吞吐（6MB tarball 实测，作为"大流量能力"指标）

规则（用户要求）：
  · 倍率/限速不是排除条件，只是同档质量的 tiebreaker —— 可以接受高倍率，但要优质
  · 场景不可达 → 排除（真正"不能用"才排除）
  · 质量差（吞吐低）但不是不可用 → 排到列表末尾（"排后"）
  · AI 场景：优先美国可用线路，且用 fallback + 长 interval + lazy 保证出口不频繁变换
  · 大流量场景（Netflix/YouTube/GitHub）：按真实吞吐排序
  · 所有组都用 fallback（保序），并保留 include-all-proxies 作节点改名时的兜底

输出：完整 mixin.yaml 到 ~/.hermes/state/next-mixin.yaml（由 clash-scene-apply 经 clashmixin -e 落地）
"""
import json, re, os, sys

# ---- 集成路径参数化（clashctl fork）：状态落 $CLASHCTL_HOME/data/scene ----
_HOME = os.environ.get("CLASHCTL_HOME") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA = os.environ.get("CLASH_DATA_DIR") or os.path.join(_HOME, "data")
SCENE_DIR = os.environ.get("SCENE_DIR") or os.path.join(_DATA, "scene")

STATE = SCENE_DIR
# 只排除「物理上不可用」的：信息伪节点 + IPv6（宿主无 IPv6 必挂）。
# 倍率 / 勿跑大流量 一律不排除 —— 它们是成本 tiebreaker，不是不可用（用户明确要求）。
JUNK = re.compile(r"(剩余流量|套餐到期|重置剩余|官网|建议|更新软件|更新一次订阅|订阅|IPv6)")
US = re.compile(r"(美国|洛杉矶|圣克拉拉|凤凰城|西雅图|纽约|达拉斯|硅谷|芝加哥|波特兰|迈阿密|亚特兰大|圣何塞)")
# 亚洲线路：Switch 联机首选 —— 跨太平洋 RTT 对实时对战不可接受
ASIA = re.compile(r"(香港|日本|新加坡|台湾|韩国|2x专线|cdn)")

probe = json.load(open(os.path.join(STATE, "probe.json")))
# 吞吐（kbps/rate/slow）统一从 probe json 读 —— clash-scene-throughput 会把真下载结果合并进去。
# 早期版本另读一个 clash-github-download.json，导致吞吐刷新后生成器仍用旧值（接口不一致，踩过）。
R = probe["results"]
def nodes_for(required, metric):
    """返回 (可用节点列表已排序, 被排除的原因统计)"""
    ok, excl = [], {}
    for n, r in R.items():
        if JUNK.search(n) or n in ("PASS-RULE", "REJECT-DROP"):
            excl.setdefault("垃圾/内置", []).append(n); continue
        missing = [s for s in required if not r.get(s)]
        if missing:
            for s in missing: excl.setdefault(s, []).append(n)
            continue
        ok.append(n)

    def lat(n, scenes):                       # 该节点在这些场景里的"最差延迟"（交互类用它）
        vals = [R[n][s] for s in scenes if R[n].get(s)]
        return max(vals) if vals else 99999
    def thr(n):                               # 真实吞吐 kbps（无数据=0，排最后）
        return R[n].get("kbps") or 0
    def cost(n):                              # 成本 tiebreaker：倍率升序，限速靠后
        return (R[n].get("rate") or 1, 1 if R[n].get("slow") else 0)

    if metric == "us_then_latency":
        ok.sort(key=lambda n: (not US.search(n), lat(n, required), cost(n)))
    elif metric == "latency_asia":
        ok.sort(key=lambda n: (not ASIA.search(n), lat(n, required), cost(n)))
    elif metric == "throughput":
        ok.sort(key=lambda n: (-thr(n), lat(n, required), cost(n)))
    else:                                     # latency
        ok.sort(key=lambda n: (lat(n, required), cost(n)))
    return ok, excl

SPECS = [
    dict(name="🎬 流媒体",     req=["netflix"],                      metric="throughput",
         url="https://www.netflix.com/title/81215567", interval=300),
    dict(name="🤖 AI",        req=["openai", "anthropic", "gemini"], metric="us_then_latency",
         url="https://chatgpt.com/cdn-cgi/trace",       interval=600, lazy=True, timeout=10,
         note="美国优先；fallback+长间隔+lazy 保证出口不频繁变换"),
    dict(name="📺 大流量视频",  req=["youtube"],                      metric="throughput",
         url="https://www.youtube.com/generate_204",    interval=300),
    dict(name="📦 GitHub",    req=["github"],                       metric="throughput",
         url="https://github.com",                      interval=300),
    dict(name="🎮 游戏",      req=["nintendo", "games"],            metric="latency_asia",
         url="http://www.gstatic.com/generate_204",     interval=600, lazy=True, timeout=10,
         note="Switch / Steam / 主机平台：联机对延迟与 NAT 类型敏感 → 亚洲线路优先、fallback 保序不漂（出口一变 NAT 可能降级）"),
    dict(name="🌐 常用服务",  req=["telegram", "twitter"],           metric="throughput",
         url="http://www.gstatic.com/generate_204",     interval=600, lazy=True, timeout=10,
         note="Telegram / X：要稳定出口 + 够用带宽。metric 曾用 latency → 香港原生IP 等限速节点（780kbps）"
              "以延迟低排首位，Telegram 发图/视频卡；改 throughput 后 2x专线-香港 排前"),
]

groups_yaml, report = [], []
# 两套口径：
#  场景组（SCENE_EXCLUDE）：只挡「物理不可用」，倍率/限速节点保留 —— 它们是 tiebreaker，不是垃圾
#  主链路兜底（MAIN_EXCLUDE）：挡掉倍率/限速，避免通用流量无意烧倍率
#  原因：mihomo 的 exclude-filter 会过滤组的**全部**候选（含显式 proxies），口径必须精确
SCENE_EXCLUDE = "(剩余流量|套餐到期|重置剩余|官网|建议|更新软件|更新一次订阅|订阅|IPv6)"
MAIN_EXCLUDE = "(剩余流量|套餐到期|重置剩余|到期|官网|建议|更新软件|更新一次订阅|订阅|倍率|勿跑大流量|IPv6)"
for s in SPECS:
    ok, excl = nodes_for(s["req"], s["metric"])
    if len(ok) < 3:
        print(f"!! {s['name']} 可用节点仅 {len(ok)} 个，拒绝生成（保留现有 mixin 不动）")
        sys.exit(1)
    lines = [f'    - name: "{s["name"]}"']
    if s.get("note"): lines.append(f'      # {s["note"]}')
    lines.append("      type: fallback          # 保序：优质在前，只在健康检查失败时切换")
    lines.append("      proxies:")
    for n in ok:
        tag = []
        if R[n].get("kbps"): tag.append(f'{R[n]["kbps"]}kbps')
        if (R[n].get("rate") or 1) > 1: tag.append(f'{R[n]["rate"]}倍率')
        if R[n].get("slow"): tag.append("限速")
        suf = ("   # " + " / ".join(tag)) if tag else ""
        lines.append(f'        - {n}{suf}')
    lines.append("        - ♻️ 自动选择   # 兜底：场景节点全部失效时回落主链路净化组（不中断）")
    lines += [f'      url: "{s["url"]}"',
              f'      interval: {s["interval"]}']
    if s.get("timeout"): lines.append(f'      timeout: {s["timeout"]}')
    if s.get("lazy"):    lines.append("      lazy: true")
    groups_yaml.append("\n".join(lines))
    report.append((s["name"], len(ok), {k: len(v) for k, v in excl.items()}))

# ---- 完整 mixin（固定部分 + 生成的组，可重复运行）----
MIXIN = """mixed-port: 7890
# external-controller 故意不写：订阅自带是 127.0.0.1:9090（只 loopback）。
# 早先 mixin 写成 0.0.0.0:9090 把控制面暴露到内网（review 查出，和 dns.nameserver 一样是过度覆盖）。
external-ui: dist
external-ui-url: https://github.com/Zephyruso/zashboard/releases/latest/download/dist.zip
secret: __SECRET__
allow-lan: true
lan-allowed-ips:
  - 127.0.0.1/8
  - 192.168.0.0/16
bind-address: "*"
authentication:
# - "username:password"

# ---- rule-providers：全部来自 MetaCubeX/meta-rules-dat（mihomo 官方规则数据，每日构建，mrs 二进制格式）----
# proxy: DIRECT —— 实测本机直连 raw.githubusercontent.com / testingcf.jsdelivr.net 都能拉。
# 切勿填业务组：启动瞬间组内健康检查还没跑完，且业务组集体不可用会导致所有规则集更新失败。
rule-providers:
  rp_netflix: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/netflix.mrs"}
  rp_ai: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/category-ai-!cn.mrs"}
  rp_youtube: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/youtube.mrs"}
  rp_github: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/github.mrs"}
  rp_docker: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/docker.mrs"}
  rp_nintendo: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/nintendo.mrs"}
  rp_disney: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/disney.mrs"}
  rp_hbo: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/hbo.mrs"}
  rp_tiktok: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/tiktok.mrs"}
  # category-games-!cn（非 CN 版）：category-games 里含 4399.cn / csgo.com.cn / dota2.com.cn 等 71 个国内域名，
  # 而这个规则集排在 cn_domain 之前 → 国服游戏流量会被送进 🎮 游戏 代理组（review 查出）
  rp_games: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/category-games-!cn.mrs"}
  rp_telegram: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/telegram.mrs"}
  rp_twitter: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/twitter.mrs"}
  rp_bilibili: {type: http, interval: 86400, behavior: domain, format: mrs, proxy: DIRECT, url: "https://testingcf.jsdelivr.net/gh/MetaCubeX/meta-rules-dat@meta/geo/geosite/bilibili.mrs"}

# prepend/append/override/inject 语义见 https://github.com/nelvko/clashctl/discussions/562
rules:
  prepend:
    - DOMAIN,api64.ipify.org,DIRECT # 用于 clashui 获取真实公网 IP
    # 只把这 23 个「category-games-!cn 里的 .cn 域名」单独直连。
    # ⚠️ 不能改成整条 RULE-SET,cn_domain,DIRECT：cn_domain 是整包，会把订阅
    # DOMAIN-SUFFIX,services.googleapis.cn,三毛机场 之类本该走代理的 .cn 也截成 DIRECT（已踩回归）
    - DOMAIN-SUFFIX,csgo.com.cn,DIRECT
    - DOMAIN-SUFFIX,csgo.wmsj.cn,DIRECT
    - DOMAIN-SUFFIX,dota2.com.cn,DIRECT
    - DOMAIN-SUFFIX,dota2.wmsj.cn,DIRECT
    - DOMAIN-SUFFIX,dungeonkeeper.cn,DIRECT
    - DOMAIN-SUFFIX,dungeonkeeper.com.cn,DIRECT
    - DOMAIN-SUFFIX,leagueoflegends.cn,DIRECT
    - DOMAIN-SUFFIX,legendofzelda.cn,DIRECT
    - DOMAIN-SUFFIX,legendofzelda.com.cn,DIRECT
    - DOMAIN-SUFFIX,lpl.com.cn,DIRECT
    - DOMAIN-SUFFIX,lv.queniujq.cn,DIRECT
    - DOMAIN-SUFFIX,mariokart.cn,DIRECT
    - DOMAIN-SUFFIX,mariokart.com.cn,DIRECT
    - DOMAIN-SUFFIX,miitomo.com.cn,DIRECT
    - DOMAIN-SUFFIX,nintendolabo.cn,DIRECT
    - DOMAIN-SUFFIX,nintendoswitch.cn,DIRECT
    - DOMAIN-SUFFIX,nintendoswitch.com.cn,DIRECT
    - DOMAIN-SUFFIX,supermariobros.com.cn,DIRECT
    - DOMAIN-SUFFIX,supersmashbros.cn,DIRECT
    - DOMAIN-SUFFIX,supersmashbros.com.cn,DIRECT
    - DOMAIN-SUFFIX,xboxlive.cn,DIRECT
    - DOMAIN-SUFFIX,xn--mts47c3w9b1qr.cn,DIRECT
    - DOMAIN-SUFFIX,yostar.cn,DIRECT
    # 无现成规则集、只能手写：整段 cloudflare 集合会命中所有 CF 前置站点（误伤），而 mcp 子集不存在
    - DOMAIN-SUFFIX,mcp.cloudflare.com,🤖 AI
    # 国内服务兜底直连（cn_domain 漏掉子域时的保险）
    - RULE-SET,rp_bilibili,DIRECT
    - RULE-SET,rp_netflix,🎬 流媒体
    - RULE-SET,rp_disney,🎬 流媒体
    - RULE-SET,rp_hbo,🎬 流媒体
    - RULE-SET,rp_tiktok,🎬 流媒体
    - RULE-SET,rp_ai,🤖 AI
    - RULE-SET,rp_youtube,📺 大流量视频
    - RULE-SET,rp_github,📦 GitHub
    - RULE-SET,rp_docker,📦 GitHub
    - RULE-SET,rp_nintendo,🎮 游戏
    - RULE-SET,rp_games,🎮 游戏
    - RULE-SET,rp_telegram,🌐 常用服务
    - RULE-SET,rp_twitter,🌐 常用服务
  append:
proxies:
  prepend:
  append:
  override:
proxy-groups:
  prepend:
__GROUPS__
  append:
  override:
    # 主链路净化：订阅自带组会把信息伪节点/IPv6/倍率/限速一起塞进候选，
    # 导致默认出口漂到「剩余流量：xx GB」或「台湾2|5倍率|勿跑大流量」。
    - name: "♻️ 自动选择"
      type: url-test
      include-all-proxies: true
      exclude-filter: "__EXCL__"
      url: "http://www.apple.com/library/test/success.html"
      interval: 300
      timeout: 8
    - name: "三毛机场"
      type: select
      proxies: ["♻️ 自动选择"]
      include-all-proxies: true
      exclude-filter: "__EXCL__"
  inject:
# tun 配置
tun:
  enable: false
  device: clashctl
  stack: system
  auto-route: true
  auto-redir: true
  auto-redirect: true
  auto-detect-interface: true
  dns-hijack:
    - any:53
    - tcp://any:53
  strict-route: true
  exclude-src-port:
dns:
  enable: true
  listen: 0.0.0.0:1053
  enhanced-mode: fake-ip
  # 注意：这里**不写 nameserver** —— 订阅自带的是 DoH（223.5.5.5 / doh.pub / alidns），
  # 早先 mixin 里写了明文 114.114.114.114 + 8.8.8.8，把 DoH 整段覆盖掉了（review 发现的降级）。
"""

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

out = MIXIN.replace("__GROUPS__", "\n".join(groups_yaml)).replace("__EXCL__", MAIN_EXCLUDE).replace("__SECRET__", SEC)
open(os.path.join(STATE, "next-mixin.yaml"), "w").write(out)

print("=== 场景组生成结果 ===")
for name, cnt, excl in report:
    print(f"  {name}: {cnt} 个可用")
    if excl: print(f"      排除: {excl}")
print(f"\n已写出 {STATE}/next-mixin.yaml（{len(out)} 字节）")
