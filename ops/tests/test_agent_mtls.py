import hashlib
import json
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest


class AgentMtlsPolicy(unittest.TestCase):
    def test_lifecycle_and_private_output(self):
        tool = Path(__file__).resolve().parents[1] / "agent-mtls.py"
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            policy = root / "policy.json"
            def run(*args, success=True):
                result = subprocess.run(["python3", str(tool), str(policy), *map(str, args)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode == 0, success)
                self.assertEqual(result.stdout, "")
            run("init", "nginx")
            before = json.loads(policy.read_text())
            run("init", "nginx", success=False)
            self.assertEqual(before, json.loads(policy.read_text()))
            include = root / "headers.conf"
            run("nginx-headers", include)
            self.assertEqual(stat.S_IMODE(include.stat().st_mode), 0o600)
            self.assertIn(before["proxy_secret"], include.read_text())
            self.assertIn("$ssl_client_verify", include.read_text())
            leaf = root / "leaf.pem"
            run("bind", "test-node", leaf, success=False)
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt",
                            "ec_paramgen_curve:P-256", "-nodes", "-days", "1", "-subj", "/CN=test-node",
                            "-keyout", str(root / "key"), "-out", str(leaf)],
                           check=True, capture_output=True)
            der = subprocess.check_output(["openssl", "x509", "-in", str(leaf), "-outform", "DER"])
            run("bind", "test-node", leaf)
            run("bind", "other-node", leaf, success=False)
            binding = json.loads(policy.read_text())["nodes"]
            self.assertEqual(binding, {"test-node": [hashlib.sha256(der).hexdigest()]})
            run("revoke", "test-node")
            run("require-all")
            final = json.loads(policy.read_text())
            self.assertEqual(final["nodes"], {"test-node": []})
            self.assertTrue(final["require_all"])
            self.assertEqual(stat.S_IMODE(policy.stat().st_mode), 0o600)
