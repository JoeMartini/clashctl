# core-switch：mihomo ⇄ concord 内核可切换

一层薄的转发（shim）+ 一个切换命令，让 clashctl 在 **mihomo** 与 **concord** 两个内核之间切换，
**不改 clashctl 的任何脚本、不改服务单元**。

适合：想拿 concord 的省内存 / 不同协议实现做对比或应急，但不想替换主线内核。

## 原理

clashctl 与 systemd（或其它 init）都只调用同一个路径 `<home>/bin/mihomo`：

| 调用点 | 形式 |
|---|---|
| `start.sh` / `on.sh` | `service_start` → 服务单元 `ExecStart=<home>/bin/mihomo -d … -f …` |
| `status.sh` / `stop.sh` | 由 `service_state` / `service_main_pid` 探测（systemd 时等价于 `pgrep -fa <home>/bin/mihomo`） |
| 配置校验 | `"$BIN_KERNEL" -d <dir> -f <file> -t`，其中 `BIN_KERNEL=<home>/bin/$CLASHCTL_KERNEL` |

所以把 `bin/mihomo` 换成转发层，其余全部跟着切：

```
bin/mihomo              转发层（本目录 core-shim.sh 安装而来）
bin/concord             → mihomo 的符号链接（供 CLASHCTL_KERNEL=concord 时的校验路径）
bin/cores/mihomo        真实 mihomo
bin/cores/concord       真实 concord
bin/clashcore           切换命令
resources/.active-core  全局内核状态（一行：mihomo / concord）
<工作目录>/.active-core  实例级覆盖，优先级更高
```

两个关键实现细节：

1. **转发必须 `exec -a "<调用路径>"`** 保留 argv[0]。否则进程命令行变成 concord 的参数形态，
   `pgrep -fa <home>/bin/mihomo` 与 `pkill -9 -f <home>/bin/mihomo` 全部失配 —— 表现为「代理关不掉」。
2. **concord 的工作目录（home）必须独立**：`concord run` 会把 profile 复制成 `<home>/config.yaml`。
   转发层因此给它 `<工作目录>/.concord-home`，并顺手把 geodata 与 `rules/` 缓存复制进去；
   若直接指向 `resources/`，会覆盖 `resources/config.yaml`（当前订阅原始配置）。

## 安装

```bash
# 1) 装切换层（当前内核保持 mihomo）
bash contrib/core-switch/install.sh

# 2) 放入 concord 内核（FlClash 包里的 FlClashCore，或自行编译的 concord 二进制）
bash contrib/core-switch/install.sh --concord-bin /path/to/concord

# 3) 可选：面板静态服务（concord 不托管 external-ui，用它替代内核托管的 /ui）
bash contrib/core-switch/install.sh --with-ui --ui-port 9091
```

`CLASHCTL_HOME` 或 `--home` 可指定 clashctl 目录；脚本幂等，可重复执行。

## 使用

```bash
clashcore status      # 当前内核、可用内核与 sha256、探测端口、进程
clashcore concord     # 切到 concord（重启内核，断网数秒，探活成功才返回 0）
clashcore mihomo      # 切回
```

实例级钉住某个内核（比如某个旁路实例始终用 mihomo）：在该实例的工作目录放 `.active-core`。

## 已知差异（concord 侧，来自其 compatibility.md 与实测）

- `external-ui` / `external-ui-url` 被忽略：`/ui` 不提供（501）。面板改用独立静态服务（`--with-ui`），
  REST API 仍兼容（路径、字段、状态码、`Authorization: Bearer`、CORS 与 mihomo 同形）。
- `tun.auto-redir` / `tun.auto-redirect` 被忽略；`tun.stack` 也是无操作项。
- 校验语义不同：不支持的节点会被**隔离**并在 warnings 里报告，**退出码仍是 0**；
  mihomo 则整体失败。所以订阅含 concord 不支持的协议时，clashctl 不会触发订阅转换回退，那些节点被静默跳过。
- `clashupgrade`（走内核自己的 `POST /upgrade`）在 concord 下必然失败（501）。
  切回 mihomo 时正常，且它替换的是 `bin/cores/mihomo`，不会破坏转发层。
- `clashctl ui` 打印的 `http://<ip>:9090/ui` 在 concord 下打不开，用面板静态服务地址。
- 其它 API 差异：`/restart`、`/upgrade`、`/debug`、`/storage`、`/ui` 返回 501；
  连接 id 是十进制而非 UUID；`/group/:name/delay` 每次请求最多 10 个并发探测；
  `PATCH /configs` 只接受 mode/log-level/ipv6/allow-lan/bind-address/mixed-port/tcp-concurrent/find-process-mode/tun。
- 性能：与 mihomo 吞吐持平（回环 100.4%、经节点 98.9%），内存低约 38%。换内核不会变快，省的是内存。

## 回滚 / 卸载

```bash
clashcore mihomo                  # 先切回 mihomo
bash contrib/core-switch/install.sh --uninstall   # 真身移回 bin/mihomo，清掉本层
```

⚠️ 重新跑仓库的 `install.sh` 会把内核重新装到 `bin/mihomo`，**覆盖转发层**；
装完需要重新执行一次 `core-switch/install.sh`。

## 定期更新与兼容性验证

| 文件 | 作用 |
|---|---|
| `tests/shim-contract.sh` | shim 契约测试：参数翻译（mihomo 透传 / concord `run -c … -d` / `-t -c`）、实例级覆盖、缺内核报错；给 `SHIM_CONTRACT_KERNEL=/path/to/mihomo` 时追加**真实 ELF 的 argv[0] 断言**（脚本桩经 shebang 执行会重置 `$0`，看不出 `exec -a` 的效果） |
| `kernel-versions.txt` | 本机验证过的内核版本基线；升级并验收后改这一行 |
| `../../.github/workflows/contrib-compat.yml` | 每周一 + `contrib/**` 变更时：`bash -n`、shellcheck、契约测试、假 home 安装/幂等/状态/卸载、索引敏感文件断言、`.gitignore` 生效断言 |
| `../../.github/workflows/upstream-sync.yml` | 每 6 小时比较上游 master，前进则开 issue（正文附迁移与验收清单） |
| `../../.github/workflows/kernel-watch.yml` | 每天比较 mihomo/concord 最新 release 与基线，落后则开 issue |

内核升级的验收判据（本机执行，CI 不做）：新二进制 `-v` 能跑 → `mihomo -d <dir> -f runtime.yaml -t` 通过 →
备份 `bin/cores/mihomo.<旧版本>` → 替换 → `clashcore mihomo` 重启 → 经 7890 请求 `generate_204` 必须 **204**；
任一步失败就回滚备份。

**concord 特别注意**：concord-net 官方 `x86_64-unknown-linux-gnu` release 在低基线 CPU 上直接 SIGILL
（本机实测 `--version` 就 Illegal instruction）。升 concord 必须换兼容构建，并先过 `shim-contract.sh` 与
真实配置的 `concord -t -c runtime.yaml`；`cores/concord` 一旦换成坏二进制，`clashcore concord` 会立刻崩。

## 凭据与代码分离

本层不读写任何订阅地址或密钥；只碰内核文件与 `.active-core`。
仓库里 `.env`、`resources/profiles.yaml`、`resources/mixin.yaml`、`data/`、`bin/` 均在 `.gitignore` 中，
真实订阅与 token 只存在于本地文件，不进版本库。
