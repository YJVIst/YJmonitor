# Nginx + Rust 配置教程

HTTPS 主域名与 Agent 副域名均要求 TLS 1.3。共享 443、CDN 和既有站点的配置与验证见 [TLS 1.3 反向代理说明](反向代理.md#tls-13)。

本页适用于主控 0.11.22、Agent 0.2.14。全新服务器可使用[Linux 一键部署与维护](Linux一键安装.md)。安装后的菜单 13 会配置 Nginx、两个 HTTPS 站点和服务器证书续期。下面的手动流程适合已有 Nginx、宝塔或自己维护证书的主机。

## 手动安装主控

以下命令在新的主控实例上以 root 运行。示例使用服务 `wren.service`、用户 `wren`、端口 `19282`。先准备两个能签发 HTTPS 证书的域名。主域名 `probe.example.com` 用于面板，副域名 `agent.example.com` 用于 Agent。副域名配置 A 或 AAAA 记录直达源站，Cloudflare 选择「仅 DNS」。对外开放 HTTPS，并按所选证书验证方式开放 HTTP。

### 1. 下载发行包

主机需要 systemd、Python 3、curl、unzip、OpenSSL 和 Nginx。以下 Bash 命令下载指定版本的预编译发行包，并核对发行页提供的 SHA-256。GitHub 的 Source code 压缩包只含源码。

~~~bash
set -e
umask 022
wren_release=https://github.com/YJVIst/wren/releases/download/v0.11.22
wren_package=yuji-probe-rust-0.11.22
install -d -m 0700 /root/wren-install
cd /root/wren-install
curl -fLO --proto '=https' --proto-redir '=https' "$wren_release/$wren_package.zip"
curl -fLO --proto '=https' --proto-redir '=https' "$wren_release/$wren_package.zip.sha256"
sha256sum -c "$wren_package.zip.sha256"
test ! -e /opt/wren && test ! -L /opt/wren || exit 1
unzip -q "$wren_package.zip"
mv -T "$wren_package" /opt/wren
python3 /opt/wren/ops/prepare-service.py --root /opt/wren --data /var/lib/wren --user wren
rm /opt/wren/storage/.gitkeep
rmdir /opt/wren/storage
ln -s /var/lib/wren /opt/wren/storage
~~~

`/opt/wren` 保存程序，`/var/lib/wren/control` 保存私有状态。程序由 root 管理，主控以服务用户运行。已有实例请按[旧版迁移步骤](Linux一键安装.md#从旧名称升级)升级。

### 2. 建立 systemd 服务

以下命令从发行包模板生成服务文件。把 `wren_main` 改成实际主域名，已有同名服务时先核对其归属。

~~~bash
set -e
wren_main=probe.example.com
case "$(uname -m)" in x86_64) wren_arch=amd64 ;; aarch64|arm64) wren_arch=arm64 ;; *) exit 1 ;; esac
test ! -e /etc/systemd/system/wren.service && test ! -L /etc/systemd/system/wren.service || exit 1
sed -e "s/__ARCH__/$wren_arch/g" -e "s/__DOMAIN__/$wren_main/g"     -e 's/127.0.0.1:19281/127.0.0.1:19282/g'     /opt/wren/ops/templates/wren.service > /etc/systemd/system/wren.service
chmod 0644 /etc/systemd/system/wren.service
systemctl daemon-reload
systemctl enable --now wren.service
systemctl is-active wren.service
~~~

服务从 `/opt/wren/bin/wren` 运行，仅监听 `127.0.0.1:19282`。首次启动会在状态目录内生成私有安装链接。排查启动失败可用 `journalctl -u wren.service -n 50`。

### 3. 配置主站与 Agent 站点

在已有 Nginx 或宝塔中创建两个独立 HTTPS 站点，分别启用有效的服务器证书和续期。为手动安装的 systemd 服务运行以下命令，服务名参数省略 `.service`。替换示例域名。

~~~sh
python3 /opt/wren/ops/manual_domains.py enable wren
python3 /opt/wren/ops/manual_domains.py template wren probe.example.com agent.example.com
~~~

在主站配置面板反代，加入命令输出的主站归属验证和 Agent 路径限制。在副站加入输出的完整副站片段，保留该站的域名、证书和 ACME 验证配置。片段中的路径属于本实例，输出应仅在主控机使用。具体粘贴位置见[宝塔 Nginx 配置说明](宝塔Nginx配置说明.md)或[手动反向代理](反向代理.md)。

~~~sh
nginx -t && systemctl reload nginx
~~~

宝塔使用其实际运行的 Nginx 检查并重载。保持内部端口仅回环监听。启用 SELinux 的主机还需按发行版策略允许 Nginx 连接选定的回环端口，再核对访问日志和服务状态。

