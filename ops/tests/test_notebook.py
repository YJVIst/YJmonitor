"""Notebook HTTP persistence, encrypted backup migration and optional previous-version rollback."""
from contextlib import contextmanager
from http.cookiejar import CookieJar
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import unittest
from urllib.error import HTTPError
from urllib.request import build_opener, HTTPCookieProcessor, ProxyHandler, Request


class Controller:
    def __init__(self, state):
        self.state = state
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            self.address = "127.0.0.1:" + str(listener.getsockname()[1])
        self.origin = "http://" + self.address
        self.credentials = dict(username="notebook_admin", password=secrets.token_hex(16))
        self.reset_session()

    def reset_session(self):
        self.http = build_opener(ProxyHandler({}), HTTPCookieProcessor(CookieJar()))
        self.csrf = ""

    @contextmanager
    def run(self, binary):
        command = [binary, "-web", "-listen", self.address, "-origin", self.origin, "-state", self.state]
        auth = self.state / "auth.json"
        if not auth.exists():
            subprocess.run(command + ["--install"], check=True, stdout=subprocess.DEVNULL,
                           input=json.dumps(dict(name="Notebook test", **self.credentials)).encode())
            account = json.loads(auth.read_bytes())
            account["login_captcha_disabled"] = True
            auth.write_text(json.dumps(account))
        self.reset_session()
        with subprocess.Popen(command, stdout=subprocess.DEVNULL) as process:
            try:
                for _ in range(150):
                    try:
                        with socket.create_connection(("127.0.0.1", int(self.address.split(":")[1])), .3):
                            break
                    except OSError:
                        if process.poll() is not None:
                            raise RuntimeError("controller stopped")
                        time.sleep(.05)
                yield self
            finally:
                process.terminate()
                process.wait(timeout=8)

    def api(self, path, data=None, csrf=None):
        headers = {"Origin": self.origin, "Content-Type": "application/json",
                   "X-CSRF-Token": self.csrf if csrf is None else csrf}
        request = Request(self.origin + path, headers=headers,
                          data=json.dumps(data).encode() if data is not None else None)
        with self.http.open(request, timeout=20) as response:
            return json.load(response)

    def login(self):
        self.reset_session()
        self.csrf = self.api("/api/session")["csrf"]
        self.csrf = self.api("/api/login", self.credentials)["csrf"]

    def notes(self):
        return self.api("/api/admin/notes")["notes"]

    def change(self, id_, action, revision=None, **values):
        payload = dict(action=action, revision=revision, mutation=secrets.token_hex(16), **values)
        return self.api("/api/admin/notes/" + id_, payload)["note"]

    def backup(self, passphrase):
        return self.api("/api/admin/ops/backup/create", dict(passphrase=passphrase))["backup"]

    def restore(self, backup, passphrase, credentials):
        self.api("/api/admin/ops/restore", dict(backup=backup, passphrase=passphrase, confirm=True))
        self.credentials = credentials
        self.login()


