#!/usr/bin/env python3
"""clashctl scene verify —— 内核级验活探针（副本 mihomo 实例 + /proxies/<n>/delay）

机制（借 wzdnzd/aggregator 的验证思路，改写成通用版）：
  把候选节点写进一份**探针专属的副本 mihomo 配置**，起一个只属于探针的内核实例
  （随机空闲端口 + 随机 secret + 独立 -d 目录），再走内核 REST API
  `GET /proxies/<node>/delay?timeout=<ms>&url=<url>` 让**内核亲自**完成一次真实 HTTPS 请求。
  返回的 delay = 该节点端到端跑通这次请求的毫秒数（含协议握手/ TLS / DNS / 路由）。

为什么必须内核级、不能用 TCP 探测：
  · 端口 OPEN 不能证明隧道可用 —— VLESS / Reality / Hysteria2 / TUIC / QUIC 这类协议
    TCP 探测天然无效，「端口通而隧道不通」是踩过的坑。
  · delay API 是内核按真实协议栈拨号，握手失败 / TLS 失败 / 账号被拒都会在这里现形。

判据（与上游一致）：
  · 每个节点依次过 targets（默认 generate_204 + Cloudflare trace，两家独立供应商），任一失败即短路判死；
  · delay > 0 且 <= --delay-ms 才算过；失败重试带 30~200ms 抖动，避免同节点被连打；
  · --strict 追加一个 10MiB 大文件 target（上游同款做法）。**它只是又一个可达性 target，不是吞吐测试**：
    实测 10MiB target 的 delay 227ms（≈370Mbps，不可能）→ 内核 delay API 量的是首字节时间。
    吞吐只有 scene throughput（curl 走副本 mixed-port 真下到底）能测，别拿本脚本的 strict 当吞吐。

边界（别当它全能）：
  · 内核 delay 只证「通且快」，**判不了出口 IP 归属 / 锁区解锁**（要另取 trace / ipinfo）；
    「能连通」和「能解锁」是两条独立结论。
  · 探针实例的端口 / secret / -d 目录全部临时，**不碰生产 7890 / 9090 / 1053**，也不读生产 secret。
  · 只吃 clash/mihomo 配置或 proxies yaml；机场订阅 URL、非 clash 格式（ss:// 列表、base64 订阅）
    要先转换（subconverter），本脚本不做转换。

退出码：0 全部通过 / 2 有节点未通过（结论可信）/ 1 工具或内核失败（没测出结论）
"""
import argparse, concurrent.futures, json, os, random, re, secrets, shutil, socket
import subprocess, sys, time, urllib.parse, urllib.request

_HOME = os.environ.get("CLASHCTL_HOME") or os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
_DATA = os.environ.get("CLASH_DATA_DIR") or os.path.join(_HOME, "data")
SCENE_DIR = os.environ.get("SCENE_DIR") or os.path.join(_DATA, "scene")
KERNEL = os.environ.get("CLASH_KERNEL_BIN") or os.path.join(_HOME, "bin", "mihomo")
YQ = os.environ.get("CLASH_YQ_BIN") or os.path.join(_HOME, "bin", "yq")
WORK = os.path.join(SCENE_DIR, "verify-inst")
OUT = os.path.join(SCENE_DIR, "verify.json")
PYPROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 探针不走任何代理

JUNK = re.compile(r"(剩余流量|套餐到期|重置剩余|官网|建议|更新|距离)")
IPV6 = re.compile(r"IPv6", re.I)
GROUP_TYPES = ("Selector", "URLTest", "Fallback", "LoadBalance", "Relay",
               "Direct", "Reject", "Compatible", "Pass")

# 两个独立供应商的 target：都过才算活（单点 target 会把偶尔 503 的站点判成节点死）。
# ⚠️ 别用 aggregator 那个 YouTube remote.js 当默认：实测同一个节点在它上面随机 503
#    （新加坡1 204=240ms 时它 503），会把活节点报成 DEAD —— 假阴性来源。
DEFAULT_TARGETS = [
    "https://www.gstatic.com/generate_204",
    "https://www.cloudflare.com/cdn-cgi/trace",
]
STRICT_TARGET = "https://cachefly.cachefly.net/10mb.test"


