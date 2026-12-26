"""Run subscription-backed jobs and keep enough local state to hand them off."""
import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import selectors
import stat
import subprocess as sp
import sys
import tempfile
import time
import tomllib
import urllib.request
import uuid

TOOLS = ("codex", "kimi")
WINDOWS = {"codex": ("5h", "weekly"), "kimi": ("5h", "weekly", "monthly", "monthly code")}
DEFAULT = {"5h": 80, "weekly": 85, "monthly": 80, "stop": 95}
POLL = 30
SHORT = 300
KIMI_MODELS = {"kimi-for-coding", "k3", "k3.1-pro"}
AUTH = ['-c', 'forced_login_method="chatgpt"', '-c', 'model_provider="openai"']


class Refusal(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def say(message):
    print(f"offload: {message}", file=sys.stderr, flush=True)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def load(path):
    return json.loads(path.read_text())


def save(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
    os.replace(stream.name, path)


def env_for_job():
    return {**{k: v for k, v in os.environ.items()
               if "API_KEY" not in k.upper()
               and k not in ("OPENAI_ACCESS_TOKEN", "CODEX_ACCESS_TOKEN", "OPENAI_BASE_URL")},
            "OFFLOAD_ACTIVE": "1"}


def kimi_config(home):
    with (home / ".kimi-code/config.toml").open("rb") as stream:
        return tomllib.load(stream)


def credentials(home, key=None):
    directory = home / ".kimi-code/credentials"
    if key is None:
        paths = sorted(directory.glob("*.json"))
        if len(paths) != 1:
            return
    else:
        name = key.removeprefix("oauth/")
        if not name or "/" in name or name.startswith("."):
            return
        paths = [directory / (name + ".json")]
    for path in paths:
        try:
            data = load(path)
            token = data.get("access_token")
            if isinstance(token, str) and token and token.isascii() and token.isprintable():
                yield token, float(data.get("expires_at", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            continue


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def quota(tool, home, env):
    readings = dict.fromkeys(WINDOWS[tool])
    try:
        if tool == "codex":
            requests = [
                {"id": 0, "method": "initialize", "params": {
                    "clientInfo": {"name": "offload", "version": "1"}}},
                {"method": "initialized"},
                {"id": 1, "method": "account/rateLimits/read"},
            ]
            proc = sp.Popen(["codex", *AUTH, "app-server"], env=env,
                            stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, text=True)
            try:
                # Keep stdin open until the reply. app-server exits when its input closes.
                for request in requests:
                    proc.stdin.write(json.dumps(request) + "\n")
                    proc.stdin.flush()
                    if "id" in request:
                        reply = read_reply(proc, request["id"])
                limits = reply["result"]["rateLimits"]
                for slot in ("primary", "secondary"):
                    window = limits.get(slot) or {}
                    name = {300: "5h", 10080: "weekly"}.get(window.get("windowDurationMins"))
                    if name:
                        readings[name] = reading(window.get("usedPercent"), window.get("resetsAt"))
            finally:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                proc.communicate()
        else:
            try:
                key = kimi_config(home)["providers"]["managed:kimi-code"]["oauth"]["key"]
            except (OSError, ValueError, KeyError):
                key = None
            def valid():
                return next((token for token, expiry in credentials(home, key) if expiry > time.time() + 30), None)
            token = valid()
            if not token:  # it lasts 15 minutes; this renews it and uses no quota
                with tempfile.TemporaryDirectory() as empty, contextlib.suppress(OSError, sp.TimeoutExpired):
                    sp.run(["kimi", "provider", "list"], cwd=empty, env=env, stdin=sp.DEVNULL,
                           stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=30)
                token = valid()
            if not token:
                return readings
            req = urllib.request.Request("https://api.kimi.ai/coding/v1/usages",
                                         headers={"Authorization": f"Bearer {token}",
                                                  "User-Agent": "offload"})  # Python's own name is refused
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
            with opener.open(req, timeout=5) as response:
                data = json.load(response)
            for name, key in zip(("5h", "monthly", "monthly code"),
                                 ("limit_5h", "limit_month_total", "limit_month_code")):
                window = data.get("usages", {}).get(key) or {}
                ratio = window.get("used_ratio")
                if isinstance(ratio, (int, float)) and 0 <= ratio <= 1:
                    readings[name] = reading(100 * ratio, window.get("reset_time"))
            weekly = data.get("usage") or {}
            limit = float(weekly["limit"])
            remaining = float(weekly["remaining"])
            if limit > 0 and remaining >= 0:
                readings["weekly"] = reading(100 * (limit - remaining) / limit, weekly.get("resetTime"))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, TimeoutError):
        pass
    return readings


def read_reply(proc, request_id):
    deadline = time.monotonic() + 5
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        # Read bytes directly so buffered readline cannot hide a second response from select.
        pending = bytearray()
        while selector.select(max(0, deadline - time.monotonic())):
            byte = os.read(proc.stdout.fileno(), 1)
            if not byte or time.monotonic() >= deadline:
                break
            if byte != b"\n":
                pending.extend(byte)
                continue
            try:
                message = json.loads(pending)
                if message.get("id") == request_id:
                    return message
            except (ValueError, AttributeError):
                pass
            pending.clear()
    raise TimeoutError("Codex quota request timed out")


def kimi_subscription(home):
    """Fail closed for a Kimi installation configured with custom credentials."""
    try:
        config = kimi_config(home)
        providers = config["providers"]
        if set(providers) != {"managed:kimi-code"}:
            return False
        provider = providers["managed:kimi-code"]
        oauth = provider.get("oauth", {})
        return (provider.get("type") == "kimi" and bool(oauth.get("key"))
                and oauth.get("storage", "file") == "file"
                and not contains_api_key(config)
                and any(credentials(home, oauth["key"])))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def contains_api_key(value):
    if isinstance(value, dict):
        return any(bool(child) and key.replace("_", "").lower().startswith("apikey") or contains_api_key(child)
                   for key, child in value.items())
    return isinstance(value, list) and any(map(contains_api_key, value))


def reading(percent, reset):
    try:
        percent = float(percent)
        if 0 <= percent <= 100:
            if isinstance(reset, (int, float)):
                reset = dt.datetime.fromtimestamp(reset, dt.timezone.utc).isoformat()
            return percent, reset
    except (TypeError, ValueError, OverflowError, OSError):
        pass
    return None


def describe(tool, readings):
    return tool + " " + ", ".join(
        f"{name}: {value[0]:g}% (reset {value[1] or 'unknown'})" if value else f"{name}: unknown"
        for name, value in readings.items())


def blocked(readings, buffers, running=False):
    return any(value and value[0] >= (buffers["stop"] if running else buffers[name])
               for name, value in readings.items() if running or name in buffers)


def git(root, *args):
    return sp.check_output(["git", "-C", str(root), *args], stderr=sp.DEVNULL,
                           env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})


def folder(cwd):
    try:
        # Git prints one newline after the path, which may itself end in a newline.
        return Path(os.fsdecode(git(cwd, "rev-parse", "--show-toplevel")[:-1])).resolve()
    except sp.CalledProcessError:
        return cwd


def head(root):
    try:
        return git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    except sp.CalledProcessError:
        return None


def diff(root, base, *args):
    return git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-renames", *args,
               base or "4b825dc642cb6eb9a060e54bf8d69288fbee4904", "--")


def snapshot(root):
    """Record tracked and unignored files, with index state and lossless names."""
    base = head(root)
    try:
        names = git(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard").split(b"\0")
        index = git(root, "ls-files", "--stage", "-z")
    except sp.CalledProcessError:
        names = [os.fsencode(p.relative_to(root)) for p in root.rglob("*")
                 if not p.is_dir() or p.is_symlink()]
        index = b""
    files = {}
    for name in sorted(set(names) - {b""}):
        path = root / os.fsdecode(name)
        try:
            if not path.parent.resolve().is_relative_to(root):
                continue
            info = path.lstat()
            digest = hashlib.sha256()
            if stat.S_ISLNK(info.st_mode):
                digest.update(os.fsencode(os.readlink(path)))
            elif stat.S_ISREG(info.st_mode):
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(262144), b""):
                        digest.update(chunk)
            files[os.fsdecode(name)] = [info.st_mode, digest.hexdigest()]
        except (FileNotFoundError, NotADirectoryError):
            continue
    return {"head": base, "index": hashlib.sha256(index).hexdigest(), "files": files}


def listed_paths(paths):
    return "\n".join(json.dumps(os.fsdecode(name)) for name in paths.split(b"\0") if name)


def changed(before, after):
    files = sorted(name for name in before["files"].keys() | after["files"].keys()
                   if before["files"].get(name) != after["files"].get(name))
    lines = [json.dumps(name) for name in files]
    if before["head"] != after["head"]:
        lines.append("HEAD changed")
    if before["index"] != after["index"]:
        lines.append("Git index changed")
    return "\n".join(lines) or "(none)"


@contextlib.contextmanager
def lock(state, root):
    key = hashlib.sha256(os.fsencode(root)).hexdigest()
    with (state / f"lock-{key}").open("a") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refusal("a job is already running in this folder") from None
        yield


def arguments(tool, model, cwd, writable, job):
    if tool == "codex":
        args = ["codex", *AUTH, "-a", "never", "-c", "sandbox_workspace_write.network_access=false",
                "exec", "--json", "--sandbox", "workspace-write" if writable else "read-only",
                "--cd", str(cwd)]
        if writable:
            args += ["--add-dir", str(job / "notes")]
        if model:
            args += ["--model", model]
        return args + ["-"]
    args = ["kimi", "--offload-job", job.name]
    if not writable:
        args += ["--offload-read-only"]
    return args + ["--model", "kimi-code/" + model, "--prompt", "--stdin", "--output-format", "stream-json"]


def read_notes(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            if stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return stream.read(1_000_000).decode(errors="replace")
    except OSError:
        pass
    return ""


def terminate(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, sig)
        try:
            proc.wait(timeout=2)
            break
        except sp.TimeoutExpired:
            continue


def run_agent(args, prompt, cwd, env, job, result, limits, deadline):
    tool = result["tool"]
    answer = ""
    progress = job / "notes/progress.md"
    with tempfile.TemporaryFile() as request, (job / "log").open("ab") as log, (job / "log").open("rb") as events:
        request.write(prompt.encode(errors="surrogateescape"))
        request.seek(0)
        events.seek(0, os.SEEK_END)
        with (job / "stderr.log").open("ab") as errors:
            proc = sp.Popen(args, stdin=request, stdout=log, stderr=errors, cwd=cwd,
                            env=env, start_new_session=True)
            next_poll = time.monotonic() + POLL
            try:
                while True:
                    finished = proc.poll() is not None
                    while line := events.readline():
                        if not line.endswith(b"\n") and not finished:
                            events.seek(-len(line), os.SEEK_CUR)
                            break
                        try:
                            event = json.loads(line)
                            item = event.get("item") or {}
                            if tool == "codex":
                                if event.get("type") == "turn.completed" and event.get("usage"):
                                    usage = event["usage"]
                                    previous = result["tokens"] or {}
                                    result["tokens"] = {key: previous.get(key, 0) + value
                                                        for key, value in usage.items()
                                                        if isinstance(value, int)}
                                message = item.get("text") if (
                                    event.get("type") == "item.completed" and
                                    item.get("type") == "agent_message") else None
                            else:
                                message = event.get("content") if event.get("role") == "assistant" else None
                            if (tool == "codex" and "--add-dir" not in args
                                    and isinstance(message, str) and message.startswith("OFFLOAD PROGRESS\n")):
                                with progress.open("a") as notes:
                                    notes.write(message.removeprefix("OFFLOAD PROGRESS\n") + "\n\n")
                            elif message:
                                answer = message
                        except (ValueError, TypeError, AttributeError):
                            pass
                    if finished:
                        if answer:
                            print(answer, flush=True)
                        if proc.returncode:
                            say(f"{tool} exited {proc.returncode}; see {job / 'stderr.log'}")
                        return proc.returncode, None
                    if deadline is not None and time.monotonic() >= deadline:
                        return 75, "short job timed out"
                    if time.monotonic() >= next_poll:
                        if reason := limits():
                            return 75, reason
                        next_poll = time.monotonic() + POLL
                    time.sleep(0.1)
            finally:
                if proc.poll() is None:
                    terminate(proc)


def run_check(command, cwd, env, output, deadline, sandboxed=False):
    """Run the check. Code that Kimi wrote stays in Kimi's sandbox, where only the project can be written."""
    with tempfile.TemporaryFile() as script, output.open("wb") as stream:
        script.write(os.fsencode(command) + b"\n")
        script.seek(0)
        args = ["kimi", "--offload-check", command] if sandboxed else ["/bin/sh", f"/dev/fd/{script.fileno()}"]
        proc = sp.Popen(args, pass_fds=(script.fileno(),),
                        cwd=cwd, env=env, stdin=sp.DEVNULL, stdout=stream, stderr=sp.STDOUT,
                        start_new_session=True)
        try:
            return proc.wait(timeout=max(0.1, deadline - time.monotonic()) if deadline else None)
        except sp.TimeoutExpired:
            return 124
        finally:
            if proc.poll() is None:
                terminate(proc)


class Offload:
    def __init__(self):
        self.home = Path.home().resolve()
        self.state = self.home / ".local/state/offload"
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state.resolve() != self.state or self.state.stat().st_mode & 0o077:
            raise Refusal("offload state must be a private directory")
        path = self.home / ".config/offload/config.json"
        self.config = load(path) if path.exists() else {}
        self.env = env_for_job()
        self.buffers = {tool: DEFAULT | self.config.get("buffers", {}).get(tool, {}) for tool in TOOLS}
        for tool in TOOLS:
            for key, value in self.buffers[tool].items():
                if key not in DEFAULT or not isinstance(value, (int, float)) or not 0 <= value <= 100:
                    raise Refusal(f"invalid {tool} buffer {key}")
        self.buffers["kimi"]["monthly"] = min(self.buffers["kimi"]["monthly"], 80)

    def quota(self, tool):
        return quota(tool, self.home, self.env)

    def allowed(self, tool, root):
        if tool == "kimi" and root not in {
            Path(path).expanduser().resolve() for path in self.config.get("kimi_projects", [])
        }:
            return "Kimi is not allowed in this folder (configure kimi_projects)"
        return None

    def signed_in(self, tool):
        if tool == "kimi":
            return kimi_subscription(self.home)
        try:
            check = sp.run(["codex", *AUTH, "login", "status"], env=self.env,
                           stdout=sp.PIPE, stderr=sp.STDOUT, timeout=10)
            return check.returncode == 0 and b"chatgpt" in check.stdout.lower()
        except (OSError, sp.TimeoutExpired):
            return False

    def select(self, target, root, short, model=None):
        preferred = ("kimi" if model in KIMI_MODELS else "codex") if model else self.config.get("preferred", "codex")
        if preferred not in TOOLS:
            raise Refusal("preferred must be codex or kimi")
        choices = (preferred, other(preferred)) if target == "auto" else (target,)
        refusals = []
        quota_refusal = False
        for tool in choices:
            if reason := self.allowed(tool, root):
                refusals.append(reason)
                continue
            if not self.signed_in(tool):
                refusals.append(f"{tool} requires a subscription sign-in")
                continue
            readings = self.quota(tool)
            if any(value is None for value in readings.values()):
                say(describe(tool, readings))
            if blocked(readings, self.buffers[tool]):
                quota_refusal = True
                refusals.append(describe(tool, readings))
            elif tool == "kimi" and not short and any(value is None for value in readings.values()):
                quota_refusal = True
                refusals.append(f"{describe(tool, readings)}; Kimi requires --short when quota is unknown")
            else:
                return tool
        raise Refusal("\n".join(refusals), 75 if target == "auto" or quota_refusal else 1)

    def start(self, opts, cwd, root, brief, task, parent=None):
        tool = self.select(opts.to, root, opts.short, opts.model)
        model = opts.model
        if opts.to == "auto" and model and (model in KIMI_MODELS) != (tool == "kimi"):
            model = None
        if tool == "kimi" and model is None:
            model = "kimi-for-coding"
        job = self.state / uuid.uuid4().hex
        job.mkdir(mode=0o700)
        (job / "notes").mkdir(mode=0o700)
        (job / "notes/progress.md").touch(mode=0o600)
        (job / "progress.md").symlink_to("notes/progress.md")
        (job / "brief.md").write_text(brief, errors="surrogateescape")
        if parent:
            (job / "handoff.md").write_text(task, errors="surrogateescape")
        start = snapshot(root)
        try:
            starting_diff = diff(root, start["head"], "--binary")
            starting_index = diff(root, start["head"], "--cached", "--binary")
        except sp.CalledProcessError:
            starting_diff = starting_index = b""
        (job / "starting.diff").write_bytes(starting_diff)
        (job / "starting-index.diff").write_bytes(starting_index)
        save(job / "starting.json", start)
        result = dict(tool=tool, model=model or "default", start=now(), end=None, tokens=None, check=None,
                      stop_reason="running", cwd=str(cwd), root=str(root), base=start["head"],
                      writable=opts.write, check_command=opts.check, sandboxed_check=tool == "kimi" or getattr(opts, "sandboxed_check", False), short=opts.short, parent=parent)
        for filename in ("log", "stderr.log"):
            (job / filename).touch()
        save(job / "result.json", result)
        say(f"job {job.name} ({tool})")
        args = arguments(tool, model, cwd, opts.write, job)
        start_clock = time.monotonic()
        deadline = start_clock + SHORT if opts.short else None
        if tool == "codex" and not opts.write:
            note = ("Throughout the job emit standalone assistant messages starting with OFFLOAD PROGRESS "
                    "on its own line. The runner saves these to progress.md.")
        else:
            path = "/run/offload/progress.md" if tool == "kimi" else str(job / "notes/progress.md")
            note = f"Update {json.dumps(path)} as you work, before starting each major step."
        prompt = (note + " Record what is done, what you decided and why, what is left, and how to check.\n"
                  "The host runs any requested check separately. Use its exit status when given.\n\n" + task)

        def limits():
            readings = self.quota(tool)
            if blocked(readings, self.buffers[tool], running=True):
                say(describe(tool, readings))
                return "usage limit reached"
            if any(value is None for value in readings.values()):
                say(describe(tool, readings))
                if tool == "kimi" and time.monotonic() >= start_clock + SHORT:
                    return "Kimi usage unknown after five minutes"
            return None

        code, stop = 1, "runner failed"
        try:
            for attempt in range(4):
                code, reason = run_agent(args, prompt, cwd, self.env, job, result, limits, deadline)
                stop = reason or ("completed" if code == 0 else "agent failed")
                if not opts.check:
                    break
                output = job / f"check-{attempt + 1}.log"
                check_code = run_check(opts.check, cwd, self.env, output, deadline, result["sandboxed_check"])
                result["check"] = {"exit_code": check_code, "output": output.name}
                say(f"check exited {check_code} ({output})")
                if reason or check_code == 0:
                    break
                if attempt == 3:
                    code, stop = check_code, "check failed"
                    break
                if reason := limits():
                    code, stop = 75, reason
                    break
                prompt = (note + "\n\n" + task + "\n\nProgress so far:\n"
                          + read_notes(job / "notes/progress.md")
                          + f"\n\nHost check exited {check_code}. "
                          "Fix the failure within the original task scope. Check output:\n" + read_notes(output))
        except (KeyboardInterrupt, InterruptedError):
            code, stop = 130, "interrupted"
        finally:
            save(job / "ending.json", snapshot(root))
            result.update(end=now(), stop_reason=stop, exit_code=code)
            save(job / "result.json", result)
        if stop == "usage limit reached":
            target = other(tool)
            say(f"offload handoff {job.name} --to {target}")
            if opts.handoff and not parent:
                try:
                    return self.handoff(job.name, target, False, locked=True)
                except Refusal as error:
                    say(str(error))
        return code if code >= 0 else 128 - code

    def handoff(self, job_id, target, yes, locked=False, short=False):
        if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
            raise Refusal("invalid job ID")
        job = self.state / job_id
        if not (job / "result.json").is_file():
            raise Refusal("unknown job ID")
        result = load(job / "result.json")
        root, cwd = Path(result["root"]), Path(result["cwd"])
        with contextlib.nullcontext() if locked else lock(self.state, root):
            result = load(job / "result.json")
            if not result["end"]:
                raise Refusal("the first job is still running or has no recorded end")
            if result["tool"] == target:
                raise Refusal("handoff must use the other tool")
            if reason := self.allowed(target, root):
                raise Refusal(reason)
            if not cwd.is_dir() or folder(cwd) != root:
                raise Refusal("the original project folder is unavailable")
            current = snapshot(root)
            drift = changed(load(job / "ending.json"), current)
            if drift != "(none)":
                say("folder changed after the job stopped:\n" + drift)
                if not yes:
                    raise Refusal("use --yes to continue with the current files")
            start = load(job / "starting.json")
            files = changed(start, current)
            try:
                stats = diff(root, result["base"], "--stat").decode(errors="replace")
                tracked = diff(root, result["base"], "--name-only", "-z")
                tracked_names = listed_paths(tracked)
                untracked = listed_paths(git(root, "ls-files", "--others", "--exclude-standard", "-z"))
            except sp.CalledProcessError:
                stats = tracked_names = untracked = ""
            check = result["check"]
            check_text = f"Exit {check['exit_code']}\n\n{read_notes(job / check['output'])}" if check else "(none)"
            brief = (job / "brief.md").read_text(errors="surrogateescape")
            task = (f"# Original brief\n\n{brief}\n\n# Progress\n\n"
                    f"{read_notes(job / 'notes/progress.md')}\n\n# Changes\n\n"
                    f"Base: {result['base']}\n\nTracked changes since base:\n{tracked_names}\n{stats}\n"
                    f"Current untracked files:\n{untracked}\n\n"
                    f"Paths changed since job start:\n{files}\n"
                    f"\nThe files are in place.\n\n# Last check\n\n{check_text}\n\n"
                    f"# Stop reason\n\n{result['stop_reason']}\n")
            (job / "handoff.md").write_text(task, errors="surrogateescape")
            opts = argparse.Namespace(to=target, short=short or result["short"], write=result["writable"],
                                      model=None, check=result["check_command"], handoff=False,
                                      sandboxed_check=result["sandboxed_check"])
            return self.start(opts, cwd, root, brief, task, job_id)

    def jobs(self):
        jobs = [(path.parent.name, load(path)) for path in self.state.glob("*/result.json")
                if len(path.parent.name) == 32]
        for job, result in sorted(jobs, key=lambda pair: pair[1]["start"], reverse=True)[:20]:
            print(job, result["start"], result["tool"], result["stop_reason"], json.dumps(result["cwd"]))


def other(tool):
    return "kimi" if tool == "codex" else "codex"


def main(argv):
    if os.environ.get("OFFLOAD_ACTIVE"):
        raise Refusal("already inside an offloaded job")
    parser = argparse.ArgumentParser(prog="offload")
    if argv[:1] == ["handoff"] and len(argv) > 1:
        parser.prog = "offload handoff"
        parser.add_argument("id")
        parser.add_argument("--to", choices=TOOLS, required=True)
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--short", action="store_true", help="limit the continuation to five minutes")
        opts = parser.parse_args(argv[1:])
        return Offload().handoff(opts.id, opts.to, opts.yes, short=opts.short)
    if argv == ["jobs"]:
        Offload().jobs()
        return 0
    parser.add_argument("-w", dest="write", action="store_true", help="allow edits in the project")
    parser.add_argument("-C", dest="directory", default=".")
    parser.add_argument("-m", dest="model")
    parser.add_argument("--to", choices=(*TOOLS, "auto"), default="codex")
    parser.add_argument("--short", action="store_true", help="limit this job to five minutes")
    parser.add_argument("--check", metavar="CMD")
    parser.add_argument("--handoff", action="store_true", help="switch tools once when a running job hits its limit")
    parser.add_argument("--limits", action="store_true")
    parser.add_argument("task", nargs="?", help="task text, or - to read from stdin")
    opts = parser.parse_args(argv)
    app = Offload()
    if opts.limits:
        for tool in TOOLS:
            print(describe(tool, app.quota(tool)))
        return 0
    if not opts.task:
        parser.error("a task is required")
    brief = sys.stdin.read() if opts.task == "-" else opts.task
    if not brief.strip():
        parser.error("the task is empty")
    cwd = Path(opts.directory).resolve(strict=True)
    if not cwd.is_dir():
        raise Refusal("working folder is not a directory")
    root = folder(cwd)
    with lock(app.state, root):
        return app.start(opts, cwd, root, brief, brief)


def interrupted(*_):
    raise InterruptedError("terminated")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    os.umask(0o077)
    try:
        sys.exit(main(sys.argv[1:]))
    except Refusal as error:
        say(str(error))
        sys.exit(error.code)
    except (OSError, ValueError, TypeError, AttributeError) as error:
        say(str(error))
        sys.exit(1)
