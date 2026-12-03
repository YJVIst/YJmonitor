# Agent 的双向 TLS

主站和 Agent 使用独立域名时，请按[双域名绑定与仅 DNS 的 Agent 入口](自动HTTPS.md#站点主域名与-agent-副域名)配置两套虚拟主机。一次性接入、签发与 WSS 均通过副域名。

WSS 继续校验主控域名、服务端证书和节点令牌。启用客户端证书后，TLS 入口还会验证 Agent 的证书与私钥持有证明；主控将该张叶证书的 SHA-256 与节点 ID 匹配。直连使用 Nginx，经 Cloudflare 橙云时使用边缘 mTLS。两种模式均需信任终止 TLS 的入口。

本版标准双域名安装会在一次性接入或 SSH 安装过程中签发证书。以下手工签发及 Worker 配置用于已有自管策略的维护；正常双域名接入请使用[一键 HTTPS 流程](自动HTTPS.md)。

## 核对 Agent 连接的密钥交换

支持混合握手的 Agent 在 TLS 1.3 中优先提供 `X25519MLKEM768`。该组将 X25519 与 ML-KEM-768 结合。节点证书仍按原流程签发，主控继续验证节点令牌与绑定的证书。传统 TLS 入口可与同一 Agent 协商双方支持的传统组。

自动部署的副域名已启用 TLS 1.3，曲线选择沿用 Nginx 所链接 TLS 库的默认配置。手动反代或宝塔部署可用 `nginx -V` 检查实际加载的 OpenSSL 版本。OpenSSL 3.5 的默认组包含该混合组。若手动部署在副域名继承了仅含传统组的曲线列表，可在确认符合站点策略后用 `ssl_ecdh_curve auto;` 恢复库的默认选择，执行 `nginx -t` 并重载，再重连 Agent 核对。[OpenSSL 组配置](https://docs.openssl.org/3.5/man3/SSL_CTX_set1_curves/)

在被控机执行以下命令，多个实例时替换为该实例的服务名。

~~~sh
journalctl -u wren-agent.service -g 'WSS control channel connected' -n 5 --no-pager
~~~

已验证节点证书的混合握手会显示 `verified client certificate; protocol=TLSv1_3 group=X25519MLKEM768`。例如 `group=X25519` 表示此次连接使用传统密钥交换。以 Agent 自身最近一次成功的 WSS 日志核对真实节点。浏览器到面板的 HTTPS、内层 SSH 和软件发行签名各自独立。

## 为一台节点准备身份证书

在被控机用 root 创建独立的密钥和 CSR，示例中的 NODE_ID 替换成管理后台的真实节点 ID。每台节点单独生成。私钥留在这台机器。

~~~sh
install -d -m 0700 /etc/wren-agent-mtls
cd /etc/wren-agent-mtls
umask 077
test ! -e client.key && openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes \
  -keyout client.key -out client.csr -subj "/CN=NODE_ID"
~~~

将 CSR 交给入口信任的 CA 签发，证书用途为 TLS 客户端认证（clientAuth）。将返回的叶证书和所需中间证书按此顺序放入 client.pem。直连可使用独立的私有客户端 CA；该 CA 的签名密钥留在签发端。Cloudflare 模式可在该域的客户端证书管理中使用节点生成的 CSR 签发。将公开的叶证书副本交给主控管理员绑定。

为 Agent 服务配置 systemd drop-in。已有节点在代理和主控准备好后再重启。systemd 247 以前可改为仅允许服务账户读取的身份目录，并将环境变量设为该绝对路径。

~~~ini
[Service]
LoadCredential=client.pem:/etc/wren-agent-mtls/client.pem
LoadCredential=client.key:/etc/wren-agent-mtls/client.key
Environment=YJ_AGENT_MTLS_IDENTITY=%d
~~~

身份目录只用于控制通道。指定身份的 Agent 遇到文件错误、密钥不匹配或主控未确认绑定时，不能进入正常上报；外部地区查询始终使用独立的 TLS 配置。

## 主控策略

在主控机使用当前安装目录中的 ops/agent-mtls.py。以下示例使用 root 私有目录。init 只执行一次。节点可在管理后台先创建，再登记其证书。bind 可在维护窗口内先登记第一台，并将其余旧节点留在兼容模式。

~~~sh
install -d -m 0700 /etc/wren/agent-mtls
POLICY=/etc/wren/agent-mtls/policy.json
python3 ops/agent-mtls.py "$POLICY" init nginx
python3 ops/agent-mtls.py "$POLICY" bind NODE_ID /path/to/node-leaf.pem
~~~

Cloudflare 部署将 init 的入口参数改为 cloudflare。为主控服务添加 drop-in，再执行 systemctl daemon-reload 和主控服务重启。主控启动时载入整份策略；指定策略无法读取或校验失败时启动会失败。后续修改绑定也需要重启主控，已有连接将在重连时重新验证。变更前备份策略；它含有代理与主控之间的秘密，应与入口配置、节点绑定一起保留在私有备份中。

~~~ini
[Service]
LoadCredential=agent-mtls.json:/etc/wren/agent-mtls/policy.json
Environment=YJ_AGENT_MTLS_POLICY=%d/agent-mtls.json
~~~

## Nginx 直接终止 Agent TLS

在 HTTPS server 内设置 ssl_client_certificate 指向受信客户端 CA 的公开 PEM 文件，设置 ssl_verify_client optional。这样同一站点仍支持普通浏览器和迁移中的旧 Agent。需要避免浏览器证书选择提示时可使用专属 Agent 域名，并为 Agent 配置与证书匹配的 WSS 地址。

在处理 /api/agent 的精确 location 内 include 以下命令生成的私有文件。它覆盖客户端提交的同名头，只转发由 Nginx 当前 TLS 会话产生的验证结果和叶证书。勿使用 optional_no_ca。签发带中间 CA 的证书时按链长设置 ssl_verify_depth。

~~~sh
python3 ops/agent-mtls.py "$POLICY" nginx-headers /etc/wren/agent-mtls/headers.conf
~~~

已有独立 Agent location 的模板可直接在该 location 内 include。通过旧版一键 HTTPS 菜单生成的站点会保留 /etc/wren/agent-mtls/实际域名/server-*.conf 入口，可在其中加入以下配置，端口按该实例实际监听地址填写。用 nginx -t 核对后 reload。

~~~nginx
ssl_client_certificate /etc/wren/agent-mtls/client-ca.pem;
ssl_verify_client optional;
location = /api/agent {
    proxy_pass http://127.0.0.1:19281;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    include /etc/wren/agent-mtls/headers.conf;
    proxy_read_timeout 185s;
    proxy_buffering off;
}
~~~

## Cloudflare 终止 Agent TLS

在 Agent 域名启用 Cloudflare 客户端证书校验，并选择 Full (strict) 回源。将仓库 ops/templates/agent-mtls-worker.mjs 作为该域 /api/agent 的 Worker Route，设置 AGENT_HOST 为无端口的 Agent 域名，YJ_PROXY_SECRET 为策略中 proxy_secret 的同值 Worker Secret。通过私有通道写入 Secret，避免进入源代码、历史、日志或公开响应；源站也不要记录包含认证头的请求。Worker 使用 Cloudflare 当前 TLS 会话的证书校验、撤销状态和 SHA-256；它先移除来访请求的认证头，只在验证通过后设置给源站。回源 Nginx 原样传递这些头，不添加直连模式的 headers.conf。主控后端保持回环监听。保留正常源站 WebSocket Upgrade 配置。

迁移时仅对已绑定节点强制 mTLS。待所有节点完成后，可再在 Cloudflare 为 Agent 路径启用“无有效客户端证书则拦截”的规则。单独启用 Cloudflare 的回源客户端证书不能验证各 Agent。

## 轮换、吊销和验收

- 在已认证的 /api/admin/nodes 中，agentClientCertVerified 为 true 表示当前实际在线连接通过了证书验证。离线时为 false。公共看板不返回该字段。
- 轮换时用 bind NODE_ID old.pem new.pem 同时允许两张叶证书，重启主控。节点换用新证书并重启 Agent、核对心跳后，再 bind NODE_ID new.pem 并重启主控。即使续期沿用原私钥，也要更新叶证书指纹。
- 紧急吊销使用 revoke NODE_ID 并重启主控，该节点会保留拒绝记录；同时按签发 CA 流程撤销证书。签发新证书后可重新绑定。
- 全部完成后使用 require-all 并重启主控；此后新装节点也需要先绑定证书和安装 Agent 身份。策略和认证材料应在恢复备份、重装和迁移主控时一并配置。已绑定的节点从启用时起就拒绝纯令牌接入。
- 对希望维持证书保护的节点，回退应使用另一个同样支持该功能的版本。回退到旧主控会失去服务端的证书绑定检查；带身份配置的新版 Agent 会拒绝这种连接。

[Cloudflare 客户端证书](https://developers.cloudflare.com/ssl/client-certificates/) · [Nginx 客户端证书校验](https://nginx.org/en/docs/http/ngx_http_ssl_module.html#ssl_verify_client)

### 从已有严格 Worker 切换到源站验证

先升级主控及各 Agent，保留原 Worker 路由、逐节点证书策略和回退副本。检查新副域名直接解析到源站且节点能访问其 443 端口。管理员进行分批迁移时，可在主控服务的临时 systemd drop-in 中用 `LoadCredential` 加载旧策略，将 `YJ_AGENT_MTLS_PREVIOUS_POLICY` 指向旧策略，并以 `YJ_AGENT_MIGRATION_CANARY` 指定首台节点 ID。运行 HTTPS 配置时设置 `YJ_KEEP_PREVIOUS_MTLS=1`，使旧主域名在迁移期间继续接收原 Worker 已验证且已绑定的证书。新副域名始终使用源站签发的证书。

核对首台新证书、上报地址、心跳和真实 SSH 后，移除首台节点限制并重启主控。全部节点改用新副域名后移除旧策略环境项，重新运行普通 HTTPS 配置，让主域名停止接受 Agent WSS，最后撤下原 Worker 路由。保留离线节点的恢复入口直至完成迁移。
