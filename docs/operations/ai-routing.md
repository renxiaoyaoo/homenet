# AI 分流与日本 ISP 出口运行指南

## 目标与当前结果

家庭内和离家时使用同一套规则：

| 流量 | 代理组 | 实际出口 | 故障行为 |
|---|---|---|---|
| ChatGPT、OpenAI API、Sora、OpenAI CDN、上传和语音依赖 | `OPENAI` | 原有 0/1 自建节点 | 组内没有 `DIRECT`，节点全坏时阻止访问 |
| Claude、Gemini、AI Studio、Meta AI 及登录、上传和静态资源 | `JAPAN-AI` | `japan-ai` → 1 号服务器 → IPRoyal 日本 ISP | 只有一个专用节点，任一环节失败时阻止访问 |
| 其他国外网站 | `PROXY` | 原有普通节点 | 保持原行为，可手动选择 `DIRECT` |
| 国内与家庭内网 | `DIRECT` / `HOME` | 原路径 | 不受日本 ISP 影响 |

IPRoyal 套餐不允许多设备直接使用，因此只有 1 号服务器连接 IPRoyal。Pi、手机和
Mac 都只连接 1 号服务器的 Reality 入口，IPRoyal 看到的始终是同一个来源。0 号服务器
没有 IPRoyal 凭据，也不是自动后备；需要更换承载服务器时必须人工迁移。

## 链路结构

```text
家中设备 ─透明代理─> Pi Mihomo ─┬─ OPENAI ─> 原有 0/1 节点
                                 └─ JAPAN-AI ─> 1 号 Reality（专用身份）
                                                    └─ IPRoyal SOCKS5 ─> 日本

离家设备 ─设备规则模式───────────┘
```

1 号 Xray 按专用 VLESS 客户的 `email=japan-ai` 匹配 `iproyal-japan` 出站。原有
VLESS 客户没有这个身份，仍走 `direct`。这是隔离边界，不依赖目标域名在服务器端再次
分类。

## 配置来源

不要直接手改 Pi 的 `mihomo/config.yaml`。长期配置来源为私有 `sub` 仓库：

- `config-source/rules/openai.yaml`：OpenAI 域名。
- `config-source/rules/japan-ai.yaml`：Claude、Gemini、Meta AI 和出口诊断域名。
- `config-source/common/groups/proxy-groups.yaml`：`OPENAI` 与 `JAPAN-AI` 组。
- `config-source/common/rules/rules.yaml`：规则优先级和日本 AI 的 UDP 拒绝。
- `config-source/common/dns/*.yaml`：两类域名分别通过自己的代理组解析。
- `constant.js`：生成 `japan-ai` 专用 Reality 节点。

Pi 每 6 小时沿用已有 timer 检查完整配置。更新脚本在配置 reload 后会刷新 `self`
节点提供器和两套规则提供器；没有新增 timer、守护进程或备份系统。

## 手机与 Mac 怎么用

### 在家

设备不需要为 Claude、ChatGPT 或日本 ISP 单独配置：

1. 连接原来的家庭 Wi-Fi 或有线网络。
2. Wi-Fi DNS 保持“自动”。
3. HTTP 代理保持“关闭”。
4. 不同时启用会接管全局流量的其他 VPN。

分流由主路由和 Pi 完成，所以手机不改时区也可以正常使用。iCloud Private Relay、其他
VPN 或应用内自带代理可能绕开家庭分流；需要严格保证出口时应关闭这些冲突路径。

### 离家

离家后没有家庭透明代理，必须运行设备上的规则客户端：

- iPhone/iPad：同时保留名为 `self` 的节点订阅和该设备对应的
  `outer-<device>.shadowrocket.conf` 配置订阅，二者缺一不可。`self` 只提供节点，Outer
  只提供分流规则和本设备的 WireGuard 配置。
- Mac 使用 FlClash/Mihomo：刷新该设备的 `outer-<device>.yaml`，开启系统代理和虚拟网卡。
- 每台设备继续使用自己的 outer 配置；不要互相复制 WireGuard 私钥。

Shadowrocket 日常保持以下状态：

1. 当前配置选中本设备的 Outer，`全局路由` 选择“配置”，不能选择“代理/全局”或“直连”。
2. 首页只需选一个可用的普通 `self` 节点，建议 `1-reality`；该选择不决定 AI 专用出口。
3. Outer 内部自动让 ChatGPT/OpenAI 使用 `OPENAI`，Claude/Gemini/Meta AI 使用
   `JAPAN-AI`；不要把 `japan-ai` 当作首页全局节点。
4. 节点变化时刷新 `self`；规则变化时在配置列表更新 Outer。无需删除后重新添加。

如果手机完全不改配置：在家可以，因为家庭网负责分流；离家不可以保证相同结果，因为
流量已经不经过 Pi。

## 时区、语言和浏览器指纹

网络只能控制公网出口，不能安全地改写 iOS/macOS 的系统时区、语言、GPS、浏览器语言或
账号地区。当前设计不要求把手机或 Mac 时区改成日本；系统继续使用实际所在地时区。

