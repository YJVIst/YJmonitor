"""Exercise the real Agent's WSS handshake against a loopback mTLS endpoint."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import tempfile
import unittest


@unittest.skipUnless(os.environ.get('WREN_TEST_AGENT_BINARY') and shutil.which('openssl'),
                     'requires a built Wren Agent and OpenSSL')
class AgentKeyExchange(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix='wren-tls-')
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        def openssl(*args):
            subprocess.run(['openssl', *args], cwd=cls.root, capture_output=True, check=True)
        openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                '-days', '1', '-subj', '/CN=Wren Test CA', '-addext', 'basicConstraints=critical,CA:TRUE',
                '-keyout', 'ca.key', '-out', 'ca.pem')
        for role in ('server', 'client'):
            openssl('req', '-new', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:P-256', '-nodes',
                    '-subj', '/CN='+role, '-keyout', role+'.key', '-out', role+'.csr')
            (cls.root/'extensions').write_text('extendedKeyUsage='+role+'Auth\nsubjectAltName=IP:127.0.0.1\n')
            openssl('x509', '-req', '-in', role+'.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key',
                    '-set_serial', '1' if role=='server' else '2', '-days', '1',
                    '-extfile', 'extensions', '-out', role+'.pem')
        (cls.root/'client.key').chmod(0o600)

    def handshake(self, version=ssl.TLSVersion.TLSv1_3, classical=False, certificate=True, binary=None, host="127.0.0.1", required=True):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = context.maximum_version = version
        if classical:
            context.set_ecdh_curve('prime256v1' if version == ssl.TLSVersion.TLSv1_2 else 'X25519')
        context.load_cert_chain(self.root/'server.pem', self.root/'server.key')
        context.load_verify_locations(self.root/'ca.pem')
        context.verify_mode = ssl.CERT_REQUIRED if required else ssl.CERT_OPTIONAL
        env = {**os.environ, 'SSL_CERT_FILE': str(self.root/'ca.pem')}
        env.pop('YJ_AGENT_MTLS_IDENTITY', None)
        if certificate:
            env['YJ_AGENT_MTLS_IDENTITY'] = str(self.root)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(10)
            path = self.root/'agent.json'
            path.write_text(json.dumps(dict(node_id='local-fixture', token='a'*64, ssh_port=22,
                             controller_url=f'wss://{host}:{listener.getsockname()[1]}/api/agent')))
            agent = subprocess.Popen([binary or os.environ['WREN_TEST_AGENT_BINARY'], '-config', path],
                                    env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            try:
                raw, _ = listener.accept()
                with raw:
                    raw.settimeout(8)
                    if version == ssl.TLSVersion.TLSv1_2:
                        with self.assertRaises(ssl.SSLError) as rejected:
                            context.wrap_socket(raw, server_side=True)
                        self.assertEqual(rejected.exception.reason, "UNSUPPORTED_PROTOCOL")
                        return
                    if (required and not certificate) or host != "127.0.0.1":
                        with self.assertRaises(ssl.SSLError) as rejected:
                            context.wrap_socket(raw, server_side=True)
                        if not certificate:
                            self.assertEqual(rejected.exception.reason, 'PEER_DID_NOT_RETURN_A_CERTIFICATE')
                        else:
                            self.assertIn(rejected.exception.reason, ('SSLV3_ALERT_BAD_CERTIFICATE', 'SSLV3_ALERT_CERTIFICATE_UNKNOWN'))
                        return
                    with context.wrap_socket(raw, server_side=True) as tls:
                        self.assertEqual(bool(tls.getpeercert()), certificate)
                        self.assertEqual(tls.version(), 'TLSv1.3')
                        with tls.makefile('rb') as request:
                            self.assertEqual(request.readline(), b'GET /api/agent HTTP/1.1\r\n')
                            headers = {}
                            for line in request:
                                if line == b'\r\n':
                                    break
                                name, value = line.split(b':', 1)
                                headers[name.lower()] = value.strip()
                        self.assertEqual(headers.get(b'x-yj-require-mtls'), b'1' if certificate else None)
                        accept = base64.b64encode(hashlib.sha1(headers[b'sec-websocket-key'] +
                                                         b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
                        confirmation = b'X-YJ-Mtls: verified\r\n' if certificate else b''
                        tls.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                                    b'Connection: Upgrade\r\nSec-WebSocket-Accept: '+accept+
                                    b'\r\n'+confirmation+b'\r\n\x89\x04wren')
                        self.assertTrue(tls.recv(2))  # First application frame follows the verified upgrade.
            finally:
                agent.kill()
                _, log = agent.communicate(timeout=5)
        self.assertIn('connected with verified client certificate' if certificate else 'control channel connected;', log)
        return log

    @unittest.skipUnless(ssl.OPENSSL_VERSION_INFO >= (3, 5), 'hybrid server requires OpenSSL 3.5+')
    def test_hybrid_preferred(self):
        self.assertIn('protocol=TLSv1_3 group=X25519MLKEM768', self.handshake())

    @unittest.skipUnless(ssl.OPENSSL_VERSION_INFO >= (3, 5), 'hybrid server requires OpenSSL 3.5+')
    def test_hybrid_on_optional_endpoint_without_identity(self):
        self.assertIn('protocol=TLSv1_3 group=X25519MLKEM768', self.handshake(certificate=False, required=False))

    def test_classical_tls13(self):
        self.assertIn('protocol=TLSv1_3 group=X25519', self.handshake(classical=True))

    def test_tls12_rejected_with_and_without_client_identity(self):
        for identity in (True, False):
            with self.subTest(identity=identity):
                self.handshake(ssl.TLSVersion.TLSv1_2, certificate=identity, required=False)

    def test_server_hostname_required(self):
        self.handshake(host="localhost")

    def test_client_certificate_required(self):
        self.handshake(certificate=False)

    @unittest.skipUnless(os.environ.get('WREN_TEST_PREVIOUS_AGENT'), 'requires previous release Agent')
    def test_previous_agent(self):
        self.handshake(binary=os.environ['WREN_TEST_PREVIOUS_AGENT'])
