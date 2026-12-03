import hashlib
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class WrenChannel(unittest.TestCase):
    def test_installer_and_embedded_agent_verifier_match(self):
        installer = (ROOT / 'wren.sh').read_bytes()
        self.assertEqual(installer, (ROOT / 'install.sh').read_bytes())
        verifier = installer.split(b"<<'PYAGENTRELEASE'\n", 1)[1].split(b'\nPYAGENTRELEASE\n', 1)[0]
        self.assertEqual(verifier, (ROOT / 'ops/agent-release.py').read_bytes().rstrip())

    def test_repository_transition_is_pinned_in_operator_instructions(self):
        bridge = (ROOT / 'switch-to-wren.sh').read_bytes()
        self.assertIn(hashlib.sha256(bridge).hexdigest(),
                      (ROOT / 'docs/变更说明-0.11.21.md').read_text())
        self.assertIn((ROOT / 'source/controller-rust/assets/release-public.txt').read_bytes().strip(), bridge)

    def test_updater_accepts_only_new_github_release_path(self):
        spec = importlib.util.spec_from_file_location('channel_updater', ROOT / 'ops/update-panel.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        url = 'https://github.com/YJVIst/wren/releases/download/v0.11.21/panel-stable.json'
        self.assertTrue(module.allowed(url, '0.11.21'))
        for altered in (url.replace('/wren/', '/YJmonitor/'), url.replace('YJVIst', 'elsewhere'),
                        url.replace('v0.11.21', 'v0.11.20')):
            self.assertFalse(module.allowed(altered, '0.11.21'))

