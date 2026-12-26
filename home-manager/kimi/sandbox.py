"""Run Kimi Code in a bubblewrap sandbox, because it has none of its own.

It can write to the current project (the git root, else this folder) and to its own ~/.kimi-code. The project's
.git is read-only, so it can't commit. The rest of the home folder isn't there at all, so no keys or tokens.
The only network is a proxy to Kimi's own servers; the commands it runs can't reach anything else.

Usage: sandbox.py REAL_KIMI [kimi arguments...]
"""
import os
import pathlib
import select
import signal
import socket
import subprocess
import sys
import tempfile
import threading

HOSTS = {"api.kimi.ai", "auth.kimi.ai", "api.kimi.com", "auth.kimi.com"}
KEEP = ("TERM", "COLORTERM", "LANG", "TZ", "USER", "NO_COLOR")
NOT_PROJECTS = (".ssh", ".config", ".local", ".claude", ".codex", ".kimi-code", ".gnupg", ".aws", ".nix-profile")
SOCKET, INSIDE, PORT = "/run/kimi-proxy", "/run/kimi-sandbox.py", 18999


def project(cwd, home):
    """The folder Kimi may write to. Raises ValueError for one that is too wide or holds settings."""
    cwd, home = pathlib.Path(cwd).resolve(), pathlib.Path(home).resolve()
    root = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
    if root == home or root in home.parents:
        root = cwd
    if root == home or root in home.parents:
        raise ValueError(f"{root} is too wide: cd into a project folder first")
    if root.is_relative_to(home):
        if root.relative_to(home).parts[0] in NOT_PROJECTS:
            raise ValueError(f"{root} holds settings, not a project")
    elif not root.is_relative_to("/tmp") and root.stat().st_uid != os.getuid():
        raise ValueError(f"{root} isn't your folder")
    return root


def git_folders(root):
    """Read-only git data: .git itself, and for a worktree the folders that it points to."""
    git = root / ".git"
    if git.is_symlink():
        raise ValueError(f"{git} is a link")
    found = [git] if git.exists() else []
    if git.is_file():
        text = git.read_text().strip()
        folder = (root / text.removeprefix("gitdir:").strip()).resolve()
        # Follow only a real worktree that points back here: the project itself could rewrite this file.
        back, common = folder / "gitdir", folder / "commondir"
        if back.is_file() and common.is_file() and pathlib.Path(back.read_text().strip()).resolve() == git:
            top = (folder / common.read_text().strip()).resolve()
            if folder.parent == top / "worktrees":
                found.append(top)
    return found


def command(real, args, root, home, env, proxy, new_session):
    """The bwrap command line."""
    state = pathlib.Path(home) / ".kimi-code"
    c = ["/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--clearenv", "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc"]
    for d in ("/bin", "/sbin", "/lib", "/lib64"):
        if os.path.islink(d):
            c += ["--symlink", os.readlink(d), d]
        elif os.path.isdir(d):
            c += ["--ro-bind", d, d]
    c += ["--ro-bind-try", "/nix/store", "/nix/store", "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--tmpfs", "/run",
          "--tmpfs", str(home), "--bind", str(state), str(state)]
    if (state / "bin").is_dir():
        c += ["--ro-bind", str(state / "bin"), str(state / "bin")]
    profile = pathlib.Path(home) / ".nix-profile"
    if profile.exists():
        c += ["--symlink", str(profile.resolve()), str(profile)]
    c += ["--bind", str(root), str(root)]
    for g in git_folders(root):
        c += ["--ro-bind", str(g), str(g)]
    c += ["--ro-bind", proxy, SOCKET, "--ro-bind", os.path.abspath(__file__), INSIDE]
    # Outside the project a write must fail, not land in a scratch folder that vanishes with the sandbox.
    c += ["--remount-ro", str(home), "--remount-ro", "/run", "--remount-ro", "/"]
    url = f"http://127.0.0.1:{PORT}"
    keep = {k: v for k, v in env.items() if k in KEEP or k.startswith("LC_")}
    keep |= {"HOME": str(home), "PATH": f"{profile}/bin:/usr/local/bin:/usr/bin:/bin", "HTTPS_PROXY": url, "https_proxy": url,
             "KIMI_CODE_NO_AUTO_UPDATE": "1", "KIMI_DISABLE_TELEMETRY": "1"}
    for k, v in keep.items():
        c += ["--setenv", k, v]
    if new_session:
        c.append("--new-session")
    cwd = os.getcwd()
    c += ["--chdir", cwd if pathlib.Path(cwd).resolve().is_relative_to(root) else str(root)]
    return c + ["--", "/usr/bin/python3", "-I", INSIDE, "--inside", real, *args]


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
    def quiet(conn):
        try:
            handle(conn)
        except (OSError, ValueError, IndexError):
            conn.close()

    def loop():
        while True:
            threading.Thread(target=quiet, args=(listener.accept()[0],), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()


def connect_request(conn):
    """Outside the sandbox: allow CONNECT to Kimi's servers, refuse everything else."""
    conn.settimeout(20)
    head = b""
    while not head.endswith(b"\r\n\r\n"):  # byte by byte, so nothing after the header is swallowed
        byte = conn.recv(1)
        if not byte or len(head) > 8192:
            raise ValueError
        head += byte
    method, target = head.decode("latin-1").split()[:2]
    host, _, port = target.rpartition(":")
    if method != "CONNECT" or port != "443" or host.lower() not in HOSTS:
        conn.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        return conn.close()
    server = socket.create_connection((host, 443), 20)
    conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
    conn.settimeout(None), server.settimeout(None)
    pump(conn, server)


def to_proxy(conn):
    out = socket.socket(socket.AF_UNIX)
    out.connect(SOCKET)
    pump(conn, out)


def run(argv):
    signal.signal(signal.SIGINT, lambda *_: None)  # Ctrl-C is for Kimi; a handler isn't inherited, ignoring is
    code = subprocess.run(argv).returncode
    return 128 - code if code < 0 else code


def main(argv):
    if argv[0] == "--inside":
        listener = socket.create_server(("127.0.0.1", PORT))
        serve(listener, to_proxy)
        return run(argv[1:])
    real, *args = argv
    home = os.path.expanduser("~")
    os.makedirs(f"{home}/.kimi-code", mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="kimi-") as tmp:
        if args[:1] == ["login"]:  # needs no project
            os.mkdir(f"{tmp}/empty")
            os.chdir(f"{tmp}/empty")
        try:
            root = project(os.getcwd(), home)
            listener = socket.socket(socket.AF_UNIX)
            listener.bind(f"{tmp}/proxy")
            listener.listen(64)
            serve(listener, connect_request)
            try:  # without this kernel setting, a program could type into your terminal: give it its own session
                safe = pathlib.Path("/proc/sys/dev/tty/legacy_tiocsti").read_text().strip() == "0"
            except OSError:
                safe = False
            return run(command(real, args, root, home, os.environ, f"{tmp}/proxy", not safe))
        except ValueError as e:
            print(f"kimi: {e}", file=sys.stderr)
            return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