# ---------------------------------------------------------------- 参数
def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        prog="clashctl scene verify",
        description="内核级验活探针：副本 mihomo 实例 + /proxies/<n>/delay（不碰生产实例）",
    )
    ap.add_argument("--file", metavar="PATH", help="候选来源（clash/mihomo yaml 或 proxies yaml）；不给则用当前 runtime.yaml")
    ap.add_argument("--targets", metavar="U1,U2", help="自定义验活 target（逗号分隔），覆盖默认两个")
    ap.add_argument("--strict", action="store_true", help="追加一个 10MiB 大文件 target（首字节可达性校验，非吞吐）")
    ap.add_argument("--strict-url", default=STRICT_TARGET, help="strict target 默认 " + STRICT_TARGET)
    ap.add_argument("--delay-ms", type=int, default=5000, help="延迟阈值 ms，超过即判不可用（默认 5000）")
    ap.add_argument("--timeout-ms", type=int, default=5000, help="内核单次请求超时 ms（默认 5000）")
    ap.add_argument("--retries", type=int, default=2, help="每个 target 的尝试次数（默认 2）")
    ap.add_argument("--threads", type=int, default=16, help="节点间并发（默认 16；单节点内部串行）")
    ap.add_argument("--limit", type=int, default=0, help="只测前 N 个（0=全部）")
    ap.add_argument("--include-junk", action="store_true", help="连信息伪节点 / IPv6 节点一起测（默认跳过）")
    ap.add_argument("--list", action="store_true", help="只列出将测的节点，不起内核")
    ap.add_argument("--json", action="store_true", help="stdout 只输出 json（给监视器用）")
    ap.add_argument("--quiet", action="store_true", help="不打印逐节点行")
    ap.add_argument("--out", default=OUT, help="结果 json 落点（默认 %s）" % OUT)
    ap.add_argument("--keep", action="store_true", help="保留副本实例工作目录（排障用）")
    return ap.parse_args(argv)


# ---------------------------------------------------------------- 读候选
def _run_yq(args):
    p = subprocess.run([YQ] + args, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"yq 失败: {(p.stderr or p.stdout).strip()[:160]}")
    return p.stdout


def load_proxies(path):
    """从 clash/mihomo yaml（或 json）取 proxies 列表；不依赖 PyYAML（走 clashctl 自带的 yq）。"""
    if path == "-":
        data = json.loads(sys.stdin.read() or "[]")
        return data.get("proxies", data) if isinstance(data, dict) else data
    if not os.path.exists(path):
        raise RuntimeError(f"候选文件不存在: {path}")
    if path.endswith(".json"):
        raw = json.load(open(path, encoding="utf-8"))
        return raw.get("proxies", raw) if isinstance(raw, dict) else raw
    if not os.path.exists(YQ):
        raise RuntimeError(f"缺 yq（{YQ}），无法解析 yaml 候选")
    txt = _run_yq(["-o=json", ".proxies // []", path])
    return json.loads(txt or "[]")


def select_nodes(proxies, include_junk):
    """去重改名 + 过滤信息伪节点 / IPv6。返回 [(显示名, proxy_dict)]。"""
    seen, out = set(), []
    for p in proxies:
        if not isinstance(p, dict) or not p.get("name") or not p.get("type"):
            continue
        if p.get("type") in GROUP_TYPES:
            continue
        name = str(p["name"])
        if not include_junk and (JUNK.search(name) or IPV6.search(name)):
            continue
        alias, n = name, 1
        while alias in seen:  # mihomo 不允许重名节点，重名加后缀（上游同样处理）
            n += 1
            alias = f"{name} #{n}"
        seen.add(alias)
        item = dict(p)
        item["name"] = alias
        out.append((alias, item, name))
    return out


# ---------------------------------------------------------------- 最小 YAML 写出（不依赖 PyYAML）
_PLAIN = re.compile(r"^[A-Za-z0-9_./:@+\- ]+$")
_BOOLISH = {"null", "true", "false", "yes", "no", "on", "off", "~"}


def _scalar(v):
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (int, float)):
        return str(v)
    s = str(v)
    if _PLAIN.match(s) and s.strip() == s and s.lower() not in _BOOLISH and not s.startswith(("-", "?")):
        return s
    return json.dumps(s, ensure_ascii=False)


