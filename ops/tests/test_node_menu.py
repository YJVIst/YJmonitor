"""Regression coverage for legacy and coexisting Agent authorization records."""
import base64
from contextlib import redirect_stdout
import io
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[2] / 'source/agent-rust/assets/wren-node'
loader = importlib.machinery.SourceFileLoader('node_menu', str(SOURCE))
spec = importlib.util.spec_from_loader(loader.name, loader)
menu = importlib.util.module_from_spec(spec)
loader.exec_module(menu)
OPTIONS = 'from="127.0.0.1,::1",no-agent-forwarding,no-port-forwarding,no-X11-forwarding'


class AgentMenuTests(unittest.TestCase):
    def test_sites_and_units_use_expected_layout(self):
        self.assertTrue(menu.managed('vistart-probe-agent'))
        self.assertTrue(menu.managed('vistart-probe-agent-0123456789abcdef'))
        for name in ('YJ', 'sshd', 'vistart-probe-agent-dev', '../vistart-probe-agent'):
            self.assertFalse(menu.managed(name))
        self.assertEqual(menu.safe_url('wss://[2001:db8::12]:8443/api/agent','wss'),
                         'wss://[2001:db8::12]:8443/api/agent')
        for bad in ('wss://host/api/agent?token=secret','wss://me:secret@host/api/agent',
                    'https://example.test/api/agent','wss://ex\x1b[31m/api/agent'):
            self.assertFalse(menu.safe_url(bad,'wss'))

    def test_menu_preserves_narrow_layout_and_honours_no_color(self):
        unit = 'vistart-probe-agent'
        item = dict(unit=unit, endpoint='wss://agent.example.test/api/agent',
                    site='https://example.test', node='test-node', status='上报正常', at='暂无')
        snapshot = {unit: item}
        for columns in (40, 79, 80, 120):
            with self.subTest(columns=columns):
                output = io.StringIO()
                with patch.object(menu.shutil, 'get_terminal_size', return_value=os.terminal_size((columns, 24))), \
                     patch.object(output, 'isatty', return_value=True), \
                     patch.dict(os.environ, {'TERM': 'xterm-256color', 'NO_COLOR': '1'}), \
                     redirect_stdout(output):
                    menu.show_menu(snapshot)
                screen = output.getvalue()
                self.assertNotIn('\x1b', screen)
                self.assertIn(item['endpoint'], screen)
                if columns < 80:
                    self.assertIn('1. wss://agent.example.test/api/agent  [上报正常]', screen)
                    self.assertIn('5 实时日志    0 退出', screen)
                else:
                    self.assertIn('1 个实例', screen)
                    self.assertIn('[5] 实时日志', screen)
                    self.assertIn('[4] 卸载全部实例', screen)

    @unittest.skipUnless(os.geteuid() == 0, 'replacement restores file ownership')
    def test_original_double_marker_and_mixed_authorized_keys(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home/'.ssh').mkdir()
            auth = home/'.ssh/authorized_keys'
            user = types.SimpleNamespace(pw_dir=temp, pw_uid=0, pw_gid=0)
            a, b = (base64.b64encode(x).decode() for x in (b'first-key', b'second-key'))
            original = f'{OPTIONS} ssh-ed25519 {a} vistart-probe-managed vistart-probe-managed\n'
            other = f'{OPTIONS} ssh-ed25519 {b} vistart-probe-managed\n'
            operator = f'ssh-ed25519 {a} operator\n'
            misleading = f'ssh-ed25519 {a} vistart-probe-managed\n'
            auth.write_text(original+other+operator+misleading)
            self.assertEqual(menu.edit_keys(user, inspect=True), {a.encode(), b.encode()})
            menu.edit_keys(user, {a.encode()})
            self.assertEqual(auth.read_text(), other+operator+misleading)
            self.assertEqual(auth.stat().st_mode & 0o777, 0o600)
            auth.unlink()
            auth.symlink_to(home/'other')
            with self.assertRaises(OSError):
                menu.edit_keys(user, {a.encode()})

    def test_legacy_ambiguous_keys_require_explicit_selection(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            (home/'.ssh').mkdir()
            (home/'.ssh/authorized_keys').touch()
            user = types.SimpleNamespace(pw_dir=temp, pw_name='legacy')
            keys = {base64.b64encode(b'one'), base64.b64encode(b'two')}
            with patch.object(menu, 'installed', return_value=[menu.BASE]), \
                 patch.object(menu.pwd, 'getpwall', return_value=[user]), \
                 patch.object(menu, 'edit_keys', return_value=keys), patch('builtins.input',return_value=''):
                self.assertEqual(menu.legacy_keys(menu.BASE), [])
