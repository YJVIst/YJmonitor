#!/usr/bin/env python3
"""Register an existing, non-root native systemd controller with a manual reverse proxy."""
import contextlib
import fcntl
import http.client
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import time
import urllib.parse

import domain_bindings as bindings
import nginx_setup as nx

LIB = Path('/usr/local/lib/wren-domain-bindings')


def service_info(service):
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}', service):
        raise ValueError('请填写 systemd 服务名，不含 .service 后缀')
    unit = service + '.service'
    def prop(key):
        return subprocess.check_output(['systemctl', 'show', '-p', key, '--value', unit], text=True).strip()
    args = prop('ExecStart')
    user = prop('User')
    listen = re.search(r' -listen 127\.0\.0\.1:([0-9]+)(?: |;)', args)
    origin = re.search(r' -origin (https?://[^ ;]+)', args)
    if not listen or not origin or ' -web' not in args or not user or pwd.getpwnam(user).pw_uid == 0:
        raise ValueError('需要以独立服务账号运行的原生 -web 主控，并监听 127.0.0.1')
    canonical = prop('Id').removesuffix('.service')
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,80}', canonical):
        raise ValueError('无法确定主控服务名')
    return user, int(listen[1]), origin[1], canonical


def main():
    if os.geteuid() or len(sys.argv) < 3:
        raise ValueError('用法：sudo python3 ops/manual_domains.py enable 服务名，或 template 服务名 主域名 副域名')
    action, service, *args = sys.argv[1:]
    if service in ('YJ', 'yuji-probe') or (service == 'wren' and any(Path(p).is_file() for p in ('/etc/wren/instance.json', '/etc/YJ/instance.json'))):
        raise ValueError('一键安装实例请使用 sudo wren domains-template 主域名 副域名')
    user, port, initial, nx.PANEL_SERVICE = service_info(service)
    nx.NAME = service
    nx.CONF = Path('/etc') / (service + '-domains') / 'https'
    base = nx.CONF.parent
    nx.directory(base)
    with (base/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == 'enable' and not args:
            nx.directory(LIB, 0o755)
            for name in ('manual_domains.py','domain_bindings.py','nginx_setup.py','agent-mtls.py'):
                nx.write(LIB/name, (Path(__file__).parent/name).read_text(), 0o644)
            bindings.enable(user, f'/usr/bin/python3 {LIB}/manual_domains.py apply {service}')
            subprocess.run(['systemctl','restart',service], check=True)
            return
        if action == 'template' and len(args) == 2:
            main_host, agent = bindings.domains(*args)
            bindings.prepare_ca()
            print('先替换两个 HTTPS server 中已有的 ssl_ciphers、ssl_session_cache 和 ssl_session_tickets，避免指令重复。')
            print(nx.TLS13_SERVER_POLICY)
            print(f'{main_host} 的 HTTPS server 内加入：\ninclude {bindings.direct_dir()}/proof.conf;\nlocation = /api/agent {{ return 404; }}')
            print('Agent 副域名使用仅 DNS，关闭代理和 CDN。副域名 HTTPS server 内加入：')
            print(bindings.agent_server(agent,port,False,managed=False))
            return
        if action != 'apply' or args:
            raise ValueError('参数不正确')
        drop = nx.SYSTEMD/(nx.PANEL_SERVICE+'.service.d')/'96-panel-domain.conf'
        origin = initial
        if drop.exists():
            nx.trusted(drop)
            m = re.search(r'^Environment=YJ_PANEL_DOMAIN=(.+)$', drop.read_text(), re.M)
            if not m:
                raise ValueError('面板域名配置无效')
            origin = 'https://' + nx.domain_name(m[1])
        def configure(url, backend_port):
            host = urllib.parse.urlsplit(url).netloc
            if url == initial:
                drop.unlink(missing_ok=True)
            else:
                nx.write(drop, '[Service]\nEnvironment=YJ_PANEL_DOMAIN='+nx.domain_name(host)+'\n', 0o644)
            nx.run(['systemctl','daemon-reload'])
            nx.run(['systemctl','restart',service])
            for _ in range(30):
                with contextlib.suppress(OSError, http.client.HTTPException):
                    conn = http.client.HTTPConnection('127.0.0.1', backend_port, timeout=2)
                    try:
                        conn.request('GET','/',headers={'Host':host})
                        if conn.getresponse().status == 200:
                            return
                    finally:
                        conn.close()
                time.sleep(0.3)
            raise ValueError('主控未确认新域名')
        bindings.apply_request({'port':port,'origin':origin},configure,None,user)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit('域名配置未完成：'+str(error))
