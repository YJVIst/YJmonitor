#!/usr/bin/env python3
"""Move an existing one-click instance to wren, preserving its account and state."""
import os
from pathlib import Path

import manage
from relocate_panel import move


def main():
    root = Path(__file__).resolve().parents[1]
    if os.geteuid() or root not in (Path('/opt/wren'), Path('/opt/YJ'), Path('/opt/yuji-probe')):
        raise ValueError('请在一键安装的主控目录下以 root 执行')
    move(root, manage.STATE, manage.settings(), manage.helper(), manage.ARCH)
    print('主控服务已登记为 wren.service；管理命令为 sudo wren。')


if __name__ == '__main__':
    main()
