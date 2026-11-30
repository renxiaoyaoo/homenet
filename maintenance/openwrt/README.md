# OpenWrt Ops

主路由运行位置是 `/root/`。仓库里的脚本是可恢复副本。

## 常用脚本

- `mihomo-policy-on.sh`：把需要代理的 LAN 流量策略路由到 Pi。
- `mihomo-policy-off.sh`：移除 LAN 到 Pi 的策略路由。
- `mihomo-watchdog.sh`：只维持 Pi 代理/DNS 故障回退，不再触碰 WAN，避免代理故障改变宽带现场。检查记录：`logread | grep mihomo-watchdog`。
- `wan-watchdog.sh`：独立、默认禁用的 WAN 重拨工具。只有明确设置 `ENABLED=1` 并单独安装为服务时才会重拨；事故诊断期间保持禁用。
- `strict-egress-on.sh`：保留 Pi 的公网 IPv6，阻止普通 LAN 客户端以原生 IPv6、外部 53 或 853 绕开家庭 DNS/代理，并把公网 IPv6 的 80/443/51820 入站限定到 Pi。
- `strict-egress-off.sh`：显式回滚上述规则；日常恢复优先使用变更前的 `/root/firewall.*.backup`。
- `wifi-radio1-guard.sh`：主路由 5G radio1 启动失败后的重试。开机 45 秒后才检查；仅在 radio1 未起来时执行 `wifi up radio1`，两次尝试至少间隔 3 分钟，不重启已在线的无线。线上安装位置是 `/root/wifi-radio1-guard.sh`，cron 每分钟运行一次。
- `wrt-room-backhaul-guard.sh`：房间 AP 无线回程的保守自愈。开机 3 分钟后开始检查 STA 关联和主网关连通性；连续 3 次失败才只重启 `radio1`，两次恢复至少间隔 15 分钟。它只缩短故障恢复时间，不能替代改善摆位或有线回程。
- `homenet-rescue.sh`：完全断网时的手动逃生开关。`direct` 只撤销 Pi 代理策略、临时 strict-egress 和 Pi DNS 依赖，不修改 WAN、Wi-Fi、LAN 或 DHCP 地址；`normal` 精确恢复切换前的 DHCP/防火墙配置与 watchdog 状态。
- `presence-report.sh`：OpenWrt / WRT Room presence 上报脚本。线上 `presence-watch` 每 5 秒检查一次，变化稳定约 8 秒后立即上报；cron 每分钟仅作心跳兜底。

## NSS / ECM

旧 QSDK 构建不能对所有设备套用同一 ECM 设置，应按设备角色验证：

- 带 PPPoE、策略路由和透明代理的网关保持 ECM 未加载，避免复杂流量进入
  旧版连接加速路径。代价是高吞吐 NAT 时 CPU 占用上升。
- 使用 QSDK 无线 STA 回程的中继设备保留 ECM 和 NSS redirect。关闭后若日志
  持续出现 `wlan1: NSS TX failed`，应立即恢复 `qca-nss-ecm`。

检查：

```sh
test -d /sys/module/ecm && echo loaded || echo disabled
cat /proc/sys/dev/nss/general/redirect 2>/dev/null
logread | grep 'NSS TX failed' | tail
```

## 主路由 5G 自愈

线上 cron：

```text
* * * * * . /etc/presence-watch.conf; export AP_NAME PRESENCE_MAC_MAP RECEIVER INACTIVE_LIMIT_MS; /root/presence-report.sh >/tmp/presence-report.log 2>&1
* * * * * /root/wifi-radio1-guard.sh >/tmp/wifi-radio1-guard.log 2>&1
```

实时 presence 服务：

```sh
cp presence-watch.conf.example /etc/presence-watch.conf
cp presence-watch.sh /root/presence-watch.sh
cp presence-watch.init /etc/init.d/presence-watch
chmod 755 /root/presence-watch.sh /etc/init.d/presence-watch
/etc/init.d/presence-watch enable
/etc/init.d/presence-watch start
```

检查：

```sh
cat /tmp/wifi-radio1-guard.last
wifi status radio1
iw dev wlan1 info
iw dev
```

回滚：

```sh
crontab -l | grep -v wifi-radio1-guard.sh | crontab -
rm -f /root/wifi-radio1-guard.sh /tmp/wifi-radio1-guard.log /tmp/wifi-radio1-guard.last /tmp/wifi-radio1-guard.attempt
/etc/init.d/cron restart
```

## 房间 AP 回程自愈

安装在 WRT Room：

```sh
cp wrt-room-backhaul-guard.sh /root/wrt-room-backhaul-guard.sh
chmod 755 /root/wrt-room-backhaul-guard.sh
echo '* * * * * /root/wrt-room-backhaul-guard.sh >/tmp/wrt-room-backhaul-guard.log 2>&1' >> /etc/crontabs/root
/etc/init.d/cron restart
```

检查：

```sh
cat /tmp/wrt-room-backhaul-guard.last
logread | grep wrt-room-backhaul-guard
```

回滚：

```sh
sed -i '\|/root/wrt-room-backhaul-guard.sh|d' /etc/crontabs/root
rm -f /root/wrt-room-backhaul-guard.sh /tmp/wrt-room-backhaul-guard.*
/etc/init.d/cron restart
```

## 变更边界

不要把现有 main / IoT / guest SSID 改造成检修网；这些 SSID 已经有明确职责。

检修通道应使用独立 Ops SSID 和独立 maintenance subnet，不要复用 Guest / IoT / 主 LAN。

## 完全断网时

用网线或 Ops Wi-Fi 登录主路由，不依赖 Pi、HomeNet Ops 或公网：

```sh
/root/homenet-rescue.sh direct
```

客户端重新连接后应恢复普通直连上网。修复 Pi/Mihomo 后恢复切换前状态：

```sh
/root/homenet-rescue.sh normal
```

完整 OpenWrt 备份使用 `sysupgrade -b` 创建。路由器仍可启动时可通过 LuCI
“备份/升级”上传，或在 SSH 中执行 `sysupgrade -r <backup.tar.gz>`。恢复出厂后应先用
网线连接默认管理地址，再导入同一台设备的完整备份；不要先手工重建网络。

## 严格出口策略

在主路由的私有 `/root/strict-egress.env` 中配置 Pi 的 MAC 和对外服务使用的
稳定 IPv6；不要把真实值提交到仓库：

```sh
PI_MAC='00:00:00:00:00:00'
PI_PUBLIC_HOST='home.example.com'
# Alternatively, use PI_PUBLIC_IPV6 when the address is genuinely static.
# PI_PUBLIC_IPV6='2001:db8::5'
```

应用前先备份，语法检查后再启用：

```sh
uci export firewall > /root/firewall.before-strict-egress.backup
sh -n /root/strict-egress-on.sh
/root/strict-egress-on.sh
```

动态前缀环境应定时重新解析 DDNS；脚本只有在目标地址实际变化时才重载防火墙，
并会先验证解析出的 IPv6 当前确实属于配置的 Pi MAC：

```text
*/5 * * * * /root/strict-egress-on.sh >>/tmp/strict-egress.log 2>&1
```

该策略只阻断从主 LAN 转发到 WAN 的客户端 IPv6。路由器自身 IPv6、Pi 的
IPv6 出入站、WireGuard 回家入口、LAN 内 IPv6 和独立 Ops 检修网保持可用。

通用架构、部署和故障排查维护在项目主入口：

```text
/home/pi/apps/network/homenet/README.md
```
