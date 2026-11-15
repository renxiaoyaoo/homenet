# HomeNet

HomeNet 是一套轻量、可复用的家庭网络方案：OpenWrt 负责 Gateway、DHCP、Firewall 和 Wi-Fi；可选的 Pi、mini PC 或 NAS 承载 DNS、Proxy、Remote Access、Monitoring 与家庭服务。

公开仓库保存通用 core。每个家庭用一个私有 instance 描述自己的网络，真实密码、token、订阅、数据库和运行数据不进入 Git。

## 能力

- `openwrt-only`：只使用 OpenWrt。
- `openwrt-pi`：OpenWrt 加常在线 Linux 主机。
- DNS split 与透明 Proxy 可插拔。
- WireGuard、Cloudflare Tunnel/Access 等远程入口可插拔。
- Maintenance Wi-Fi 为网络故障保留低依赖检修通道。
- HomeNet Ops 提供日常状态、设备、服务、拓扑和临时分流。

## 架构与事实源

```text
Internet
   |
OpenWrt Gateway
   |-- Main LAN / daily Wi-Fi
   |-- IoT / Guest / Maintenance networks (optional)
   |-- Room AP or relay (optional)
   `-- Server runtime (optional): DNS / Proxy / Remote Access / Monitoring
```

OpenWrt 是网络边界以及 WAN、DHCP、Firewall、Wi-Fi 的事实源；常在线主机只是可选扩展，Room AP 不创建第二套 DHCP。AdGuard、Mihomo、Docker/systemd、Cloudflare、Home Assistant 等仍由各自 source tool 管理，HomeNet 只负责初始化、生成、幂等验证、状态汇总和排障，避免一个执行器同时改坏多个网络层。

每个 instance 只有三个声明文件：`site.yaml` 描述网络、Wi-Fi、runtime 和模块，`devices.yaml` 描述设备与在线预期，`services.yaml` 描述服务、入口和检查方式。HomeNet Ops 使用同一 instance，不维护第二份网络事实。

## 最短路径

```sh
git clone <repository-url>
cd homenet
./homenet init
./homenet deploy --instance instances/my-home --output-dir runtime --force
./homenet check --instance instances/my-home
./homenet doctor --instance instances/my-home
```

`init` 是交互式的，相同答案重复执行不会改动文件。`deploy` 生成私有 runtime 草案并验证幂等性，不会静默修改路由器或云服务。

配置档选择：

- `openwrt-only`：全部必要网络能力运行在 OpenWrt，server-only 模块保持禁用。
- `openwrt-pi`：Pi、mini PC 或 NAS 承载 DNS、Proxy、监控或远程访问。

新家庭先检查生成的三个 instance 文件，再按 OpenWrt、DNS/Proxy、server runtime、remote access 的顺序应用；已有家庭应先把现状写入 instance，不要先重置设备。私密值只进入本机 `.env` 或服务原生 secret store。输出目录有人工修改时，`deploy` 除非明确给出 `--force`，否则拒绝覆盖。

## 日常命令

```sh
./homenet status --instance instances/my-home
./homenet status --instance instances/my-home --live
./homenet doctor --instance instances/my-home
./homenet routing status
```

- `check`：检查 instance 结构与引用。
- `status`：显示网络、Wi-Fi、设备、服务和可选在线状态。
- `doctor`：只显示当前在线故障；无故障时保持简短。
- `routing`：查看临时分流，并将确认后的规则写入永久规则源。
- `metadata`：供 HomeNet Ops 使用的内部 JSON 接口。

## 故障排查

```sh
./homenet doctor --instance instances/my-home
./homenet status --instance instances/my-home --live
```

按供电与 WAN、Wi-Fi 与 AP 回程、DHCP 与 DNS、Proxy 与分流、server runtime、外部入口、单台设备的顺序检查，不要先批量重启或重置。Maintenance Wi-Fi 应绕开家庭 DNS/Proxy，并保留到 OpenWrt 和维护主机的访问。

`check --live` 只检查 instance 已声明的服务入口；可选的 `log-marker` 检查近期任务日志，`sqlite-scalar` 对本地数据库执行只读 `SELECT`。未声明的任务不会被视为已验证。

## 目录

```text
apps/ops/       HomeNet Ops
firmware/       OpenWrt firmware policy and optional device adaptations
instances/      示例与私有家庭实例
maintenance/    少量明确归属的维护脚本
schemas/        instance schema
templates/      server runtime 模板
tools/          轻量 CLI 实现
runtime/        本机生成状态，不进入 Git
```

私有部署通常还会在工作目录产生 `docker-compose.yml`、`.env`、`adguard/`、`mihomo/`、`wg-easy/` 等运行文件；它们不属于公开 core。`mihomo/` 仅是运行目录，长期 Mihomo 配置应保存在私有、可跟踪的配置源中。

`maintenance/` 只保留 source tool 无法直接表达的少量任务。每个脚本应有单一职责、明确调度方式、有限状态文件和可恢复的失败行为。

## 发布

```sh
./homenet privacy --scope public
./homenet package --output-dir /tmp/homenet-public --force
./homenet publish-check --dir /tmp/homenet-public
```

发布检查会验证公开包边界、隐私、Python 编译和两个示例 instance。

相关说明：

- [固件原则](firmware/README.md)
- [安全](SECURITY.md)
- [贡献](CONTRIBUTING.md)
