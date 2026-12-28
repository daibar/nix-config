"""Run Open WebUI in a bubblewrap sandbox with no network of its own.

Open WebUI is the chat page for the local Ollama models. Inside the sandbox it sees only the Nix store, its own
state folder and an empty /tmp: no home folder, so no keys or tokens. Its network namespace has only loopback, so
it can't reach the internet. Links are made from outside:

- inside 127.0.0.1:11434 -> Ollama on this PC (127.0.0.1:11434), and nothing else;
- this PC's 127.0.0.1:PORT -> the page inside. Windows passes localhost to WSL, and Tailscale on Windows
  serves that port to the owner's own devices only (`tailscale serve`, tailnet only);
- only with --allow-host: inside 127.0.0.1:3128 -> a proxy that opens HTTPS (port 443) to the listed hosts and
  refuses everything else. Used for Google sign-in, which the server must check with Google.

Usage: sandbox.py --python PY --state DIR --port PORT [--allow-host HOST]... [--env-file FILE] -- COMMAND...

Environment variables named in SANDBOX_KEEP (space-separated) are passed in; everything else is cleared.
--env-file adds KEY=VALUE lines from a private local file, if it exists (machine-specific settings kept out of the repo). A value
written as bws:NAME is read from Bitwarden Secrets Manager at start (token in BWS_TOKEN_FILE) and kept in memory.
Settings go in through a pipe, never the command line, so they don't show in the process list.
"""
import json
import os
import pathlib
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading

OLLAMA = ("127.0.0.1", 11434)
PROXY_PORT = 3128
INSIDE = "/run/sandbox.py"
SETTINGS = "/run/settings.json"
ETC = ("/etc/localtime", "/etc/passwd", "/etc/group", "/etc/hosts", "/etc/nsswitch.conf", "/etc/ssl")
CA = "/etc/ssl/certs/ca-certificates.crt"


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


