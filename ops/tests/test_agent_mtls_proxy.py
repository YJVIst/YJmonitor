"""Loopback TLS handshakes through Nginx and the actual controller with disposable credentials."""
import base64
from contextlib import ExitStack
import hashlib
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unittest


def unused_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def serve(stack, command, port, env=None):
    proc = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    def stop():
        proc.terminate()
        proc.wait(timeout=10)
    stack.callback(stop)
    deadline = time.monotonic() + 10
    while proc.poll() is None and time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("loopback fixture failed to start")


@unittest.skipUnless(os.getenv("YJ_TEST_CONTROLLER_BINARY") and shutil.which("nginx"), "requires controller and Nginx")
class AgentMtlsProxy(unittest.TestCase):
    def test_bound_node_upgrade(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            root = Path(td)
            def openssl(*args):
                subprocess.run(["openssl", *args], check=True, cwd=root, capture_output=True)
            def key(name):
                return ["-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                        "-subj", "/CN=" + name, "-keyout", name + ".key"]
            openssl("req", "-x509", *key("ca"), "-days", "1", "-addext",
                    "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", "ca.pem")
            for leaf in ("server", "bound-client", "other-client"):
                openssl("req", "-new", *key(leaf), "-out", leaf + ".csr")
                (root / "extensions").write_text("basicConstraints=CA:FALSE\n" + (
                    "extendedKeyUsage=serverAuth\nsubjectAltName=IP:127.0.0.1\n" if leaf == "server"
                    else "extendedKeyUsage=clientAuth\n"))
                openssl("x509", "-req", "-in", leaf + ".csr", "-CA", "ca.pem", "-CAkey", "ca.key",
                        "-extfile", "extensions", "-days", "1", "-out", leaf + ".pem")
            policy = root / "policy.json"
            tool = Path(__file__).resolve().parents[1] / "agent-mtls.py"
            for args in [("init", "nginx"), ("bind", "fixture-node", root / "bound-client.pem"),
                         ("nginx-headers", root / "headers.conf"), ("require-all",)]:
                subprocess.run(["python3", tool, policy, *args], check=True, capture_output=True)
            state = root / "state"
            port = unused_port()
            address = f"127.0.0.1:{port}"
            cmd = [os.environ["YJ_TEST_CONTROLLER_BINARY"], "-web", "-state", str(state),
                   "-listen", address, "-origin", "https://localhost"]
            subprocess.run(cmd + ["-init"], check=True, capture_output=True)
            token = os.urandom(32).hex()
            (state / "app.key").write_bytes(os.urandom(32))
            nodes = state / "nodes.json"
            data = json.loads(nodes.read_bytes())
            data["nodes"] = [{"visible": True, "public": {"id": "fixture-node"}}]
            data["secrets"] = {"fixture-node": {"token_hash": hashlib.sha256(token.encode()).hexdigest()}}
            nodes.write_text(json.dumps(data))
            serve(stack, cmd, port, {**os.environ, "YJ_AGENT_MTLS_POLICY": str(policy)})
            front = unused_port()
            config = root / "nginx.conf"
            config.write_text(f"""
                pid {root}/nginx.pid;
                error_log {root}/error.log;
                events {{}}
                http {{
                    access_log off;
                    client_body_temp_path {root}/body;
                    proxy_temp_path {root}/proxy;
                    fastcgi_temp_path {root}/fastcgi;
                    uwsgi_temp_path {root}/uwsgi;
                    scgi_temp_path {root}/scgi;
                    server {{
                        listen 127.0.0.1:{front} ssl;
                        ssl_certificate {root}/server.pem;
                        ssl_certificate_key {root}/server.key;
                        ssl_client_certificate {root}/ca.pem;
                        ssl_verify_client optional;
                        location = /api/agent {{
                            include {root}/headers.conf;
                            proxy_pass http://{address};
                            proxy_http_version 1.1;
                            proxy_set_header Upgrade $http_upgrade;
                            proxy_set_header Connection upgrade;
                        }}
                    }}
                }}
            """)
            serve(stack, ["nginx", "-p", td, "-c", str(config), "-g", "daemon off;"], front)
            for leaf, status in [(None, 403), ("other-client", 403), ("bound-client", 101)]:
                with self.subTest(leaf=leaf):
                    tls = ssl.create_default_context(cafile=str(root / "ca.pem"))
                    if leaf:
                        tls.load_cert_chain(root / (leaf + ".pem"), root / (leaf + ".key"))
                    con = http.client.HTTPSConnection("127.0.0.1", front, context=tls, timeout=4)
                    try:
                        con.request("GET", "/api/agent", headers={
                            "Authorization": "Bearer " + token, "X-Probe-Node": "fixture-node",
                            "Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13",
                            "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
                        })
                        reply = con.getresponse()
                        self.assertEqual(reply.status, status)
                        self.assertEqual(reply.getheader("X-YJ-Mtls"), "verified" if status == 101 else None)
                        reply.close()
                    finally:
                        con.close()
