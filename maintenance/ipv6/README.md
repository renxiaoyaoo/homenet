# IPv6 源地址恢复（Pi，事件驱动、前缀无关）

ISP 不定期轮换 IPv6 前缀时，旧前缀地址在 Pi 上可能仍是 preferred，
但 ISP 边缘已停止承载，导致默认 IPv6 出站断掉。本机制替换临时脚本
`ipv6-src-fix.sh`（曾把默认路由 `src` 写死到某一固定地址，下次轮换要手动改）：

- `ipv6-source-recovery.sh`：幂等调和脚本。枚举 eth0 当前全局地址，
  对每个候选地址做绑定源地址的连通性探测，选出实际可用的地址；
  把仍为 preferred 但探测失败的地址降级为 deprecated，并清除指向
  失联地址的旧默认路由 `src` pin。无可达地址时什么都不改。
- `90-ipv6-source-recovery`：NetworkManager dispatcher，
  在 `up` / `dhcp6-change` / `connectivity-change` 时触发调和。
- `ipv6-source-recovery.timer`：每 5 分钟巡检，作漏事件兜底。

不改路由器 UCI、防火墙、DNS 架构、代理、TUN、WireGuard。
探测目标是可配置的公网 DNS 任播地址（默认 Google / Cloudflare），
不是 Pi 自身地址；脚本与测试夹具中不得出现真实前缀或地址，
只用文档地址 `2001:db8::/32`。

## 安装（Pi，须 Ren 批准后执行；本单只做仓库代码，不直接上 Pi）

部署前先保存快照：NM 配置、地址、路由、容器与相关配置
（`./homenet snapshot`，见 `docs/operations/network-recovery.md`）。

```sh
# 1. 复制脚本与 dispatcher，设权限
cp maintenance/ipv6/ipv6-source-recovery.sh /home/pi/apps/network/homenet/maintenance/ipv6/
chmod 755 /home/pi/apps/network/homenet/maintenance/ipv6/ipv6-source-recovery.sh
cp maintenance/ipv6/90-ipv6-source-recovery /etc/NetworkManager/dispatcher.d/
chmod 755 /etc/NetworkManager/dispatcher.d/90-ipv6-source-recovery

# 2. 安装并启用 timer
cp maintenance/systemd/ipv6-source-recovery.service /etc/systemd/system/
cp maintenance/systemd/ipv6-source-recovery.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now ipv6-source-recovery.timer

# 3. 停用临时脚本（只在新机制验证通过后）
#    临时脚本的 cron（每 5 分钟）与 NM dispatcher 入口全部删除；
#    删除前确认新机制状态文件已写入可用的被选地址。
systemctl status ipv6-source-recovery.timer
cat /var/lib/homenet/ipv6-source-recovery.state
journalctl -t ipv6-source-recovery --since '1 hour ago'
```

## 核对项（与新机制同层变更，配置在 Pi 私有运行目录，不在仓内）

- ddns-go：确认运行配置为外部 URL 探测（`gettype=url`），
  若仍残留 `ipv6reg '@2'`，从运行配置中移除——`@2` 不再作为地址来源。
- qBittorrent：确认监听为 IPv6 通配（`::`），不绑定具体公网地址；
  若曾配置具体地址绑定，改为通配后重启容器，检查监听不再含旧前缀地址。

## 回滚（逐项，任一步失败即停）

```sh
systemctl disable --now ipv6-source-recovery.timer
rm -f /etc/systemd/system/ipv6-source-recovery.*
rm -f /etc/NetworkManager/dispatcher.d/90-ipv6-source-recovery
systemctl daemon-reload
# 按部署前快照恢复 NM、路由、地址与容器状态；必要时恢复临时脚本。
```

## 检查

```sh
sh -n maintenance/ipv6/ipv6-source-recovery.sh
tests/test_ipv6_source_recovery.sh
./homenet privacy --scope public
```
