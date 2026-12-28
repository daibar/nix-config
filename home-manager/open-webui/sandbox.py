"""Run Open WebUI in a bubblewrap sandbox with no network of its own.

Open WebUI is the chat page for the local Ollama models. Inside the sandbox it sees only the Nix store, its own
state folder and an empty /tmp: no home folder, so no keys or tokens. Its network namespace has only loopback, so
it can't reach the internet. Links are made from outside:

- inside 127.0.0.1:11434 -> Ollama on this PC (127.0.0.1:11434), and nothing else;
- this PC's 127.0.0.1:PORT -> the page inside. Windows passes localhost to WSL, and Tailscale on Windows
  serves that port to the owner's own devices only (`tailscale serve`, tailnet only);
- with --web-allow, inside 127.0.0.1:3128 -> a small proxy outside that only opens HTTPS tunnels (CONNECT, port
  443) to the listed sites and their subdomains, and only when every address they resolve to is public: never
  this PC, the home network or the tailnet. Web search uses it; everything else still has no way out.

Usage: sandbox.py --python PY --state DIR --port PORT [--web-allow "site site"] [--web-daily-cap N]
                  [--secrets FILE] -- COMMAND...

--web-daily-cap N refuses tunnels after N in one day (this PC's local date), counted in STATE/web-count.json so a
restart doesn't reset it. Kagi bills per search and Open WebUI opens a new connection for each, so this caps
the searches a day.

--secrets names a NAME=VALUE file (such as a search API key) that is read outside the sandbox, must be readable
only by this user, and goes in through the same pipe as the settings. The file itself is not in the sandbox.

Environment variables named in SANDBOX_KEEP (space-separated) are passed in; everything else is cleared.
Settings go in through a pipe, never the command line, so they don't show in the process list.
"""
import ipaddress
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
import time

OLLAMA = ("127.0.0.1", 11434)
PROXY = ("127.0.0.1", 3128)
INSIDE = "/run/sandbox.py"
SETTINGS = "/run/settings.json"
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


def web_proxy(allow, cap=None, count_file=None):
    """A handler for one proxy connection: CONNECT to an allowed site on 443, to a public address, or nothing."""
    allow = [a.lower().strip(".") for a in allow]
    lock = threading.Lock()

    def take_one():
        """Count one tunnel for today; False once today's cap is used up."""
        if cap is None:
            return True
        with lock:
            today = time.strftime("%Y-%m-%d")
            try:
                seen = json.loads(count_file.read_text())
            except (OSError, ValueError):
                seen = {}
            n = seen.get("n", 0) if seen.get("day") == today else 0
            if n >= cap:
                return False
            count_file.write_text(json.dumps({"day": today, "n": n + 1}))
            return True

    def refuse(conn, why):
        print(f"web proxy: refused ({why})", file=sys.stderr, flush=True)
        conn.sendall(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
        conn.close()

    def handle(conn):
        conn.settimeout(15)
        head = b""
        while b"\r\n\r\n" not in head:
            data = conn.recv(4096)
            if not data or len(head) > 16384:
                return conn.close()
            head += data
        method, target = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")[:2]
        host, _, port = target.rpartition(":")
        host = host.strip("[]").lower().rstrip(".")
        if method != "CONNECT" or port != "443":
            return refuse(conn, "only HTTPS tunnels")
        if not any(host == a or host.endswith("." + a) for a in allow):
            return refuse(conn, "site not allowed")
        addrs = {info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
        if not addrs or not all(ipaddress.ip_address(a.split("%")[0]).is_global for a in addrs):
            return refuse(conn, "not a public address")
        if not take_one():
            return refuse(conn, f"today's cap of {cap} searches is used up")
        other = None
        for addr in sorted(addrs, key=lambda a: (":" in a, a)):   # IPv4 first; only the checked addresses
            try:
                other = socket.create_connection((addr, 443), 10)
                break
            except OSError:
                continue
        if other is None:
            return refuse(conn, "could not connect")
        conn.settimeout(None)
        conn.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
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



def secret_key(state):
    """Open WebUI signs its logins with this; made once, readable only by this user."""
    path = state / "secret_key"
    if not path.exists():
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(48))
    return path.read_text().strip()



def read_secrets(path):
    """NAME=VALUE lines from a file only this user can read; a missing file means none."""
    if not path.exists():
        print(f"sandbox: no secrets file at {path}; starting without it", file=sys.stderr, flush=True)
        return {}
    if path.stat().st_mode & 0o077:
        raise SystemExit(f"sandbox: {path} must be readable only by its owner (chmod 600)")
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and not line.startswith("#"))
    return {k.strip(): v.strip() for k, v in pairs}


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
    port = int(settings["PORT"])
    serve(unix_listener(run / "web.sock"), joiner(lambda: socket.create_connection(("127.0.0.1", port), 10)))
    if (run / "proxy.sock").exists():
        serve(socket.create_server(PROXY), joiner(lambda: unix_client(run / "proxy.sock")))
    child = subprocess.Popen(cmd, env=settings)
    signal.signal(signal.SIGTERM, lambda *_: child.terminate())
    return child.wait()


def main(argv):
    if argv[0] == "--inside":
        return inside(argv[1], argv[2:])
    split = argv.index("--")
    opts, cmd = argv[:split], argv[split + 1:]
    opts = dict(zip(opts[::2], opts[1::2]))
    state, port = pathlib.Path(opts["--state"]), int(opts["--port"])
    for d in (state, state / "data", state / "home", state / "run"):
        d.mkdir(mode=0o700, exist_ok=True)
    keep = os.environ.get("SANDBOX_KEEP", "").split()
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env |= {"HOME": str(state / "home"), "DATA_DIR": str(state / "data"), "PORT": str(port), "HOST": "127.0.0.1",
            "TMPDIR": "/tmp", "WEBUI_SECRET_KEY": secret_key(state), "OLLAMA_BASE_URL": "http://127.0.0.1:11434"}
    if "--secrets" in opts:
        env |= read_secrets(pathlib.Path(opts["--secrets"]))
    run = state / "run"
    (run / "proxy.sock").unlink(missing_ok=True)
    allow = opts.get("--web-allow", "").split()
    if allow:
        cap = int(opts["--web-daily-cap"]) if "--web-daily-cap" in opts else None
        serve(unix_listener(run / "proxy.sock"), web_proxy(allow, cap, state / "web-count.json"))
        proxy = f"http://{PROXY[0]}:{PROXY[1]}"
        env |= {"HTTPS_PROXY": proxy, "https_proxy": proxy, "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}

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
