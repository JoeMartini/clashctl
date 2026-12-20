#!/usr/bin/env python3
"""clash-usage-collector —— 采集真实使用数据（只读内核 API，不改任何配置）

为什么必须常驻：mihomo 只保留「当前活动连接」，不留历史。短连接（API 调用、心跳）
在轮询间隔内就关闭了，低频快照必然漏。所以：
  · 订阅 /logs 流 —— 每条连接建立时的路由决策都带 host / 命中规则 / 组 / 节点，一条不漏
  · 每 30s 抓一次 /connections —— 拿各连接的累计字节（日志里没有流量大小）

落库：~/.hermes/state/clash-usage.db（sqlite）
  routes(host, rule_type, rule_payload, grp, node, hits, bytes_down, bytes_up, first_seen, last_seen)

这份数据是「分流规则持续优化」的唯一依据：
  · 哪些域名走了场景组、哪些漏到主链路（geolocation-!cn）→ 规则该补哪里
  · 各场景组真实承担了多少流量、哪个节点实际在服务 → 排序是否合理
  · 长期没被选中的节点、实际在服务的节点名单
"""
import json, os, re, sqlite3, sys, threading, time, urllib.request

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


def _auth_headers():
    """每次调用都重读 secret：secret 轮换后常驻进程无需重启就能跟上
    （踩过：secret 从 6位→24位轮换后，旧进程拿旧 secret 401，静默断流 8.7 小时）。"""
    return {"Authorization": f"Bearer {_api_secret()}"}
DB = os.path.join(SCENE_DIR, "usage.db")
SNAPSHOT_EVERY = 30

# [TCP] 127.0.0.1:60200 --> www.netflix.com:443 match DomainSuffix(netflix.com) using 🎬 流媒体[加拿大]
LOG_RE = re.compile(r"\[(TCP|UDP)\] [\d.:a-fA-F]+:\d+ --> (.+):(\d+) "
                    r"match (\w+)\(([^)]*)\)(?:.*?using ([^\[]+)\[([^\]]+)\])?")

def db():
    con = sqlite3.connect(DB, timeout=15)
    con.execute("""CREATE TABLE IF NOT EXISTS routes(
        host TEXT, rule_type TEXT, rule_payload TEXT, grp TEXT, node TEXT,
        hits INTEGER DEFAULT 0, bytes_down INTEGER DEFAULT 0, bytes_up INTEGER DEFAULT 0,
        first_seen TEXT, last_seen TEXT, PRIMARY KEY(host, grp, node))""")
    con.execute("""CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)""")
    return con

def touch(host, rule_type, rule_payload, grp, node, down=0, up=0):
    now = time.strftime("%F %T")
    try:
        con = db()
        con.execute("""INSERT INTO routes(host,rule_type,rule_payload,grp,node,hits,bytes_down,bytes_up,first_seen,last_seen)
                       VALUES(?,?,?,?,?,1,?,?,?,?)
                       ON CONFLICT(host,grp,node) DO UPDATE SET
                         hits=hits+1, last_seen=excluded.last_seen,
                         rule_type=excluded.rule_type, rule_payload=excluded.rule_payload,
                         bytes_down=MAX(bytes_down, excluded.bytes_down),
                         bytes_up=MAX(bytes_up, excluded.bytes_up)""",
                    (host, rule_type, rule_payload, grp, node, down, up, now, now))
        con.commit(); con.close()
    except Exception as e:
        print(f"  [warn] 落库失败 {host}: {e}", flush=True)

def api(path, timeout=20):
    return json.loads(urllib.request.urlopen(
        urllib.request.Request(API + path, headers=_auth_headers()), timeout=timeout).read())

def log_loop():
    """常驻读日志流；断了就重连。"""
    while True:
        try:
            req = urllib.request.Request(f"{API}/logs?level=info",
                                         headers=_auth_headers())
            with urllib.request.urlopen(req, timeout=120) as r:
                print("已连接日志流", flush=True)
                for raw in r:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("{"):
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if ev.get("type") != "info":
                        continue
                    m = LOG_RE.search(ev.get("payload", ""))
                    if not m:
                        continue
                    _, host, _port, rule_type, payload, grp, node = m.groups()
                    touch(host, rule_type, payload, (grp or "").strip(), (node or "").strip())
        except Exception as e:
            print(f"日志流断开，5s 后重连：{e}", flush=True)
            time.sleep(5)

def snapshot_loop():
    """定期抓活动连接拿字节数（日志里没有流量大小）。"""
    while True:
        try:
            d = api("/connections")
            for c in d.get("connections") or []:
                md = c.get("metadata") or {}
                host = md.get("host") or md.get("destinationIP") or "?"
                ch = c.get("chains") or []
                grp = ch[1] if len(ch) > 1 else (ch[0] if ch else "")
                node = ch[0] if ch else ""
                rec = c.get("rule", ""), c.get("rulePayload", "")
                now = time.strftime("%F %T")
                con = db()
                con.execute("""INSERT INTO routes(host,rule_type,rule_payload,grp,node,hits,bytes_down,bytes_up,first_seen,last_seen)
                               VALUES(?,?,?,?,?,0,?,?,?,?)
                               ON CONFLICT(host,grp,node) DO UPDATE SET
                                 bytes_down=MAX(bytes_down, excluded.bytes_down),
                                 bytes_up=MAX(bytes_up, excluded.bytes_up),
                                 last_seen=excluded.last_seen""",
                            (host, rec[0], rec[1], grp, node,
                             c.get("download", 0), c.get("upload", 0), now, now))
                con.commit(); con.close()
            con = db()
            con.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('last_snapshot',?)",
                        (time.strftime("%F %T"),))
            con.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('total_up',?)", (str(d.get("uploadTotal", 0)),))
            con.execute("INSERT OR REPLACE INTO meta(k,v) VALUES('total_down',?)", (str(d.get("downloadTotal", 0)),))
            con.commit(); con.close()
        except Exception as e:
            print(f"  快照失败：{e}", flush=True)
        time.sleep(SNAPSHOT_EVERY)

if __name__ == "__main__":
    print(f"clash-usage-collector 启动，落库 {DB}", flush=True)
    db().close()
    threading.Thread(target=snapshot_loop, daemon=True).start()
    log_loop()
