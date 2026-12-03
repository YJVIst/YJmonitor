"""Relocate the standard panel while serializing with its signed updater."""
import fcntl
import importlib.util
import os
from pathlib import Path
import subprocess

from wren_units import UNIT_DIR, migrate_unit, relocate_program, trusted_text


def move(root, state, settings, updater, arch):
    target = Path('/opt/wren')
    unit = UNIT_DIR/'wren.service'
    if root != target and os.path.lexists(target):
        raise ValueError(f'目标程序目录已被占用：{target}')
    if not (root/'storage').is_symlink() or (root/'storage').resolve() != state.parent:
        raise ValueError('状态目录与登记实例不匹配')
    spec = importlib.util.spec_from_file_location('menu',root/'ops/install-command.py')
    menu = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(menu)

    def register(path):
        subprocess.run(['python3', str(path/'ops/update-panel.py'), '--configure', '--name', 'main',
                        '--root', str(path), '--state', str(state), '--service', unit.name,
                        '--origin', settings['origin'], '--listen', '127.0.0.1:' + str(settings['port']),
                        '--distribution', 'rust'], check=True)

    updater.select_layout(root)
    work = updater.BASE/'main'
    updater.private(work)
    with (work/'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        old = UNIT_DIR / (root.name + '.service')
        source = unit if unit.is_file() and (root == target or not old.exists() or old.is_symlink()) else old
        payload = root/'bin'/('probe-linux-' + arch)
        binary = root/'bin/wren' if source == unit else payload
        prefix = f'ExecStart={binary} -state {state} '
        lines = [line for line in trusted_text(source).splitlines() if line.startswith(prefix) and line.endswith(' -web')]
        if len(lines) != 1:
            raise ValueError('请先核对登记主控的启动目录与参数')
        if root == target:
            menu.install(target)
            register(target)
            return
        menu.install(root)
        migrate_unit(root.name, 'wren', payload, root/'bin/wren', lines[0].split(' ', 1)[1])
        try:
            with relocate_program(root,target,unit):
                register(target)
                menu.install(target, previous_root=root)
        except BaseException:
            # Older callbacks and any partially updated wrappers must keep the original root.
            if root.is_dir() and not root.is_symlink():
                register(root)
                menu.install(root, previous_root=target)
            raise