因此 CleanIP 一类页面可能显示“出口在日本，但设备时区不是 `Asia/Tokyo`”。这是预期的
设备信息差异，不代表分流失败。若某个服务明确要求日本设备环境，只能在对应设备或独立
浏览器配置文件中人工设置；不要在家庭网全局伪造，否则会影响日历、提醒、双重验证和
其他家庭成员。

## 日常验证

HomeNet Ops 应显示：

- `OPENAI` 当前为 `OPENAI-AUTO` 或某个 0/1 节点。
- `JAPAN-AI` 当前为且只能为 `japan-ai`。
- “OpenAI 专用路径”和“日本 AI 专用路径”探测可达。

Pi 上可做只读检查：

```sh
bash maintenance/mihomo/update-mihomo-config.sh --check
docker-compose exec -T mihomo /mihomo -t -f /root/.config/mihomo/config.yaml
curl -x http://127.0.0.1:7890 -o /dev/null -w '%{http_code}\n' https://chatgpt.com
curl -x http://127.0.0.1:7890 -o /dev/null -w '%{http_code}\n' https://cleanip.io/who-am-i
```

预期 ChatGPT 与 CleanIP 返回有效 HTTP 状态。Claude 对无登录的命令行请求可能返回
403，这仍证明 TLS 已到达站点，不能单凭 403 判断代理断线。

当前实测日本出口为东京、`Asia/Tokyo`、AS5065。CleanIP 200、AI Studio 302、Gemini
200；Gemini 一次测试约 32 秒，说明该 IP 可用但到 Google AI 的速度需要继续观察。

## 故障判断与恢复

### 只有 Claude/Gemini/Meta AI 失败

1. 看 HomeNet Ops 的 `JAPAN-AI` 是否只有 `japan-ai`。
2. 运行配置更新脚本，确保 `self` 和 `japan-ai` 规则已刷新。
3. 检查 1 号服务器 Xray 是否运行，再检查 IPRoyal 账户/IP 是否可用。
4. 不要把这些域名临时改成 `DIRECT` 或普通 `PROXY`；保持失败关闭。

此故障不应影响 ChatGPT、国内网站或普通国外网站。若 IPRoyal IP 质量持续差，应更换
IPRoyal IP，而不是把 0 号服务器自动加入同一凭据。

### 只有 ChatGPT/OpenAI 失败

检查 `OPENAI` 与 `OPENAI-AUTO` 的 0/1 节点。该组没有 `DIRECT`；可以在 0/1 原有节点
之间切换，但不得加入直连降级。

### 需要回退本次变更

1. 在 Cloudflare/Git 中回退 `sub` 的 AI 分流提交，并等待规则端点部署完成。
2. 在 Pi 运行 `bash maintenance/mihomo/update-mihomo-config.sh --check`；脚本会先语法检查，
   reload 失败会恢复旧配置。
3. 服务器端如需完全撤销，从
   `/root/homenet-recovery/xray-japan-ai-20261128T063133Z/config.json` 恢复
   `/etc/xray/config.json`，验证后重启 `xray`。

即使暂时保留服务器上的专用身份，只要客户端配置不引用它，也不会影响原 Reality 流量。
不要因为单一 AI 出口故障重置 OpenWrt、重启 Pi 整机或恢复全网 known-good 包。

## 凭据恢复与重新部署

Cloudflare Worker Secret 只能写入和列出名称，不能从 Cloudflare 读回原值。可恢复来源是：

- Pi 本机：`~/.config/secrets/zsh.env`，权限 0600。
- 私有 chezmoi：`files/secrets/raspberrypi.zsh.env.age`，已提交到私有远端。
- 1 号服务器恢复副本：上面的 root-only Xray 备份。

Pi 重装或 Worker 重建时：

```sh
cd ~/.local/share/chezmoi
files/secrets.sh sync
cd /home/pi/apps/network/homenet/sub
set -a
source ~/.config/secrets/zsh.env
source ~/.config/secrets/cloudflare.env
export CONFIRM_WORKER_SECRET_SYNC=sub
set +a
node scripts/worker-secrets.mjs check-backup
node scripts/worker-secrets.mjs sync
node scripts/worker-secrets.mjs verify-remote
```

不要把 UUID、IPRoyal 用户名/密码、订阅 token 或 Xray 私钥写进仓库、指南、聊天或日志。

## 变更规则

- 增加 AI 域名只改 `openai.yaml` 或 `japan-ai.yaml`，一次只改一类。
- 先运行 `node scripts/build-all.mjs && node --test`，再推送 `sub`。
- 部署后先验证公开规则和受保护完整配置，再运行 Pi 更新脚本。
- 不同时修改主路由、防火墙、DNS 默认出口和 Xray；服务器端专用身份与客户端规则分两步验证。
- 本次配置稳定观察后才能更新 known-good；自动备份不得替代人工确认。
