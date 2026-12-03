# Rust 源码构建

普通宝塔安装使用完整 Release 安装包 bin/ 中的静态二进制（Git 源码树不携带二进制），无需 Rust、Cargo、Go、Node.js 或数据库。主控与 Agent 均为 Rust。本仓库以 -web 启动主控，由 Nginx 提供 TLS/WSS，不安装 PHP-FPM。

## 开发构建

在 Debian/Ubuntu 构建机安装 rust-toolchain.toml 指定的 Rust 工具链、CMake、musl-tools 和目标架构的 musl C 工具链。Debian amd64 构建机先执行 `dpkg --add-architecture arm64` 和 `apt-get update`，再安装 `gcc-aarch64-linux-gnu musl-dev:arm64`，并确认 `aarch64-linux-musl-gcc` 可用。通过 rustup 安装 x86_64-unknown-linux-musl 和 aarch64-unknown-linux-musl 目标，再在项目根目录执行：

```sh
./ops/build-backend.sh ./build
```

构建使用 Cargo.lock 锁定依赖，先运行格式检查、单元测试和 Clippy，再构建两种架构。正式版不要启用 `test-deployment`；该功能只为隔离测试服务改名，避免与生产 Agent 冲突。默认输出 `probe-linux-amd64`、`probe-linux-arm64` 与两个带版本号的 Agent。Cargo 编译目标名为 `wren` 和 `wren-agent`，发行资产沿用原文件名前缀以兼容签名更新器。

Nginx + Rust 发行版使用相同主控构建，-web 启用嵌入页面与网页安装，--install 从标准输入读取 JSON 完成 CLI 安装。构建前先生成前端资源并同步 app/view.html 与 public/assets，build.rs 会将它们编入主控二进制。

本版使用控制器 CLI：`-state`、`-listen`、`-origin`、`-web`。内部监听强制回环地址。`--version` 显示组件版本。

针对 Agent WSS 握手的集成测试可在构建后运行。测试使用回环网络与临时 CA。混合组测试需要 Python 链接 OpenSSL 3.5 或更高版本；设置 `WREN_TEST_PREVIOUS_AGENT` 为上版程序路径可同时验证旧 Agent。

~~~sh
WREN_TEST_AGENT_BINARY="$PWD/build/vistart-probe-agent-$(sed -n 's/^version = "\([^"]*\)"/\1/p' source/agent-rust/Cargo.toml | head -1)-linux-amd64" \
  python3 -m unittest discover -s ops/tests -p test_agent_tls_exchange.py -v
~~~

## 依赖扫描

分别在 `source/agent-rust` 和 `source/controller-rust` 执行 `cargo audit --json`，保留原始输出。主控 RSA 依赖的上游告警与可达性判断见 `docs/RUST-SECURITY.md`；不要过滤扫描输出或把已知告警称为零告警。发现新的告警需重新评审再发布。

## 前端

```sh
cd source/frontend-tools
npm ci --ignore-scripts
cd ..
node build.mjs
```

将生成的 `source/public/assets/` 复制到项目 `public/assets/`，将 `source/public/index.html` 复制为 `app/view.html`。先发布带内容哈希的资源，再替换模板。国家数据位于 `source/controller-rust/assets/countries.json`，旗帜与终端组件均自托管。

## Agent 发布源

主控从 https://github.com/YJVIst/wren/releases/download/v0.11.19/ 获取 `stable.json`，先用内嵌 Ed25519 公钥验证签名，再验证精确版本、架构、文件名、长度与 SHA-256。校验失败会终止部署，不执行远端二进制。

发布下载仅允许固定仓库 HTTPS 与 GitHub 资产 CDN，最多跟随 4 次重定向。其他 HTTP 客户端仍不跟随重定向。

自建发布源时，同时修改安装器和主控的下载地址、跳转白名单及版本；修改 `source/controller-rust/src/deploy.rs` 的地址，替换 `assets/release-public.txt` 的公钥，并用自己的离线私钥签署发布清单。签名私钥不得放入源码包或网站目录。普通使用者无需自己编译或签名。

主题时间轴与终端调色板测试：

    node --test source/tests/seasons.test.mjs

本仓库使用 ops/package-release.py 生成唯一的 Rust 发行包，默认 --variant rust。签名私钥必须放在源码树之外。0.11.19 主控与 0.2.12 Agent 共用 v0.11.19 发行地址。已有版本仍会访问各自固定的下载地址。

发布验收可将 YJ_TEST_CONTROLLER_BINARY 指向本次构建的主控，再执行 python3 -m unittest discover -s ops/tests，覆盖普通 HTTP 与已认证 Agent 升级握手。SSH/SFTP 集成验收使用临时回环 OpenSSH 实例、RSA 主机密钥与 Ed25519 客户端密钥。YJ_TEST_SFTP_DIR 指向含 host.pub 和 identity 的测试目录，YJ_TEST_SFTP_PORT 指向该实例端口；测试实例在只读隔离目录中提供内容为 `release fixture` 加换行的 /marker 文件。在 source/controller-rust 运行 `cargo test --locked --test release_sftp -- --ignored`。
