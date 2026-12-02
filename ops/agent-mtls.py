#!/usr/bin/env python3
"""Manage node bindings for the Agent WSS TLS terminator."""
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile


def write_private(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".agent-mtls-")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
    finally:
        Path(name).unlink(missing_ok=True)


def leaf_digest(path):
    # A chain PEM is allowed; the first certificate is the leaf offered by TLS.
    der = subprocess.check_output(["openssl", "x509", "-in", str(path), "-outform", "DER"])
    return hashlib.sha256(der).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init")
    init.add_argument("ingress", choices=["nginx", "cloudflare"])
    bind = commands.add_parser("bind", help="replace pins, or supply both certificates during rotation")
    bind.add_argument("node")
    bind.add_argument("certificate", type=Path, nargs="+")
    commands.add_parser("revoke").add_argument("node")
    commands.add_parser("require-all", help="deny unbound nodes too")
    commands.add_parser("nginx-headers").add_argument("output", type=Path)
    args = parser.parse_args()
    path = args.policy.absolute()
    os.umask(0o077)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == "init":
            if path.exists():
                parser.error("policy already exists")
            policy = dict(ingress=args.ingress, proxy_secret=secrets.token_hex(32), require_all=False, nodes={})
        else:
            if path.stat().st_mode & 0o027:
                parser.error("policy file permissions must be private")
            policy = json.loads(path.read_text())
        if args.action in ("bind", "revoke"):
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,64}", args.node):
                parser.error("invalid node ID")
            pins = [leaf_digest(cert) for cert in args.certificate] if args.action == "bind" else []
            if len(pins) > 2 or len(set(pins)) != len(pins):
                parser.error("supply at most two distinct leaves")
            if any(set(pins).intersection(other) for node, other in policy["nodes"].items() if node != args.node):
                parser.error("certificate already bound to another node")
            policy["nodes"][args.node] = pins
        elif args.action == "require-all":
            policy["require_all"] = True
        elif args.action == "nginx-headers":
            if policy["ingress"] != "nginx" or not re.fullmatch("[0-9a-f]{64}", policy["proxy_secret"]):
                parser.error("requires a valid direct Nginx policy")
            if args.output.resolve() == path.resolve():
                parser.error("use a separate nginx include file")
            write_private(args.output, f'proxy_set_header X-YJ-Cert-Proxy "{policy["proxy_secret"]}";\n'
                          'proxy_set_header X-YJ-Cert-Verified $ssl_client_verify;\n'
                          'proxy_set_header X-YJ-Cert-Identity $ssl_client_escaped_cert;\n')
            return
        write_private(path, json.dumps(policy, indent=2) + "\n")


if __name__ == "__main__":
    main()
