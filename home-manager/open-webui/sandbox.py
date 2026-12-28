"""Run Open WebUI in a bubblewrap sandbox with no network of its own.

Open WebUI is the chat page for the local Ollama models. Inside the sandbox it sees only the Nix store, its own
state folder and an empty /tmp: no home folder, so no keys or tokens. Its network namespace has only loopback, so
it can't reach the internet. Two links are made from outside:

- inside 127.0.0.1:11434 -> Ollama on this PC (127.0.0.1:11434), and nothing else;
- this PC's 127.0.0.1:PORT -> the page inside. Windows passes localhost to WSL, and Tailscale on Windows
  serves that port to the owner's own devices only (`tailscale serve`, tailnet only).

Usage: sandbox.py --python PY --state DIR --port PORT -- COMMAND...
Environment variables named in SANDBOX_KEEP (space-separated) are passed in; everything else is cleared.
"""
import os
import pathlib
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time

OLLAMA = ("127.0.0.1", 11434)
INSIDE = "/run/sandbox.py"
ETC = ("/etc/localtime", "/etc/passwd", "/etc/group", "/etc/hosts", "/etc/nsswitch.conf")


def pump(a, b):
    with a, b:
        while ready := select.select([a, b], [], [])[0]:
            for s in ready:
                try:
                    data = s.recv(65536)
                    if not data:
                        return
                    (b if s is a else a).sendall(data)
                except OSError:
                    return


def serve(listener, connect):
    """Accept forever; join each connection to a new one made by connect()."""
    def one(conn):
        try:
            other = connect()
        except OSError:
            return conn.close()
        pump(conn, other)

    def loop():
        while True:
            threading.Thread(target=one, args=(listener.accept()[0],), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


def unix_listener(path):
    path = pathlib.Path(path)
    path.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(path))
    os.chmod(path, 0o600)
    s.listen(64)
    return s


def unix_client(path):
    s = socket.socket(socket.AF_UNIX)
    s.connect(str(path))
    return s


def secret_key(state):
    """Open WebUI signs its logins with this; made once, readable only by this user."""
    path = state / "secret_key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(48))
    return path.read_text().strip()


def command(python, state, env, cmd):
    """The bwrap command line."""
    run = state / "run"
    c = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
         "--ro-bind", "/nix/store", "/nix/store", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run"]
    for path in ETC:
        c += ["--ro-bind-try", path, path]
    c += ["--bind", str(state / "data"), str(state / "data"), "--bind", str(state / "home"), str(state / "home"),
          "--bind", str(run), str(run), "--ro-bind", os.path.abspath(__file__), INSIDE]
    for k, v in env.items():
        c += ["--setenv", k, v]
    return c + ["--chdir", str(state / "home"), "--", python, "-I", INSIDE, "--inside", str(run), *cmd]


def inside(run, cmd):
    run = pathlib.Path(run)
    serve(socket.create_server(OLLAMA), lambda: unix_client(run / "ollama.sock"))
    port = int(os.environ["PORT"])
    serve(unix_listener(run / "web.sock"), lambda: socket.create_connection(("127.0.0.1", port), 10))
    child = subprocess.Popen(cmd)
    signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    return child.wait()


def main(argv):
    if argv[0] == "--inside":
        return inside(argv[1], argv[2:])
    opts, cmd = argv[:argv.index("--")], argv[argv.index("--") + 1:]
    opts = dict(zip(opts[::2], opts[1::2]))
    state, port = pathlib.Path(opts["--state"]), int(opts["--port"])
    for d in (state, state / "data", state / "home", state / "run"):
        d.mkdir(mode=0o700, exist_ok=True)
    keep = os.environ.get("SANDBOX_KEEP", "").split()
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env |= {"HOME": str(state / "home"), "DATA_DIR": str(state / "data"), "PORT": str(port), "HOST": "127.0.0.1",
            "TMPDIR": "/tmp", "WEBUI_SECRET_KEY": secret_key(state), "OLLAMA_BASE_URL": "http://127.0.0.1:11434"}

    serve(unix_listener(state / "run" / "ollama.sock"), lambda: socket.create_connection(OLLAMA, 10))
    page = socket.create_server(("127.0.0.1", port))
    serve(page, lambda: unix_client(state / "run" / "web.sock"))

    child = subprocess.Popen(command(opts["--python"], state, env, cmd))
    signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    code = child.wait()
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
