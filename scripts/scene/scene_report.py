#!/usr/bin/env python3
"""clash-usage-report —— 使用画像与分流优化建议（只读，不改任何配置）

数据源：
  ~/.hermes/state/clash-usage.db   常驻采集器落库的真实路由决策（host → 规则 → 组 → 节点 + 字节）
  <clashctl>/data/mihomo.log       内核日志（可选，作为历史补充）

输出四块：
  1) 场景组实际命中  —— 哪些规则真的在干活
  2) 漏网候选        —— 走主链路/直连但高频的域名（该不该归类，交给人/子代理判断）
  3) 节点实际服务情况 —— 合成探测排的首位 vs 真实在服务的节点
  4) 从未被选中的节点 —— 长期没承担流量，可能排序合理、也可能是坏的

用法：clash-usage-report [--log <path>] [--top N]
"""
import argparse, collections, os, re, sqlite3, sys, time

# ---- 集成路径参数化（clashctl fork）：状态落 $CLASHCTL_HOME/data/scene ----
_HOME = os.environ.get("CLASHCTL_HOME") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA = os.environ.get("CLASH_DATA_DIR") or os.path.join(_HOME, "data")
SCENE_DIR = os.environ.get("SCENE_DIR") or os.path.join(_DATA, "scene")

DB = os.path.join(SCENE_DIR, "usage.db")
def _pick_log():
    """内核日志位置随安装方式不同：archive→data/mihomo.log，systemd→/var/log/<kernel>.log。"""
    for c in (os.path.join(_DATA, "mihomo.log"), os.path.join(_DATA, "clash.log"),
              "/var/log/mihomo.log", "/var/log/clash.log"):
        if os.path.exists(c):
            return c
    return os.path.join(_DATA, "mihomo.log")


DEFAULT_LOG = _pick_log()
SCENES = ("🎬 流媒体", "🤖 AI", "📺 大流量视频", "📦 GitHub", "🎮 游戏", "🌐 常用服务")
LOG_RE = re.compile(r"\[(TCP|UDP)\] [\d.:a-fA-F]+:\d+ --> (.+):(\d+) "
                    r"match (\w+)\(([^)]*)\)(?:.*?using ([^\[]+)\[([^\]]+)\])?")
TIME_RE = re.compile(r'time="([^"]+)"')

def from_db():
    if not os.path.exists(DB):
        return None
    con = sqlite3.connect(DB, timeout=10)
    rows = list(con.execute("SELECT host,rule_type,rule_payload,grp,node,hits,bytes_down FROM routes"))
    con.close()
    return rows

def from_log(path, since=None):
    """since: 'YYYY-MM-DD' —— 只看该日期之后的行。
    必须能按时间过滤：日志里含修复前的历史（净化前主链路会漂到 5倍率/IPv6 节点），
    混在一起会把『已修好的老毛病』当成当前状态报出来。"""
    rows = []
    with open(path, errors="ignore") as f:
        for line in f:
            m = LOG_RE.search(line)
            if not m:
                continue
            if since:
                t = TIME_RE.search(line)
                if t and t.group(1)[:len(since)] < since:
                    continue
            _, host, _p, rt, rp, g, n = m.groups()
            rows.append((host, rt, rp, (g or "DIRECT").strip(), (n or "").strip(), 1, 0))
    return rows

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default=DEFAULT_LOG)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--since", default=time.strftime("%F"),
                    help="只看该日期(含)之后的日志，默认今天；填 all 表示不过滤")
    a = ap.parse_args()

    rows = from_db() or []
    src = "采集器 sqlite"
    if a.log and os.path.exists(a.log):
        since = None if a.since == "all" else a.since
        log_rows = from_log(a.log, since)
        rows += log_rows
        src += f" + 内核日志({a.since} 起, {len(log_rows)} 条)"
    if not rows:
        print("没有可分析的数据（采集器还没积累）"); return

    hits = collections.Counter(); by_host = collections.defaultdict(collections.Counter)
    for host, rt, rp, grp, node, h, dn in rows:
        hits[host] += max(h, 1)
        by_host[host][grp] += max(h, 1)
    print(f"数据源：{src}")
    print(f"路由记录 {len(rows)} 条 | 不同域名 {len(hits)} 个\n")

    print("== 1) 场景组实际命中 ==")
    scene_hosts = {s: [h for h in by_host if any(s in g for g in by_host[h])] for s in SCENES}
    for s in SCENES:
        n = len(scene_hosts[s])
        print(f"  {s:12s} {n:3d} 个域名" + ("   ← 长期 0 命中说明规则没生效或服务没在用" if n == 0 else ""))

    print(f"\n== 2) 漏网候选（走主链路/直连，按频次 Top {a.top}）==")
    main_hosts = {h: c for h, c in hits.items() if not any(s in g for g in by_host[h] for s in SCENES)}
    for h, c in collections.Counter(main_hosts).most_common(a.top):
        route = "直连" if any("DIRECT" in g for g in by_host[h]) else "主链路"
        print(f"  {c:5d}次  {h[:46]:46s} {route}")

    print("\n== 3) 节点实际服务情况 ==")
    node_hits = collections.Counter()
    for host, rt, rp, grp, node, h, dn in rows:
        if node:
            node_hits[node] += max(h, 1)
    for n, c in node_hits.most_common(10):
        print(f"  {c:5d}次  {n}")

    print("\n== 4) 提示 ==")
    print("  · 上面第 2 块是「该不该补规则」的输入：高频走主链路的域名族值得归类，低频的不用管")
    print("  · 判断某域名归哪个场景要结合服务性质（地区要求/是否大流量/风控），别只看频次")

if __name__ == "__main__":
    main()
