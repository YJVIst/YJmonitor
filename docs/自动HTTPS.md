# 自动配置 Nginx、HTTPS 与反向代理

HTTPS 主域名与 Agent 副域名均要求 TLS 1.3。共享 443、CDN 和既有站点的配置与验证见 [TLS 1.3 反向代理说明](反向代理.md#tls-13)。

适用于主控 0.11.23 的一键安装实例。基础安装仍只要求站点名称，结束显示 IP:端口；自动 HTTPS 是安装后的可选功能。

Agent 的逐节点 mTLS 设置见[客户端证书配置](Agent客户端证书.md)。

## 使用

1. 准备两个不同的域名。主域名用于看板，可开启 CDN。Agent 副域名的 A 和 AAAA 记录必须直接解析到源站，关闭代理和 CDN，Cloudflare 选择「仅 DNS」（灰云）。
2. 云安全组和本机防火墙允许访问 80、443。Cloudflare 的 SSL/TLS 回源模式应设为 **Full (strict)**。Flexible 会造成 HTTPS 跳转循环，脚本不会代改账户设置。
3. 运行 sudo wren，选择 **13 配置 Nginx + HTTPS**，分别填写主域名（如 probe.example.com）和 Agent 副域名（如 agent.example.com）。不要填写协议、端口或路径。
4. 通常无需其他输入。脚本申请 Let’s Encrypt 证书、生成站点、启用自动续期，并将主控改为回环监听。完成后显示 https://probe.example.com。

也可以直接运行：

~~~sh
sudo wren https
~~~

域名输入前会显示 Let’s Encrypt 订阅协议链接。脚本使用无邮箱 ACME 账户，不要求再填写邮箱；续期结果通过本机 systemd 日志查看。公开证书会进入证书透明度日志。

此功能面向 /opt/wren、wren.service 的一键安装实例。已有宝塔手动安装的自定义目录、用户和服务名继续使用 [手动反向代理文档](反向代理.md)，不要将一键菜单强行指向旧实例。

## 主域名已开启 Cloudflare 代理

脚本不会以“域名 IP 与本机不同”为理由拒绝橙云域名。它先在本机创建随机验证文件，再通过公网域名检查 ACME 路径，成功后使用 HTTP-01 申请证书。

若 WAF、人机验证、回源限制或严格 HTTPS 引导阻断 HTTP 验证，菜单会提示输入 **Cloudflare API Token**，改用 DNS-01。整个过程不需要关闭橙云，也不修改 A / AAAA 记录、代理状态或 SSL/TLS 模式。

创建 Token：

1. 打开 https://dash.cloudflare.com/profile/api-tokens 。
2. 选择自定义 Token，只授予目标 Zone 的 **DNS: Edit** 和 **Zone: Read** 权限。
3. Zone Resources 限定为该域名所属的一个 Zone，例如 example.com，不要选择所有域名。
4. 将 Token 粘贴到终端的隐藏输入框。无需提供账户全局 API Key。

Token 只用于临时创建、删除 _acme-challenge 的 TXT 记录。凭据按域名存放于 /etc/wren/https/yuji-*-cloudflare.ini，权限 0600，仅 root 可读；不会进入命令行参数、源码包或面板数据库。续期仍需要这个 Token，撤销或限制失效后需及时更换。

**只填写域名无法绕过任意 Cloudflare 安全规则。** HTTP 验证受阻时需要上述受限 Token，或自行放行 /.well-known/acme-challenge/。没有 Token、也无法开放验证路径时会退出并恢复站点配置。证书签发成功也不代表 WAF 会允许 Agent WSS；正常业务浏览器需能通过主域名访问 /api/terminal 和面板 API，节点需能通过副域名直连 /api/agent。

非 Cloudflare DNS 且 HTTP 验证不可用时，请按手动文档使用对应 DNS 服务商的证书工具。

## 已有 Nginx 与新装 Nginx

- 先识别实际运行的 Nginx 主进程、二进制和启动参数，包括宝塔的 /www/server/nginx/sbin/nginx。
- 已安装时复用当前版本，不重新安装、不替换二进制，也不停止其他站点。
- 没有安装时，Debian 12/13、Ubuntu 22.04/24.04/26.04、Rocky / AlmaLinux 9/10、CentOS Stream 9/10 使用 nginx.org 官方稳定仓库的最新预编译包。下载校验 HTTPS、仓库签名和固定的官方 GPG 指纹，不在服务器编译 Nginx。
- nginx.org 没有 Fedora 专用包。Fedora 42/43/44 使用发行版官方仓库的最新可用二进制包，不混装 EL RPM。
- 支持 amd64、arm64；实际安装版本由对应仓库决定。已有 Nginx 需要 SSL 和 realip 模块。
- 新站点写入现有 http 区块引用的站点目录，标准一键实例的文件名为 wren-managed.conf。不会覆盖主 nginx.conf、默认站点或其他域名文件。
- 同名域名、通配符站点、不能确定归属的正则 server_name、多个 Nginx 主进程、80/443 被其他程序占用时停止自动操作。自定义 Nginx 未提供 http 级别的 *.conf 或 * include 时使用手动配置。
- 同名站点已经在宝塔创建时，直接在该站点内配置代理即可。菜单不会自动接管宝塔已有的证书或站点文件。

SELinux 启用时，为主控端口安装单独的连接策略，并标记本工具自己的证书和 ACME 目录；不关闭 SELinux，不开启允许全部出站连接的全局布尔开关。若端口已有其他 SELinux 用途，会停止而不重新标记它。

## 证书与运行文件

证书工具使用 /opt/wren-certbot 中的独立 Python 虚拟环境，不修改系统 Python 包。先更新该环境内的 pip，再从官方 PyPI 安装兼容的 Certbot 和 Cloudflare 插件，只接收预编译 wheel。它只在申请、续期时运行，没有额外常驻 Python 服务。

| 内容 | 路径 |
| --- | --- |
| 站点归属与摘要 | /etc/wren/https/site.json |
| ACME 账户、证书、续期配置 | /etc/wren/https/letsencrypt |
| Cloudflare 凭据 | /etc/wren/https/yuji-*-cloudflare.ini |
| 公开验证文件目录 | /var/lib/wren-acme |
| 私有工具日志 | /var/lib/wren-https |
| 续期计时器 | wren-https-renew.timer |
| 续期服务 | wren-https-renew.service |

计时器每天检查两次，并有随机延迟；只有接近续期时间才向 CA 申请。发生实际续期后，先校验证书和 Nginx 配置，再平滑重载。证书未变化时不会为例行检查重载 Nginx。续期脚本随签名发行包更新，不依赖单独下载的远程脚本。

~~~sh
systemctl list-timers wren-https-renew.timer
systemctl start wren-https-renew.service
journalctl -u wren-https-renew.service -n 60 --no-pager
~~~

首次申请或续期失败的详情保存在 /var/lib/wren-https/last-certbot.log，仅 root 可读。Token 失效时使用 root 编辑对应凭据文件，保持 0600，再启动续期服务。不要公开原始证书日志、ACME 账户目录或凭据文件。

重复选择菜单 13、填写同一域名，会检查当前站点并保留有效证书，避免重复申请。自动生成文件被手动编辑后，摘要检查会阻止静默覆盖；此时请核对文件，使用手动管理或恢复本工具原配置。请勿修改 site.json 中的摘要来跳过检查。

## 失败、迁移与卸载

配置前检查已有站点，写入后先执行 Nginx 配置校验再重载。证书失败、HTTPS 健康检查失败或续期服务安装失败时，恢复原站点文件和主控入口；已下载的运行依赖、私有 ACME 账户及证书会保留，便于重试。不要在配置期间强制断电；操作系统崩溃、磁盘只读等情况不能依靠进程内回滚，需通过 SSH 检查现场。

已有节点且需要改变主控域名时，先使用后台备份与迁移流程同步 Agent 连接信息；菜单不会只修改地址而留下失联的节点。自动 HTTPS 不代替已有的面板跨域名迁移功能。

菜单 12 的明确卸载操作会检查归属、移除本工具未被修改的站点和续期计时器；保留面板数据、证书与凭据目录。其他 Nginx 站点、Nginx 本身和系统 Python 不会被卸载。证书工具环境与专用 SELinux 策略保留供核对，不删除他人的系统配置。若自动站点已被手动更改，卸载会要求先核对，避免删除不再属于原配置的内容。

## 官方资料

- [Let’s Encrypt 验证方式](https://letsencrypt.org/docs/challenge-types/)
- [Nginx 官方 Linux 软件包](https://nginx.org/en/linux_packages.html)
- [Certbot Cloudflare 插件与 Token 权限](https://certbot-dns-cloudflare.readthedocs.io/en/stable/)
- [Cloudflare Full (strict)](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/full-strict/)

### 站点主域名与 Agent 副域名

运行 `sudo wren https`（菜单 13）。安装结束时也可直接进入此步骤。

| 输入 | 用途 | 解析方式 |
| --- | --- | --- |
| 站点主域名，例如 monitor.example.com | 管理后台、公开看板、浏览器 SSH | 可直连，也可使用支持 HTTPS 和 WebSocket 的 CDN |
| Agent 副域名，例如 agent.example.com | 一次性安装脚本、领取配置、证书签发和 Agent WSS | **仅 DNS**。A/AAAA 指向主控源站，关闭反向代理型 CDN。Cloudflare 请选择灰云「仅 DNS」 |

向公网开放 80/443。配置器分别为两个域名申请和续期 HTTPS 证书，使用独立的客户端 CA。副域名必须把 TLS 交给源站 Nginx。验证成功后，脚本自动填好「面板设置 → 域名绑定」。

**添加服务器。** 在主域名后台添加节点。一次性命令从副域名下载脚本，使用短时单次授权从同一副域名领取安装包。一次性接入和 SSH 部署都在节点上生成私钥，以短时签发授权提交 CSR。主控绑定叶证书指纹。随后 Agent 连接 `wss://副域名/api/agent`，必须同时通过客户端证书、节点身份及令牌验证。浏览器仍从主域名打开 SSH 终端。

**更换域名。** 先准备好新 DNS，再在面板设置提交新的主、副域名组合，重新验证管理员身份。自动托管模式会申请缺少的证书、检查两个公网入口、应用新绑定并调度既有节点迁移。主域名变化时从新地址重新登录。迁移期间保留旧副域名的 DNS，待已有节点在新地址上报后移除。无需重新登记节点或更换同一客户端 CA。节点管理状态可查看迁移结果，离线节点会重试。首次将旧的纯令牌节点迁入证书模式时，使用支持证书签发的恢复组件，或在节点上重新执行一次性接入命令。

**一键主控使用自管反向代理。** 在主控机运行 `sudo wren domains-template monitor.example.com agent.example.com`。它准备本实例专属 CA，打印主域名附加配置和副域名 HTTPS server 的配置内容。用两个独立 HTTPS 站点分别保存；手动站点沿用自己的服务器证书续期。主站保留原面板反代，将 Host 传为实际主域名。副站删除与模板重复的默认 location；保留证书与 ACME 验证配置。Nginx 测试并重载后，在面板填写两域名。以后修改绑定前，先在自行维护的代理上准备新域名、服务器证书和同样的验证片段。主控仅管理自身绑定，不写宝塔站点文件。

手动安装的 systemd 服务使用 [Nginx + Rust 配置教程](Nginx-Rust部署教程.md) 中的 `manual_domains.py enable` 与 `template`。

从旧版本升级的一键安装，如果后台提示绑定服务尚未启用，在主控机运行一次 `sudo wren domains-enable`。维护客户端 CA、节点证书和网关凭据时一并备份主控配置与控制数据。通过短时接入重新签发可更新节点叶证书，自动 HTTPS 定时器负责域名的服务器证书。