def serve(listener, handle):
    """Accept forever; each connection goes to handle(conn) on its own thread."""
    def one(conn):
        try:
            handle(conn)
        except (OSError, ValueError, IndexError):
            conn.close()

    def loop():
        while True:
            threading.Thread(target=one, args=(listener.accept()[0],), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


def joiner(connect):
    """A handler that joins each connection to a new one made by connect()."""
    def handle(conn):
        try:
            other = connect()
        except OSError:
            return conn.close()
        pump(conn, other)
    return handle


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


def proxy(hosts, connect=socket.create_connection):
    """Outside the sandbox: allow CONNECT to the listed hosts on 443, refuse everything else."""
    hosts = {h.lower() for h in hosts}

    def handle(conn):
        conn.settimeout(20)
        head = b""
        while not head.endswith(b"\r\n\r\n"):  # byte by byte, so nothing after the header is swallowed
            byte = conn.recv(1)
            if not byte or len(head) > 8192:
                raise ValueError
            head += byte
        method, target = head.decode("latin-1").split()[:2]
        host, _, port = target.rpartition(":")
        if method != "CONNECT" or port != "443" or host.lower() not in hosts:
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            return conn.close()
        server = connect((host, 443), 20)
        conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
        conn.settimeout(None), server.settimeout(None)
        pump(conn, server)
    return handle


def secret_key(state):
    """Open WebUI signs its logins with this; made once, readable only by this user."""
    path = state / "secret_key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(48))
    return path.read_text().strip()


def read_env_file(path, bws=None):
    """KEY=VALUE lines; # comments and blank lines skipped. bws:NAME values come from bws(NAME)."""
    path = pathlib.Path(path)
    if path.stat().st_mode & 0o077:
        raise ValueError(f"{path} must be private (chmod 600)")
    out = {}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if value.startswith("bws:"):
            if bws is None:
                raise ValueError(f"{key} needs Bitwarden, but BWS_TOKEN_FILE isn't set")
            value = bws(value[4:])
        out[key] = value
    return out


def bitwarden(token_file):
    """A lookup for secret values by name; one bws call, the token never on a command line."""
    cache = {}

    def lookup(name):
        if not cache:
            env = dict(os.environ, BWS_ACCESS_TOKEN=pathlib.Path(token_file).read_text().strip())
            listed = json.loads(subprocess.run(["bws", "secret", "list", "-o", "json"], env=env, check=True,
                                               capture_output=True, text=True).stdout)
            cache.update({s["key"]: s["value"] for s in listed})
        if name not in cache:
            raise ValueError(f"no secret named {name}")
        return cache[name]
    return lookup


def command(python, state, cmd, settings_fd):
    """The bwrap command line. No setting values in it: they arrive through settings_fd."""
    run = state / "run"
    c = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
         "--ro-bind", "/nix/store", "/nix/store", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run"]
    for path in ETC:
        c += ["--ro-bind-try", path, path]
    c += ["--bind", str(state / "data"), str(state / "data"), "--bind", str(state / "home"), str(state / "home"),
          "--bind", str(run), str(run), "--ro-bind", os.path.abspath(__file__), INSIDE,
          "--file", str(settings_fd), SETTINGS]
    return c + ["--chdir", str(state / "home"), "--", python, "-I", INSIDE, "--inside", str(run), *cmd]


def inside(run, cmd):
    run = pathlib.Path(run)
    settings = json.loads(pathlib.Path(SETTINGS).read_text())
    serve(socket.create_server(OLLAMA), joiner(lambda: unix_client(run / "ollama.sock")))
    if (run / "proxy.sock").exists():
        serve(socket.create_server(("127.0.0.1", PROXY_PORT)), joiner(lambda: unix_client(run / "proxy.sock")))
    port = int(settings["PORT"])
    serve(unix_listener(run / "web.sock"), joiner(lambda: socket.create_connection(("127.0.0.1", port), 10)))
    child = subprocess.Popen(cmd, env=settings)
    signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    return child.wait()


def main(argv):
    if argv[0] == "--inside":
        return inside(argv[1], argv[2:])
    split = argv.index("--")
    opts, cmd = argv[:split], argv[split + 1:]
    hosts = [v for k, v in zip(opts[::2], opts[1::2]) if k == "--allow-host"]
    opts = dict(zip(opts[::2], opts[1::2]))
    state, port = pathlib.Path(opts["--state"]), int(opts["--port"])
    for d in (state, state / "data", state / "home", state / "run"):
        d.mkdir(mode=0o700, exist_ok=True)
    keep = os.environ.get("SANDBOX_KEEP", "").split()
    env = {k: os.environ[k] for k in keep if k in os.environ}
    if "--env-file" in opts and pathlib.Path(opts["--env-file"]).exists():
        token = os.environ.get("BWS_TOKEN_FILE")
        env |= read_env_file(opts["--env-file"], bitwarden(token) if token else None)
    env |= {"HOME": str(state / "home"), "DATA_DIR": str(state / "data"), "PORT": str(port), "HOST": "127.0.0.1",
            "TMPDIR": "/tmp", "WEBUI_SECRET_KEY": secret_key(state), "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
            "SSL_CERT_FILE": CA}
    run = state / "run"
    (run / "proxy.sock").unlink(missing_ok=True)
    if hosts:
        url = f"http://127.0.0.1:{PROXY_PORT}"
        env |= {"HTTPS_PROXY": url, "https_proxy": url, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
        serve(unix_listener(run / "proxy.sock"), proxy(hosts))

    serve(unix_listener(run / "ollama.sock"), joiner(lambda: socket.create_connection(OLLAMA, 10)))
    serve(socket.create_server(("127.0.0.1", port)), joiner(lambda: unix_client(run / "web.sock")))

    read_end, write_end = os.pipe()
    child = subprocess.Popen(command(opts["--python"], state, cmd, read_end), pass_fds=(read_end,))
    os.close(read_end)
    with os.fdopen(write_end, "w") as f:
        json.dump(env, f)
    signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    code = child.wait()
    return 128 - code if code < 0 else code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
