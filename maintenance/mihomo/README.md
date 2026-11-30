# Mihomo Ops

这里放树莓派本机的 Mihomo 更新和 HomeNet Ops 临时分流脚本，不保存长期配置源。

- `update-mihomo-config.sh`：拉取线上配置，变化时校验并热更新
- `apply-ops-routing-overlay.py`：刷新后重新挂接 Ops 临时分流 providers

## 配置事实源与运行流程

长期配置只编辑私有 `sub` 仓库的 `config-source/**`，提交并推送后由 Cloudflare
生成受保护的 `config.yaml`。Pi 每 6 小时检查线上 ETag；内容变化时依次下载、挂接
Ops 临时规则、用 Mihomo 校验、替换运行配置、reload，并清理 DNS 缓存。失败时保留或
恢复上一份可用配置。

`/home/pi/apps/network/homenet/mihomo/` 只保存下载配置、provider 文件、缓存、Dashboard UI 和
Ops 临时规则，不手工维护长期配置。自定义 DNS、代理组和规则分别修改：

- `sub/config-source/common/dns/*.yaml`
- `sub/config-source/common/groups/*.yaml`
- `sub/config-source/common/rules/*.yaml`
- `sub/config-source/rules/*.yaml`

Ops 临时规则写入 `mihomo/rules/ops-routing-*.yaml`；需要永久保留时，使用
`./homenet routing commit --confirm-permanent` 写回 `sub/config-source/rules/*.yaml`，
再按 `sub` 仓库流程提交。不要把长期规则留在 `mihomo/` 运行目录。

本机私有更新参数默认放在 `/home/pi/.config/secrets/mihomo-update.env`：

- `MIHOMO_CONFIG_URL`：完整线上配置 URL，包含 `CONFIG_TOKEN`
- `MIHOMO_SECRET`：本机 Mihomo controller secret

可以从模板开始创建：

```sh
install -m 600 /home/pi/apps/network/homenet/maintenance/mihomo/mihomo-update.env.example /home/pi/.config/secrets/mihomo-update.env
```

`MIHOMO_UPDATE_ENV=/path/to/file` 可以覆盖默认路径。

状态文件在 `/home/pi/apps/network/homenet/maintenance/state/mihomo-config-update/`：

- `config.etag`：最近下载到本地文件的远端 ETag
- `headers`：最近一次下载响应头
- `update.lock`：由 `flock` 管理的进程锁；进程退出或异常终止后自动释放

systemd timer 每 6 小时执行一次检查。脚本按 `config.etag` 发 `If-None-Match`，服务端返回 `304` 或相同 ETag 时直接跳过。

如果本地文件已经是新内容，但运行中的 Mihomo 还没应用，可以手动执行一次：

```sh
bash /home/pi/apps/network/homenet/maintenance/mihomo/update-mihomo-config.sh --force
```

这只 reload 当前本地配置并清理缓存，不重新下载配置。

## systemd 安装

仓库备份：

```text
/home/pi/apps/network/homenet/maintenance/mihomo/update-mihomo-config.sh
/home/pi/apps/network/homenet/maintenance/mihomo/mihomo-update.env.example
/home/pi/apps/network/homenet/maintenance/systemd/mihomo-config-update.service
/home/pi/apps/network/homenet/maintenance/systemd/mihomo-config-update.timer
```

系统运行位置：

```text
/etc/systemd/system/mihomo-config-update.service
/etc/systemd/system/mihomo-config-update.timer
```

从仓库恢复到系统：

```sh
sudo install -m 644 /home/pi/apps/network/homenet/maintenance/systemd/mihomo-config-update.service /etc/systemd/system/mihomo-config-update.service
sudo install -m 644 /home/pi/apps/network/homenet/maintenance/systemd/mihomo-config-update.timer /etc/systemd/system/mihomo-config-update.timer
sudo systemctl daemon-reload
sudo systemctl enable --now mihomo-config-update.timer
```

验证：

```sh
systemctl status mihomo-config-update.timer
journalctl -u mihomo-config-update.service -n 100 --no-pager
```
