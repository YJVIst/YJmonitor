#!/usr/bin/env python3
"""Migrate a registered YJ one-click installation while preserving numeric ownership."""
from contextlib import ExitStack
import fcntl
import grp
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import tempfile

import nginx_setup as nginx
import manage

ROOT = Path('/opt/wren')
SYSTEM = Path('/etc/systemd/system')
DIRS = tuple(map(Path, ('/var/lib/YJ', '/etc/YJ', '/var/lib/YJ-update', '/usr/local/lib/YJ',
                        '/var/backups/YJ', '/var/lib/YJ-https', '/var/lib/YJ-acme',
                        '/var/lib/YJ-domain-requests', '/opt/YJ-certbot')))
UNITS = ('YJ-update-main.path', 'YJ-update-main.service', 'YJ-domains.path', 'YJ-domains.service',
         'YJ-https-renew.timer', 'YJ-https-renew.service')


def ctl(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, stdout=subprocess.DEVNULL).returncode


def target(path):
    return path.with_name(path.name.replace('YJ', 'wren', 1))


def vacant(path):
    if os.path.lexists(path):
        raise ValueError(f'目标已存在，请核对 {path}')


def rewrite(text):
    for directory in (*sorted(DIRS, key=lambda p: -len(str(p))), Path('/opt/YJ')):
        text = re.sub(re.escape(str(directory))+r'(?=/|[\s;"\x27]|$)', str(target(directory)), text)
    for unit in UNITS:
        text = text.replace(unit, unit.replace('YJ', 'wren', 1))
    return text.replace('\nUser=YJ\n', '\nUser=wren\n').replace('\nGroup=YJ\n', '\nGroup=wren\n')


def save(path, data, mode):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            os.fchmod(fd, mode)
            out.write(data)
            out.flush()
            os.fsync(fd)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def change(tx, path, content):
    before = nginx.trusted(path).read_bytes()
    mode = stat.S_IMODE(path.stat().st_mode)
    save(path, content, mode)
    tx.callback(save, path, before, mode)


def move(tx, path, destination):
    vacant(destination)
    path.rename(destination)
    tx.callback(destination.rename, path)


def exclusive_lock(stack, path):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    lock = stack.enter_context(os.fdopen(fd, 'r+'))
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)


