"""Runtime names for native YJmonitor services. Instance paths retain their original identity."""
import os
from contextlib import contextmanager
from pathlib import Path
import re
import stat
import subprocess
import tempfile

UNIT_DIR = Path('/etc/systemd/system')


def node_unit_name(instance):
    match = re.fullmatch(r'vistart-probe-(test-)?agent(-[0-9a-f]{16})?', instance)
    if not match:
        raise ValueError('未知的 Agent 实例')
    return 'wren-agent' + ('-test' if match[1] else '') + (match[2] or '')


def executable_lines(payload, executable):
    # Old signed updaters atomically replace the architecture payload, including on rollback.
    # Run a named copy so both /proc/comm and /proc/exe report the installed executable.
    for path in (payload, executable):
        if not re.fullmatch(r'/[a-zA-Z0-9_./-]+', str(path)) or '..' in Path(path).parts:
            raise ValueError('无效的程序目录')
    return (f"ExecStartPre=+/bin/sh -ec 'if ! /usr/bin/cmp -s {payload} {executable}; then "
            f"/usr/bin/install -m 0755 {payload} {executable}.next && "
            f"/usr/bin/mv -fT {executable}.next {executable}; fi'\nExecStart={executable}")


def unit_ctl(*args, check=True):
    return subprocess.run(['systemctl', *args], check=check, stdout=subprocess.DEVNULL)


def loaded(unit):
    return subprocess.check_output(['systemctl', 'show', '-p', 'LoadState', '--value', unit],
                                   text=True).strip() != 'not-found'


def trusted_text(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
        raise ValueError(f'服务文件非 root 独占管理：{path}')
    return path.read_text()


def write_unit(path, content):
    fd, tmp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as out:
            out.write(content)
            os.fchmod(out.fileno(), 0o644)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def migrate_unit(instance, name, payload, executable, arguments, *, custom_dropin=False):
    old = UNIT_DIR / (instance + '.service')
    new = UNIT_DIR / (name + '.service')
    old_drop = old.with_suffix('.service.d')
    new_drop = new.with_suffix('.service.d')
    original = f'ExecStart={payload} {arguments}'
    replacement = executable_lines(payload, executable) + ' ' + arguments
    if new.exists() or new.is_symlink():
        if (original.replace(str(payload), str(executable), 1) not in trusted_text(new).splitlines()
                or (os.path.lexists(old) and not (old.is_symlink() and old.resolve() == new))):
            raise ValueError(f'目标服务名已被占用：{new.name}')
        return
    if loaded(new.name) or new_drop.is_symlink() or new_drop.exists():
        raise ValueError(f'目标服务或配置目录已存在：{new.name}')
    if not os.path.lexists(old):
        if loaded(old.name):
            raise ValueError(f'请先核对自定义服务：{old.name}')
        return
    raw = trusted_text(old)
    if raw.splitlines().count(original) != 1:
        raise ValueError(f'旧服务启动参数与登记实例不匹配：{old.name}')
    if old_drop.is_symlink() or (old_drop.exists() and not old_drop.is_dir()):
        raise ValueError('旧服务配置目录异常')
    for parent in [*reversed(Path(payload).parents)]:
        info = parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
            raise ValueError(f'程序目录非 root 独占管理：{parent}')
    if old_drop.is_dir() and not custom_dropin:
        for drop in old_drop.glob('*.conf'):
            if any(line.strip().startswith('ExecStart=') for line in trusted_text(drop).splitlines()):
                raise ValueError(f'请先人工迁移自定义启动项：{drop}')
    enabled = unit_ctl('is-enabled', '--quiet', old.name, check=False).returncode == 0
    running = unit_ctl('is-active', '--quiet', old.name, check=False).returncode == 0
    moved = False
    try:
        if running:
            unit_ctl('stop', old.name)
        if enabled:
            unit_ctl('disable', old.name)
        write_unit(new, raw.replace(original, replacement).replace('\nType=simple\n', '\nType=exec\n'))
        if old_drop.exists():
            old_drop.rename(new_drop)
            moved = True
        old.unlink()
        old.symlink_to(new.name)
        unit_ctl('daemon-reload')
        if enabled:
            unit_ctl('enable', new.name)
        if running:
            unit_ctl('start', new.name)
    except BaseException:
        if new.is_file():
            unit_ctl('disable', '--now', new.name, check=False)
        write_unit(old, raw)
        if moved:
            new_drop.rename(old_drop)
        new.unlink(missing_ok=True)
        unit_ctl('daemon-reload')
        if enabled:
            unit_ctl('enable', old.name)
        if running:
            unit_ctl('start', old.name)
        raise


def checked_program_dir(path):
    for directory in [*reversed(path.parents), path]:
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid or info.st_mode & 0o022:
            raise ValueError(f'程序目录权限或类型异常：{directory}')


@contextmanager
def relocate_program(old, new, unit):
    """Keep legacy recovery commands valid and undo the move if registration fails."""
    checked_program_dir(old)
    if old.parent != new.parent or os.path.lexists(new):
        raise ValueError(f'目标程序目录已被占用：{new}')
    raw = trusted_text(unit) if os.path.lexists(unit) else None
    if raw is not None and not any(line.startswith('ExecStart=' + str(old) + '/') for line in raw.splitlines()):
        raise ValueError(f'请核对原服务的启动目录：{unit}')
    running = raw is not None and unit_ctl('is-active', '--quiet', unit.name, check=False).returncode == 0
    moved = False
    try:
        if running:
            unit_ctl('stop', unit.name)
        old.rename(new)
        moved = True
        old.symlink_to(new.name, target_is_directory=True)
        if raw is not None:
            text = raw.replace(str(old) + '/', str(new) + '/')
            text = text.replace('WorkingDirectory=' + str(old) + '\n', 'WorkingDirectory=' + str(new) + '\n')
            write_unit(unit, text)
            unit_ctl('daemon-reload')
        if running:
            unit_ctl('start', unit.name)
        yield
    except BaseException:
        if moved:
            if running:
                unit_ctl('stop', unit.name, check=False)
            if old.is_symlink() and old.readlink() == Path(new.name):
                old.unlink()
            new.rename(old)
            if raw is not None:
                write_unit(unit, raw)
                unit_ctl('daemon-reload')
        if running:
            unit_ctl('start', unit.name)
        raise


def node_program(instance):
    old = Path('/opt') / instance
    new = Path('/opt') / node_unit_name(instance)
    if old.is_symlink():
        if old.resolve() != new or not new.exists():
            raise ValueError(f'旧路径指向未知的程序目录：{old}')
    elif old.exists():
        checked_program_dir(old)
        return old
    if os.path.lexists(new):
        checked_program_dir(new)
    return new


def migrate_node(instance):
    name = node_unit_name(instance)
    directory = node_program(instance)
    new = Path('/opt') / name
    if directory != new and os.path.lexists(new):
        raise ValueError(f'目标程序目录已被占用：{new}')
    migrate_unit(instance, name, directory/'agent', directory/'wren-agent',
                 f'-config /var/lib/{instance}/config.json')
    if directory != new:
        with relocate_program(directory, new, UNIT_DIR / (name + '.service')):
            pass
    return name
