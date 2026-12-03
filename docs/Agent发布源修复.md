# 修复主控的 Agent 发行缓存

主控 0.11.18 使用 Agent 0.2.11。添加节点提示下载或签名校验失败时，在主控机运行与当前主控版本匹配的修复工具。

~~~sh
sudo python3 /opt/wren/ops/agent-release.py --state /var/lib/YJ/control
~~~

工具从固定发行地址取得签名清单与两种架构的二进制，验证 Ed25519、版本、大小、SHA-256 和 ELF 架构后，写入指定状态目录下的 `releases/`。之后重新生成接入命令。多个主控实例应分别指定实际状态目录。

也可使用本版安装脚本的 `--repair-agent-source` 参数自动查找单个已登记实例。离线部署需在 root 管理的发行目录中准备以下同版文件。

- `install.sh`、`panel-stable.json`、`yuji-probe-rust-0.11.18.zip`
- `stable.json`、`vistart-probe-agent-0.2.11-linux-amd64`、`vistart-probe-agent-0.2.11-linux-arm64`

执行 `bash install.sh --release-dir /root/yuji-release --site-name '羽迹探针'` 完成离线包安装。安装器仍按需从系统软件源安装运行依赖。

旧版主控有各自固定的版本和信任公钥。例如主控 0.11.5 搭配 Agent 0.2.3。尚未升级的实例请使用其对应标签的工具。早期仓库地址和换钥迁移见[仓库更名说明](仓库更名-0.11.2.md)与[换钥说明](换钥升级-0.11.6.md)。