def migrate():
    if os.geteuid() or Path(__file__).resolve().parents[1] != ROOT:
        raise ValueError('请从已升级的 /opt/wren 以 root 执行')
    storage = ROOT/'storage'
    if storage.is_symlink() and storage.readlink() == target(DIRS[0]) and Path('/etc/wren/instance.json').is_file():
        print('wren 系统目录已登记。')
        return
    if not storage.is_symlink() or storage.readlink() != DIRS[0]:
        raise ValueError('仅支持已登记的 YJ 一键安装实例')
    cfg = json.loads(nginx.trusted(Path('/etc/YJ/update/main.json')).read_bytes())
    if (cfg.get('root'), cfg.get('state'), cfg.get('service')) != (str(ROOT), '/var/lib/YJ/control', 'wren.service'):
        raise ValueError('更新器登记信息与主控不匹配')
    if len(list(Path('/etc/YJ/update').glob('*.json'))) != 1:
        raise ValueError('旧目录中登记了多个主控，请分别核对各实例的更新器')
    user = pwd.getpwnam('YJ')
    if (user.pw_uid == 0 or user.pw_dir != str(DIRS[0]) or grp.getgrgid(user.pw_gid).gr_name != 'YJ'
            or DIRS[0].stat().st_uid != user.pw_uid):
        raise ValueError('原服务账户或目录归属不匹配')
    for lookup in (pwd.getpwnam, grp.getgrnam):
        try: lookup('wren')
        except KeyError: continue
        raise ValueError('系统账户或组 wren 已存在')
    directories = []
    for directory in DIRS:
        nginx.parents_safe(directory.parent)
        vacant(target(directory))
        if os.path.lexists(directory):
            info = directory.lstat()
            owner = user.pw_uid if directory.name in ('YJ', 'YJ-domain-requests') and directory.parent == Path('/var/lib') else 0
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != owner or info.st_mode & 0o022:
                raise ValueError(f'原目录归属或权限异常 {directory}')
            directories.append(directory)
    unit = SYSTEM/'wren.service'
    if ('\nUser=YJ\n' not in nginx.trusted(unit).read_text()
            or 'ExecStart=/opt/wren/bin/wren -state /var/lib/YJ/control ' not in unit.read_text()):
        raise ValueError('主控服务与原实例不匹配')
    units = []
    for name in UNITS:
        path = SYSTEM/name
        vacant(target(path))
        if path.exists():
            nginx.trusted(path)
            if name.endswith('.service') and ctl('is-active','--quiet',name,check=False)==0:
                raise ValueError(f'{name} 正在执行，请完成后重试')
            units.append(path)
    metadata = Path('/etc/YJ/https/site.json')
    site = None
    if metadata.exists():
        meta = json.loads(nginx.trusted(metadata).read_bytes())
        site = nginx.safe_nginx_path(Path(meta['site']))
        nginx.parents_safe(site.parent)
        if site.name != 'YJ-managed.conf' or hashlib.sha256(nginx.trusted(site).read_bytes()).hexdigest() != meta['site_sha256']:
            raise ValueError('自动 Nginx 站点登记摘要不匹配')
        vacant(target(site))
        server = nginx.discover_nginx(False)
        nginx.nginx_check(server)
    active = [p for p in units if ctl('is-active', '--quiet', p.name, check=False) == 0]
    enabled = [p for p in units if subprocess.run(['systemctl','is-enabled',p.name],
               capture_output=True,text=True).stdout.strip() == 'enabled']
    running = ctl('is-active','--quiet',unit.name,check=False) == 0
    with ExitStack() as locks, ExitStack() as tx:
        for path in ('/run/YJ-manage.lock','/run/wren-manage.lock','/var/lib/YJ-update/main/lock'):
            exclusive_lock(locks,path)
        if site:
            tx.callback(nginx.nginx_reload, server)
        if running:
            tx.callback(ctl,'start',unit.name)
        for p in active:
            ctl('stop', p.name)
            tx.callback(ctl, 'start', p.name)
        for p in enabled:
            ctl('disable', p.name)
            tx.callback(ctl, 'enable', p.name)
        tx.callback(ctl,'daemon-reload')
        if running:
            ctl('stop',unit.name)
        for directory in directories:
            dest = target(directory)
            move(tx,directory,dest)
            # Certbot virtualenvs and existing ACME renewal files contain absolute paths.
            if site and directory in (Path('/etc/YJ'),Path('/opt/YJ-certbot'),Path('/var/lib/YJ-https'),Path('/var/lib/YJ-acme')):
                directory.symlink_to(dest.name, target_is_directory=True)
                tx.callback(directory.unlink)
        subprocess.run(['usermod','-l','wren','-d','/var/lib/wren','YJ'],check=True)
        tx.callback(subprocess.run,['usermod','-l','YJ','-d','/var/lib/YJ','wren'],check=True)
        subprocess.run(['groupmod','-n','wren','YJ'],check=True)
        tx.callback(subprocess.run,['groupmod','-n','YJ','wren'],check=True)
        storage.unlink()
        tx.callback(storage.symlink_to, DIRS[0])
        storage.symlink_to(target(DIRS[0]))
        tx.callback(storage.unlink)
        for path in [unit, *sorted(unit.with_suffix('.service.d').glob('*.conf')), *units]:
            change(tx, path, rewrite(nginx.trusted(path).read_text()).encode())
            if path in units:
                move(tx,path,target(path))
        new_cfg = Path('/etc/wren/update/main.json')
        cfg['state']='/var/lib/wren/control'
        change(tx,new_cfg,json.dumps(cfg).encode())
        if site:
            content = rewrite(site.read_text()).encode()
            change(tx,site,content)
            move(tx,site,target(site))
            meta.update(site=str(target(site)),site_sha256=hashlib.sha256(content).hexdigest())
            change(tx,Path('/etc/wren/https/site.json'),json.dumps(meta).encode())
            if Path('/sys/fs/selinux/enforce').exists():
                for dest,kind in (('/etc/wren/https','cert_t'),('/var/lib/wren-acme','httpd_sys_content_t')):
                    pattern=dest+'(/.*)?'
                    subprocess.run(['semanage','fcontext','-a','-t',kind,pattern],check=True)
                    tx.callback(subprocess.run,['semanage','fcontext','-d',pattern],check=True)
                    subprocess.run(['restorecon','-RF',dest],check=True)
            nginx.nginx_check(server)
        ctl('daemon-reload')
        if running:
            ctl('start',unit.name)
            tx.callback(ctl,'stop',unit.name)
            manage.helper().check(cfg,None)
        for p in enabled:
            ctl('enable',target(p).name)
            tx.callback(ctl,'disable',target(p).name)
        for p in active:
            ctl('start',target(p).name)
            tx.callback(ctl,'stop',target(p).name)
        if site:
            nginx.nginx_reload(server)
        tx.pop_all()
    print('wren 系统目录、服务账户和更新器已迁移。')


if __name__ == '__main__':
    migrate()

