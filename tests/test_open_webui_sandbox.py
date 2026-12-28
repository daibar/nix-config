"""Open WebUI's sandbox: the page is reachable from outside, Ollama from inside, and nothing else.

Runs a real bubblewrap sandbox with a tiny stand-in app (needs /usr/bin/bwrap; skipped without it).
Run with a Python from the Nix store (the sandbox shows only /nix/store):
  nix shell nixpkgs#python3 -c python3 -m unittest tests/test_open_webui_sandbox.py
"""
import http.server
import importlib.util
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent.parent / "home-manager" / "open-webui" / "sandbox.py"
spec = importlib.util.spec_from_file_location("owui_sandbox", HERE)
sandbox = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sandbox)

# The stand-in app: serves one page that reports what it can see from inside.
APP = textwrap.dedent('''
    import http.server, json, os, socket, urllib.request
    def check():
        out = {}
        try:
            out["ollama"] = urllib.request.urlopen("http://127.0.0.1:11434/", timeout=5).read().decode()
        except Exception as e:
            out["ollama"] = "error " + type(e).__name__
        try:
            socket.create_connection(("1.1.1.1", 443), 3).close(); out["internet"] = "open"
        except OSError:
            out["internet"] = "blocked"
        out["home"] = os.path.exists(os.environ["REAL_HOME"] + "/.ssh") or os.path.exists(os.environ["REAL_HOME"] + "/.config")
        out["env"] = sorted(os.environ)
        out["secret_key"] = bool(os.environ.get("WEBUI_SECRET_KEY"))
        out["from_file"] = os.environ.get("FROM_FILE")
        try:
            p = socket.create_connection(("127.0.0.1", 3128), 5)
            p.sendall(b"CONNECT blocked.example:443 HTTP/1.1\\r\\n\\r\\n")
            out["proxy_blocked"] = p.recv(100).decode().split("\\r\\n")[0]
        except OSError as e:
            out["proxy_blocked"] = "error " + type(e).__name__
        return out
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(check()).encode()
            self.send_response(200); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), H).serve_forever()
''')


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(os.path.exists("/usr/bin/bwrap"), "needs bubblewrap")
class SandboxTest(unittest.TestCase):
    def test_links(self):
        # A fake Ollama on a spare port: the sandbox's Ollama address is pointed at it for the test.
        class Fake(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200); self.end_headers(); self.wfile.write(b"fake ollama")
            def log_message(self, *a): pass
        fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        threading.Thread(target=fake.serve_forever, daemon=True).start()

        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            app = tmp / "app.py"
            app.write_text(APP)
            # The test's own copy of the script points Ollama at the fake; the inside address stays 11434.
            script = tmp / "sandbox.py"
            source = HERE.read_text()
            script.write_text(source.replace(
                'OLLAMA = ("127.0.0.1", 11434)',
                f'OLLAMA = ("127.0.0.1", 11434)\nOUTSIDE_OLLAMA = ("127.0.0.1", {fake.server_port})').replace(
                'lambda: socket.create_connection(OLLAMA, 10)', 'lambda: socket.create_connection(OUTSIDE_OLLAMA, 10)'))
            os.chmod(app, 0o644)
            port = free_port()
            env = {"PATH": "/usr/bin:/bin", "REAL_HOME": str(pathlib.Path.home()), "SANDBOX_KEEP": "REAL_HOME",
                   "SECRET_NOT_PASSED": "x"}
            # The app file must be visible inside: put it in the state folder's home.
            state = tmp / "state"
            (state / "home").mkdir(parents=True, mode=0o700)
            (state / "home" / "app.py").write_text(APP)
            env_file = tmp / "settings.env"
            env_file.write_text("# local settings\nFROM_FILE=hello\n")
            os.chmod(env_file, 0o600)
            proc = subprocess.Popen([sys.executable, "-I", str(script), "--python", sys.executable, "--state", str(state),
                                     "--port", str(port), "--allow-host", "allowed.example", "--env-file", str(env_file),
                                     "--", sys.executable, "-I", str(state / "home" / "app.py")], env=env)
            try:
                body = None
                for _ in range(50):
                    try:
                        body = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read()
                        break
                    except OSError:
                        time.sleep(0.2)
                self.assertIsNotNone(body, "page never answered")
                import json
                seen = json.loads(body)
                self.assertEqual(seen["ollama"], "fake ollama")
                self.assertEqual(seen["internet"], "blocked")
                self.assertFalse(seen["home"])
                self.assertTrue(seen["secret_key"])
                self.assertEqual(seen["from_file"], "hello")
                self.assertEqual(seen["proxy_blocked"], "HTTP/1.1 403 Forbidden")
                # No setting values on any command line.
                key = (state / "secret_key").read_text().strip()
                for pid in filter(str.isdigit, os.listdir("/proc")):
                    try:
                        self.assertNotIn(key, pathlib.Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace"))
                    except OSError:
                        pass
                self.assertNotIn("SECRET_NOT_PASSED", seen["env"])
                self.assertNotIn("PATH", seen["env"])
                self.assertEqual(oct((state / "secret_key").stat().st_mode & 0o777), "0o600")
            finally:
                proc.terminate()
                proc.wait(10)
                fake.shutdown()

    def test_command_hides_home(self):
        c = sandbox.command("/py", pathlib.Path("/s"), ["app"], 5)
        self.assertIn("--unshare-all", c)
        self.assertNotIn(str(pathlib.Path.home()), c)
        self.assertNotIn("/usr", [c[i + 1] for i, x in enumerate(c) if x in ("--bind", "--ro-bind")])


class PartsTest(unittest.TestCase):
    def test_proxy_allows_only_listed_hosts(self):
        made = []

        def fake_connect(addr, timeout):
            made.append(addr)
            a, b = socket.socketpair()
            b.close()
            return a
        handle = sandbox.proxy(["Accounts.Google.com"], fake_connect)
        for target, expect in (("accounts.google.com:443", b"200"), ("evil.example:443", b"403"),
                               ("accounts.google.com:80", b"403")):
            a, b = socket.socketpair()
            a.sendall(f"CONNECT {target} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
            threading.Thread(target=handle, args=(b,), daemon=True).start()
            self.assertIn(expect, a.recv(100))
            a.close()
        self.assertEqual(made, [("accounts.google.com", 443)])

    def test_env_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            f = pathlib.Path(tmp) / "s.env"
            f.write_text("A=1\n# note\n\nB = bws:name.one\n")
            os.chmod(f, 0o644)
            with self.assertRaises(ValueError):
                sandbox.read_env_file(f, lambda n: "x")
            os.chmod(f, 0o600)
            self.assertEqual(sandbox.read_env_file(f, lambda n: n.upper()), {"A": "1", "B": "NAME.ONE"})
            with self.assertRaises(ValueError):
                sandbox.read_env_file(f, None)


if __name__ == "__main__":
    unittest.main()
