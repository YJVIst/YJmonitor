#!/usr/bin/env python3
"""Move an existing one-click instance to wren, preserving its account and state."""
import importlib.util
import os
from pathlib import Path
import subprocess

import manage
from wren_units import UNIT_DIR, migrate_unit, trusted_text


def main():
    root = Path(__file__).resolve().parents[1]
    if os.geteuid() or root not in (Path('/opt/YJ'), Path('/opt/yuji-probe')):
        raise ValueError('请在一键安装的主控目录下以 root 执行')
    old = UNIT_DIR / (root.name + '.service')
    new = UNIT_DIR / 'wren.service'
    settings = manage.settings()
    payload = root/'bin'/('probe-linux-' + manage.ARCH)
    source = new if new.is_file() and (not old.exists() or old.is_symlink()) else old
    raw = trusted_text(source)
    binary = root/'bin/wren' if source == new else payload
    prefix = f'ExecStart={binary} -state {manage.STATE} '
    lines = [line for line in raw.splitlines() if line.startswith(prefix) and line.endswith(' -web')]
    if len(lines) != 1:
        raise ValueError('请先核对现有主控服务启动参数')
    # Preflight every command before changing the working service.
    spec = importlib.util.spec_from_file_location('menu', root/'ops/install-command.py')
    menu = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(menu)
    menu.install(root)
    migrate_unit(root.name, 'wren', payload, root/'bin/wren', lines[0].split(' ', 1)[1])
    subprocess.run(['python3', str(root/'ops/update-panel.py'), '--configure', '--name', 'main',
                    '--root', str(root), '--state', str(manage.STATE), '--service', new.name,
                    '--origin', settings['origin'], '--listen', '127.0.0.1:' + str(settings['port']),
                    '--distribution', 'rust'], check=True)
    print('主控服务已登记为 wren.service；管理命令为 sudo wren。')


if __name__ == '__main__':
    main()