def dump_yaml(obj, level=0):
    pad = "  " * level
    lines = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = k if _PLAIN.match(k) and k.lower() not in _BOOLISH else json.dumps(k, ensure_ascii=False)
            if isinstance(v, (dict, list)) and v:
                lines.append(f"{pad}{key}:")
                lines.extend(dump_yaml(v, level + 1))
            elif isinstance(v, dict):
                lines.append(f"{pad}{key}: {{}}")
            elif isinstance(v, list):
                lines.append(f"{pad}{key}: []")
            else:
                lines.append(f"{pad}{key}: {_scalar(v)}")
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)) and item:
                sub = dump_yaml(item, level + 1)
                lines.append(f"{pad}- {sub[0].strip()}")
                lines.extend(sub[1:])
            else:
                lines.append(f"{pad}- {_scalar(item)}")
    return lines


# ---------------------------------------------------------------- 探针实例
def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def prepare_workspace(nodes):
    """建独立 -d 目录 + 写探针配置。返回 (mp, controller_port, secret)。"""
    if os.path.exists(WORK):
        shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK, exist_ok=True)
    res = os.path.join(_HOME, "resources")
    if os.path.isdir(res):  # geodata 只软链，别每次复制 27MB
        for f in os.listdir(res):
            if f.endswith((".dat", ".mmdb")):
                try:
                    os.symlink(os.path.join(res, f), os.path.join(WORK, f))
                except OSError:
                    pass
    mp, ec = free_port(), free_port()
    while ec == mp:
        ec = free_port()
    sec = secrets.token_hex(16)  # 探针自己的 secret，与生产无关
    cfg = {
        "mixed-port": mp,
        "allow-lan": False,
        "mode": "rule",
        "log-level": "warning",
        "external-controller": f"127.0.0.1:{ec}",
        "secret": sec,
        "dns": {"enable": False},
        "tun": {"enable": False},
        "proxies": [p for _, p, _ in nodes],
        "rules": ["MATCH,DIRECT"],
    }
    path = os.path.join(WORK, "verify.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(dump_yaml(cfg)) + "\n")
    return mp, ec, sec, path


def api_get(base, secret, path, timeout=10):
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {secret}"})
    return json.loads(PYPROXY.open(req, timeout=timeout).read() or b"{}")


def start_instance(cfg_path):
    r = subprocess.run([KERNEL, "-d", WORK, "-f", cfg_path, "-t"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("探针配置校验失败: " + ((r.stderr or r.stdout) or "").strip()[-400:])
    proc = subprocess.Popen([KERNEL, "-d", WORK, "-f", cfg_path],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return proc


def wait_ready(base, secret, proc, tries=24):
    for _ in range(tries):
        if proc.poll() is not None:
            raise RuntimeError("探针内核已退出")
        try:
            api_get(base, secret, "/version", timeout=3)
            return True
        except Exception:
            time.sleep(0.5)
    raise RuntimeError("探针内核未就绪")


def delay_of(base, secret, name, url, timeout_ms, attempts):
    """内核级 delay：让内核用该节点真跑一次 url。返回 ms 或 None。"""
    q = urllib.parse.urlencode({"timeout": timeout_ms, "url": url})
    path = "/proxies/%s/delay?%s" % (urllib.parse.quote(name, safe=""), q)
    for a in range(max(1, attempts)):
        try:
            v = api_get(base, secret, path, timeout=timeout_ms / 1000 + 10).get("delay")
            if v is not None and float(v) > 0:
                return round(float(v), 1)
        except Exception:
            pass
        if a < attempts - 1:
            time.sleep(random.randint(30, 200) / 1000)  # 上游同款抖动，别连打同一节点
    return None


def probe_one(base, secret, name, targets, args, strict_url=None):
    rec = {"alive": True, "delay_ms": None, "targets": {}}
    ok_delays = []
    for url in targets:
        d = delay_of(base, secret, name, url, args.timeout_ms, args.retries)
        rec["targets"][url] = d
        if d is None or d > args.delay_ms:
            rec["alive"] = False
            rec["failed_target"] = url
            break
        ok_delays.append(d)
        if strict_url and url == strict_url:
            rec["strict_delay_ms"] = d
    if ok_delays:
        rec["delay_ms"] = min(ok_delays)
    return rec


# ---------------------------------------------------------------- 主流程
def main(argv=None):
    args = parse_args(argv)
    targets = [u.strip() for u in (args.targets.split(",") if args.targets else DEFAULT_TARGETS) if u.strip()]
    strict_url = None
    if args.strict and args.strict_url not in targets:
        strict_url = args.strict_url
        targets = targets + [strict_url]
    source = args.file or os.path.join(_DATA, "runtime.yaml")

    try:
        proxies = load_proxies(source)
    except Exception as e:
        print(f"[exit1] 读取候选失败：{e}")
        return 1
    nodes = select_nodes(proxies, args.include_junk)
    if args.limit > 0:
        nodes = nodes[: args.limit]
    if not nodes:
        print(f"[exit1] 没有可测节点（来源 {source}，共 {len(proxies)} 条代理）")
        return 1
    if args.list:
        for alias, _, orig in nodes:
            print(f"{alias}\t{'同名去重(原: %s)' % orig if alias != orig else orig}")
        print(f"共 {len(nodes)} 个候选")
        return 0

    t0 = time.time()
    try:
        mp, ec, sec, cfg_path = prepare_workspace(nodes)
        proc = start_instance(cfg_path)
    except Exception as e:
        print(f"[exit1] 探针实例启动失败：{e}")
        return 1
    base = f"http://127.0.0.1:{ec}"
    results = {}
    try:
        wait_ready(base, sec, proc)
        try:
            loaded = {n for n, v in api_get(base, sec, "/proxies").get("proxies", {}).items()
                      if v.get("type") not in GROUP_TYPES}
        except Exception:
            loaded = set()
        names = [n for n, _, _ in nodes if n in loaded] if loaded else [n for n, _, _ in nodes]
        missing = [n for n, _, _ in nodes if loaded and n not in loaded]
        if missing:
            print(f"  内核拒载 {len(missing)} 个节点（配置非法）：{missing[:3]}")
        if not args.json and not args.quiet:
            print(f"探针实例就绪（mixed={mp} controller={ec}，独立 -d），"
                  f"共 {len(names)} 个节点 × {len(targets)} target")

        def work(n):
            return n, probe_one(base, sec, n, targets, args, strict_url)

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.threads)) as ex:
            futs = [ex.submit(work, n) for n in names]
            done = 0
            for f in concurrent.futures.as_completed(futs):
                done += 1
                try:
                    n, rec = f.result()
                except Exception as e:
                    print(f"  探测异常：{e}")
                    continue
                results[n] = rec
                if not args.json and not args.quiet:
                    tag = "OK " if rec["alive"] else "DEAD"
                    extra = f" strict={rec['strict_delay_ms']}ms" if rec.get("strict_delay_ms") else ""
                    print(f"  [{done}/{len(names)}] {tag} {rec['delay_ms'] and str(rec['delay_ms'])+'ms' or '-'}"
                          f" {n[:40]}{extra}")
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=10)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        if not args.keep:
            shutil.rmtree(WORK, ignore_errors=True)

    alive = [n for n, r in results.items() if r["alive"]]
    dead = [n for n, r in results.items() if not r["alive"]]
    out = {
        "verified_at": time.strftime("%F %T"),
        "source": source,
        "targets": targets,
        "strict_url": strict_url,
        "delay_ms": args.delay_ms,
        "timeout_ms": args.timeout_ms,
        "summary": {
            "total": len(results),
            "alive": len(alive),
            "dead": len(dead),
            "candidates": len(nodes),
            "elapsed_s": round(time.time() - t0, 1),
        },
        "results": results,
    }
    if args.out:
        try:
            os.makedirs(os.path.dirname(args.out), exist_ok=True)
            tmp = args.out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(out, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, args.out)
        except Exception as e:
            print(f"结果写出失败：{e}", file=sys.stderr)

    if args.json:
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(f"\n验活完成：{len(alive)}/{len(results)} 通过，{len(dead)} 不可用，"
              f"用时 {time.time()-t0:.0f}s（阈值 {args.delay_ms}ms）")
        if dead:
            for n in dead:
                r = results[n]
                tgt = (r.get("failed_target") or "").split("/")[2] if r.get("failed_target") else "-"
                print(f"  不可用 {n[:40]:40s} 卡在 {tgt}")
        if args.out:
            print(f"结果已写入 {args.out}")
    return 2 if dead else 0


if __name__ == "__main__":
    sys.exit(main())
