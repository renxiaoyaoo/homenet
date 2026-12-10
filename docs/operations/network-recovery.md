# 家庭网络恢复运行手册

## 唯一入口

打开 HomeNet Ops 的“排障”页。日常、远程和故障处理都从这里开始。

主网络不可用时，连接 Ops Wi-Fi，再用 Studio 或 MBP 打开 HomeNet Ops 局域网地址。Studio、Ops Wi-Fi、路由器和 Pi 都是备用接入方式，不是独立入口。

## 恢复优先级

先恢复管理路径，再恢复基础网络，最后恢复代理和公网入口：

1. Studio 有线或 Ops Wi-Fi 到主路由与 Pi。
2. 主路由 LAN、DHCP、各分区和 DNS 回退。
3. Pi 的 AdGuard、Mihomo 与透明代理策略。
4. 主 Wi-Fi、IoT、访客网、Ops 与卧室回程。
5. 普通客户端真实访问和外部入口。

不要在证据采集前重置路由器、重拨 WAN、批量重启容器或同时修改多个层面。

## 事故开始时

```sh
./homenet snapshot --instance instances/renxiaoyao
git status --short --branch
git -C sub status --short --branch
```

快照写入被 Git 忽略的 `runtime/snapshots/`，权限为 0700/0600，并附 SHA-256 清单。它不采集环境变量、Wi-Fi 配置或 secret 值。

## 全网完全不可达

不要先重启 Pi 或恢复单个 Mihomo 文件。用 Studio/MBP 网线或 Ops Wi-Fi 登录主路由，执行：

```sh
/root/homenet-rescue.sh direct
```

它停止并禁用 Mihomo watchdog，撤销路由器到 Pi 的代理策略，移除已知 strict-egress
规则并切换公共 DNS。它不重拨 WAN、不修改 Wi-Fi、不重置网段。修好 Pi 后执行：

```sh
/root/homenet-rescue.sh normal
```

该命令只恢复进入紧急模式前保存的 DHCP、防火墙与 watchdog 状态。没有保存状态时会
拒绝猜测。若主路由配置已经损坏，则使用恢复电脑离线包中的完整 OpenWrt 备份；
恢复出厂后用网线连接默认管理地址，再通过 LuCI 或 `sysupgrade -r` 导入。

离线恢复包由现有 `infra-backup` 日常任务在完成 OpenWrt 备份后刷新，不另设备份服务
或定时器。包内同时保留两类文件：每日更新、可能带有事故改动的 `latest`，以及只有在
真实客户端验证网络正常后才人工更新的 `known-good`。配置事故或恢复出厂时默认导入
`openwrt-sysupgrade-known-good.tar.gz`；通过 `KNOWN-GOOD.txt` 确认冻结时间和说明。
日常任务不得自动覆盖 `known-good`。

## 判定规则

- `FAIL`：探测确实执行且目标失败。
- `UNKNOWN`：当前执行者缺权限或缺能力，不能据此认定目标故障。
- 容器 running 只证明进程存在；业务健康以接口或真实链路探测为准。
- Pi 经显式代理的探测只代表 Pi 代理路径；至少再用一个普通 LAN 客户端验证透明路径。
- 本机 HTTPS 只代表 origin；公网入口必须由外部探测证明。

## 手机连接 Wi-Fi 但显示无互联网

先不要切代理节点或重启整套服务，按以下顺序判断：

1. 在主路由确认手机取得 `192.168.10.0/24` 地址，能够被网关访问。
2. 检查手机是否因“私有 Wi-Fi 地址”变化而从保留地址切到动态地址；动态地址仍应可以上网，HomeNet 只能把它标为身份漂移，不能当成断网。
3. 从普通 LAN 客户端访问 `http://captive.apple.com/hotspot-detect.html`，应返回 HTTP 200；HomeNet 的 Studio 真实路径会同时检查国内、代理和这个 Apple 联网地址。
4. 在手机的当前 Wi-Fi 详情中保持 DNS 为自动、HTTP 代理为关闭；遗留的手动 DNS 或代理会造成只有该手机断网。
5. 房间 AP 下的手机还要分别看“手机到 AP”与“AP 无线回程”信号；手机信号很好并不代表回程一定可靠。

## 安全回滚

- 主路由：优先恢复已保存的 UCI/系统备份；不要先恢复无线密钥以外的未知混合状态。
- Mihomo：恢复最后验证配置，运行语法检查后再 reload；失败时由 watchdog 退回直连 DNS/关闭策略。
- WAN：代理 watchdog 不再重拨。只有明确启用独立 `wan-watchdog.sh` 时才允许自动重拨。
- Worker：使用 Cloudflare 版本回滚；凭据从本机 0600 文件或 chezmoi/age 密文重新注入，不能依赖 Cloudflare 回读。
- AI 分流与日本 ISP 的独立检查、设备配置和局部回退见 [AI 分流与日本 ISP 出口运行指南](ai-routing.md)。单一 AI 出口故障不得升级成 OpenWrt 全局重置。

## IPv6 源地址恢复

ISP 轮换 IPv6 前缀时，Pi 上旧前缀地址可能仍是 preferred，但 ISP 已停止承载，导致默认 IPv6 出站断掉。事件驱动、前缀无关的恢复机制见 [maintenance/ipv6/README.md](../../maintenance/ipv6/README.md)：枚举 eth0 当前全局地址并做绑定源地址连通性探测，选实际可用地址；把探测失败的 preferred 地址降级为 deprecated，清除指向失联地址的旧默认路由 `src` pin；无可达地址时什么都不改。

部署须 Ren 批准（本单只做仓库代码，不直接上 Pi）。部署后核对：ddns-go 为外部 URL 探测（`@2` 不再作为地址来源）；qBittorrent 监听为 IPv6 通配（`::`），不绑定具体公网地址。回滚见 maintenance/ipv6/README.md。

## 恢复完成标准

- HomeNet 静态检查无失败；live doctor 无 `FAIL`，所有 `UNKNOWN` 有解释。
- LAN/IoT/Guest/Ops 的预期接口与 SSID 状态一致。
- 至少一个有线客户端和一个房间客户端通过 DHCP、国内 HTTPS 与代理目标验证。
- 光猫、主路由、Pi 和卧室 AP 管理入口可达。
- Cloudflare Tunnel 从外部到 origin 的真实路径通过。
- Git 差异已审查，稳定状态已提交推送。
- 只有完成计划内重启/断电演练后，才可写“重启后已验证”。