### 4. 创建管理员与绑定域名

在主控机执行 `sudo cat /var/lib/wren/control/setup-link.txt`，用浏览器打开文件中的一次性 HTTPS 链接，完成管理员初始化。然后在「面板设置」填写上述主、副域名并确认绑定成功。添加一个节点，使用该节点的一次性接入命令，核对命令内使用副域名，再确认面板收到通过客户端证书验证的新上报。

### 5. 注册签名更新器

首次初始化完成后，以 root 执行以下命令。将示例域名和端口替换为本实例的值。

~~~sh
python3 /opt/wren/ops/update-panel.py --configure   --name main --root /opt/wren --state /var/lib/wren/control   --service wren.service --origin https://probe.example.com   --listen 127.0.0.1:19282 --distribution rust
systemctl is-active wren-update-main.path
~~~

后续从后台「版本管理」执行签名升级、健康检查和回退。手动部署使用 systemd 管理进程；一键安装提供 `sudo wren` 管理菜单。被控菜单为 `sudo wren-node`。

## 从现有 PHP 版迁移

建议先在独立测试站验证。迁移本网站时：

1. 在后台生成加密备份并下载到站点之外，同时保留旧程序与旧 Nginx 配置。
2. 暂停管理员操作，结束终端和传输。只停止探针自己的旧主控/专用 PHP 池，保持其他网站服务运行。
3. 把旧 `storage/control` **完整复制**到新私有状态目录，保留 `app.key`、认证配置、节点配置、加密密钥与 SSH 指纹。不可只复制 nodes.json，也不运行新安装向导覆盖原配置。
4. 将数据目录所有者改为新的服务用户，目录 700、文件 600。旧副本保留在只有 root 可读的位置。如旧状态中存在手动准备的 `control/releases` 离线 Agent 缓存，先核对 `stable.json` 的已签名版本。请按所选发行说明核对配套 Agent 版本；旧版缓存应移至站点之外备份，让新主控从新仓库取得匹配的发布文件。此缓存不包含节点认证密钥，勿将整个 control 当作缓存清理。
5. 用新 Rust 服务以相同 `-origin` 启动，修改该域名的 Nginx 代理端口，检查后 reload。
6. 验证原管理员登录、所有节点上线、SSH/文件操作、通知和备份。主控重启会使旧登录过期，需重新登录。
7. 重新用 `--distribution rust` 注册这一实例的更新器。停用旧实例更新监听，避免两个更新器同时操作同一状态。
8. 验收后再清理本网站不再使用的 PHP 池。不要停掉其他网站正在使用的 PHP-FPM。

同域名且完整保留状态时，Agent 不需要重新录入节点密钥。若同时更换域名，使用面板的加密备份恢复/迁移功能按其提示重新配置 Agent，不只修改 Nginx 域名。

需要回到旧 PHP 版时，停止新服务，恢复迁移前的程序、状态副本和该站点 Nginx 配置，再启动旧的专用服务。不要让两套主控同时写同一个数据目录。

## 终端行为与故障排查

本版配套 Agent 为 0.2.14，安装/更新时会准备 tmux。SSH 终端、目录浏览/编辑、文件传输各用按需建立的独立 SSH 连接，仍通过经认证的 WSS Agent 通道传输。

异常断线后原 Shell 最多保留五分钟，只允许原管理登录恢复；主动断开、关闭终端标签、退出登录会结束该 Shell。主控重启、远端重启或远端主动退出不能恢复。命令不会自动重发。详见 [终端与文件操作](终端与文件操作.md)。

- 502：检查 systemd 服务、内部监听端口、目录所有权与日志。
- 421：检查 `-origin`、访问域名、HTTPS 端口和 Nginx Host 头一致。
- 安装提示私有链接：在服务器读取 setup-link.txt；已安装时不要删除 auth.json 强行重开安装。
- WebSocket 失败：检查对应 location 的 Upgrade/Connection 头、代理超时和 HTTPS 证书。
- 无法建立可恢复终端：先更新 Agent 并确认目标服务器已安装 tmux；检查 SSH 指纹与用户权限。
- 升级失败：查看版本管理提示和 `journalctl -u wren-update-main.service`，签名或校验失败时不要跳过校验。

本版不要求打开新的公网管理端口。Nginx 接受 443，Rust 主控只监听回环地址，Agent 主动连接主控 WSS。

## 从原仓库的 rust-v0.10.0 切换

已有 Rust 安装保留原域名、服务名、服务用户、端口和完整私有状态。下载本仓库发行包，使用与原安装匹配的签名迁移步骤，重新注册本仓库的更新服务。不要运行全新安装器覆盖原配置。具体操作和兼容边界见 [仓库迁移说明](仓库迁移-0.10.1.md)。