@unittest.skipUnless(os.getenv("YJ_TEST_CONTROLLER_BINARY"), "requires a built controller")
class Notebook(unittest.TestCase):
    def test_expiry_and_failed_writes(self):
        current = os.environ["YJ_TEST_CONTROLLER_BINARY"]
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            host = Controller(state)
            id_ = secrets.token_hex(16)
            stored = state / "notebook.json"
            with host.run(current):
                host.login()
                note = host.change(id_, "save", title="keep", body="original", pinned=False)
                with self.assertRaises(HTTPError) as too_large:
                    host.change(id_, "save", note["revision"], title="keep", body="x" * 65537, pinned=False)
                self.assertEqual(too_large.exception.code, 400)
                private = stored.read_bytes()
                stored.rename(state / "original.json")
                stored.mkdir()
                with self.assertRaises(HTTPError) as failed:
                    host.change(id_, "save", note["revision"], title="discard", body="uncommitted", pinned=False)
                self.assertEqual(failed.exception.code, 500)
                self.assertEqual(host.notes(), [note])
                stored.rmdir()
                (state / "original.json").rename(stored)
                self.assertEqual(private, stored.read_bytes())
                host.change(id_, "trash", note["revision"])
            expired = json.loads(stored.read_bytes())
            expired[id_]["deleted"] = int(time.time()) - 31 * 86400
            stored.write_text(json.dumps(expired))
            with host.run(current):
                host.login()
                self.assertEqual(host.notes(), [])
                deadline = time.monotonic() + 8
                while json.loads(stored.read_bytes()) and time.monotonic() < deadline:
                    time.sleep(.1)
                self.assertEqual(json.loads(stored.read_bytes()), {})

    def test_permissions_retries_and_migration(self):
        current = os.environ["YJ_TEST_CONTROLLER_BINARY"]
        previous = os.getenv("WREN_TEST_PREVIOUS_CONTROLLER")
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            src, dst = Controller(Path(a)), Controller(Path(b))
            note_id, bin_id = secrets.token_hex(16), secrets.token_hex(16)
            passphrase = secrets.token_hex(16)
            body = "  line one\n\t<literal> & 中文\n"
            with src.run(current):
                with self.assertRaises(HTTPError) as denied:
                    src.notes()
                self.assertEqual(denied.exception.code, 401)
                src.login()
                payload = dict(action="save", title="private title", body=body, pinned=True,
                               revision=None, mutation=secrets.token_hex(16))
                path = "/api/admin/notes/" + note_id
                with self.assertRaises(HTTPError) as denied:
                    src.api(path, payload, csrf="invalid")
                self.assertEqual(denied.exception.code, 403)
                first = src.api(path, payload)
                self.assertEqual(first, src.api(path, payload))
                with self.assertRaises(HTTPError) as conflict:
                    src.change(note_id, "save", title="stale", body="", pinned=False)
                self.assertEqual(conflict.exception.code, 409)
                other = src.change(bin_id, "save", title="trash", body=body, pinned=False)
                src.change(bin_id, "trash", other["revision"])
                encrypted = (src.state / "notebook.json").read_bytes()
                self.assertNotIn(b"private title", encrypted)
                self.assertNotIn(b"line one", encrypted)
                self.assertEqual((src.state / "notebook.json").stat().st_mode & 0o777, 0o600)
                for endpoint in ("/api/public/nodes", "/api/admin/audit"):
                    response = json.dumps(src.api(endpoint))
                    self.assertNotIn("private title", response)
                    self.assertNotIn("line one", response)
                expected = sorted(src.notes(), key=lambda n:n["id"])
                backup = src.backup(passphrase)
            if previous:
                with src.run(previous):
                    src.login()
                    old_backup = src.backup(passphrase)
                with src.run(current):
                    src.login()
                    self.assertEqual(expected, sorted(src.notes(), key=lambda n:n["id"]))
            with dst.run(current):
                dst.login()
                dst.restore(backup, passphrase, src.credentials)
                self.assertEqual(expected, sorted(dst.notes(), key=lambda n:n["id"]))
                self.assertNotEqual(encrypted, (dst.state / "notebook.json").read_bytes())
                if previous:
                    dst.restore(old_backup, passphrase, src.credentials)
                    self.assertEqual(expected, sorted(dst.notes(), key=lambda n:n["id"]))
                removed = next(n for n in dst.notes() if n["deleted"])
                restored = dst.change(bin_id, "restore", removed["revision"])
                self.assertIsNone(restored["deleted"])
                trashed = dst.change(bin_id, "trash", restored["revision"])
                self.assertIsNone(dst.change(bin_id, "purge", trashed["revision"]))
                fresh = dst.change(note_id, "save", first["note"]["revision"], title="edited", body=body, pinned=False)
                self.assertEqual(fresh["body"], body)
            with dst.run(current):
                dst.login()
                self.assertEqual([fresh], dst.notes())
