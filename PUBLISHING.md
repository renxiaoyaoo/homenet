# Publishing

公开包只包含 CLI、schema、示例 instance、Ops、runtime 模板和少量维护脚本，不包含真实家庭配置或密钥。只发布由 `homenet package` 导出的目录：

```sh
./homenet privacy --scope public
./homenet package --output-dir /tmp/homenet-public --force
./homenet publish-check --dir /tmp/homenet-public
```

检查通过后再提交公开仓库。禁止发布真实 instance、`.env`、token、订阅、私钥、数据库、证书、运行状态、备份和嵌套私有项目。

也可以在仓库内单独验证边界和示例：

```sh
./homenet package-check --dir .
./homenet privacy --scope public
./homenet check --instance instances/example-openwrt-pi
./homenet check --instance instances/example-openwrt-only
```
