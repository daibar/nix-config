"""Run subscription-backed jobs and keep enough local state to hand them off."""
import argparse
import contextlib
import datetime as dt
import fnmatch
import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
from pathlib import Path
import signal
import selectors
import socket
import stat
import subprocess as sp
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

TOOLS = ("codex", "kimi")
# DeepSeek (pay-per-use API, owner-approved exception) is overflow only: it finishes a job when Codex or
# Kimi stop at their usage buffer, only in Kimi's folders and in the same sandbox. It starts a job only until
# deepseek.start_until (owner, 2026-12-29), when Kimi is at its buffer in a folder where Kimi comes first.
OVERFLOW = "deepseek"
ALL_TOOLS = (*TOOLS, OVERFLOW)
SANDBOXED = ("kimi", OVERFLOW)
DEEPSEEK_MODELS = {"deepseek-flash", "deepseek-v4-pro"}
WINDOWS = {"codex": ("5h", "weekly"), "kimi": ("5h", "weekly", "monthly", "monthly code")}
DEFAULT = {"5h": 80, "weekly": 85, "monthly": 80, "stop": 95}
POLL = 30
SHORT = 300
KIMI_DEFAULT = "k3.2-flash"  # kimi-for-coding (K2.8 Preview) retires 2027-01-12
KIMI_MODELS = {KIMI_DEFAULT, "kimi-for-coding", "k3", "k3.1-pro"}
AUTH = ['-c', 'forced_login_method="chatgpt"', '-c', 'model_provider="openai"']


class Refusal(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def say(message):
    print(f"offload: {message}", file=sys.stderr, flush=True)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")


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


WEEK = 7 * 86400
PACE_MARGIN = 5  # percentage points of slack before a weekly window counts as over pace


def pace(readings, current=None):
    """(used %, share of the week gone %, projected % at reset) for a weekly reading, or None."""
    value = readings.get("weekly")
    if not value or not value[1]:
        return None
    try:
        left = timestamp(value[1]) - (time.time() if current is None else current)
    except (TypeError, ValueError, OverflowError):
        return None
    if not 0 < left <= WEEK:
        return None
    gone = 100 * (WEEK - left) / WEEK
    projected = value[0] * 100 / gone if gone > 0 else (0 if value[0] == 0 else float("inf"))
    return value[0], gone, projected


def over_pace(readings, current=None):
    """True when weekly use runs ahead of the time gone in the week, so it would run out before the reset."""
    measured = pace(readings, current)
    return bool(measured) and measured[0] > measured[1] + PACE_MARGIN


def describe_pace(tool, readings, current=None):
    measured = pace(readings, current)
    if not measured:
        return f"{tool} weekly pace: unknown"
    used, gone, projected = measured
    state = "over pace" if over_pace(readings, current) else "on pace"
    ahead = f"{min(projected, 999):.0f}%" if projected != float("inf") else "unbounded"
    return (f"{tool} weekly pace: {used:g}% used with {gone:.1f}% of the week gone, "
            f"heading for {ahead} by the reset ({state})")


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


def arguments(tool, model, cwd, writable, job, command=None):
    if tool == OVERFLOW:
        # The runner reads the key into its own process only, then starts OpenCode in the Kimi-style sandbox.
        args = [command, "--offload-job", job.name]
        if not writable:
            args += ["--offload-read-only"]
        return args + ["run", "--standalone", "--auto", "--archived", "--format", "json",
                       "-m", "deepseek/" + model]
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
                            elif tool == OVERFLOW:
                                part = event.get("part") or {}
                                if event.get("type") == "step_finish" and isinstance(part.get("tokens"), dict):
                                    used = part["tokens"]
                                    usage = {"input": used.get("input", 0), "output": used.get("output", 0),
                                             "reasoning": used.get("reasoning", 0),
                                             "cached_input": (used.get("cache") or {}).get("read", 0)}
                                    previous = result["tokens"] or {}
                                    result["tokens"] = {key: previous.get(key, 0) + value
                                                        for key, value in usage.items() if isinstance(value, int)}
                                    if isinstance(part.get("cost"), (int, float)):
                                        result["cost_usd"] = round(result.get("cost_usd", 0) + part["cost"], 6)
                                message = part.get("text") if event.get("type") == "text" else None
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


MAX_SYNC = 5_000_000
MAX_NOTE_PAGE = 64_000
JOB_ID = re.compile(r"[0-9a-f]{32}")
COMPONENT = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127}")
PROJECT_ID = re.compile(r"[0-9a-f]{24}")
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")
SYNC_FILES = ("brief.md", "progress.md", "handoff.md", "changes.patch")
SECRET_LOOKING = (".env*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*api_key*", "*api-key*",
                  "*private_key*", "*private-key*", "*secret*", "*token*", "credentials*")
SYNC_NAMES = (*SYNC_FILES, "result.json")


def sync_read(path):
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_SYNC:
            raise ValueError("unsafe file")
        data = stream.read(MAX_SYNC + 1)
        if len(data) > MAX_SYNC:
            raise ValueError("oversized file")
        return data


def private_write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def s3_quote(value):
    return urllib.parse.quote(value, safe="-_.~")


def timestamp(value):
    parsed = dt.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("missing timezone")
    return parsed.timestamp()


class Sync:
    def __init__(self, config):
        fields = ("endpoint", "bucket", "prefix", "key_id_secret", "key_secret_secret")
        if not isinstance(config, dict) or any(
            not isinstance(config.get(key), str) or not config[key].strip() for key in fields
        ):
            raise Refusal("sync requires an HTTPS endpoint, bucket, nonempty prefix and two secret names")
        endpoint = urllib.parse.urlsplit(config["endpoint"])
        prefix = config["prefix"].removesuffix("/")
        if (endpoint.scheme != "https" or not endpoint.hostname or endpoint.username is not None
                or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment
                or not COMPONENT.fullmatch(config["bucket"])
                or not all(COMPONENT.fullmatch(part) for part in prefix.split("/"))
                or any(not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", config[key]) for key in fields[3:])):
            raise Refusal("invalid sync endpoint, bucket, prefix or secret name")
        self.host = endpoint.netloc.lower()
        regional = re.fullmatch(r"s3[.-]([a-z]{2}(?:-[a-z0-9]+)+-\d+)\.amazonaws\.com(?:\.cn)?",
                                endpoint.hostname)
        self.region = regional[1] if regional else "us-east-1"
        self.bucket = config["bucket"]
        self.prefix = prefix + "/"
        self.names = [config[key] for key in fields[3:]]
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def credentials(self):
        values = []
        for name in self.names:
            value = sp.check_output(["secret", name], stdin=sp.DEVNULL, stderr=sp.DEVNULL,
                                    timeout=3).strip()
            if not re.fullmatch(rb"[!-~]{1,256}", value) or b"," in value:
                raise ValueError("invalid sync credentials")
            values.append(value)
        return values

    def request(self, credentials, method, key="", query=None, data=None, *, conditions=None, metadata=False):
        key_id, secret = credentials
        uri = "/" + s3_quote(self.bucket) + ("/" + "/".join(map(s3_quote, key.split("/"))) if key else "")
        query = "&".join(f"{k}={v}" for k, v in sorted(
            (s3_quote(k), s3_quote(v)) for k, v in (query or {}).items()))
        date = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        headers = {"host": self.host, "x-amz-content-sha256": sha(data or b""), "x-amz-date": date}
        headers = dict(sorted((headers | (conditions or {})).items()))
        signed = ";".join(headers)
        canonical = "\n".join((method, uri, query, *(f"{k}:{v}" for k, v in headers.items()),
                               "", signed, headers["x-amz-content-sha256"]))
        scope = f"{date[:8]}/{self.region}/s3/aws4_request"
        message = "\n".join(("AWS4-HMAC-SHA256", date, scope, sha(canonical.encode())))
        signing_key = b"AWS4" + secret
        for part in scope.split("/"):
            signing_key = hmac.digest(signing_key, part.encode(), "sha256")
        signature = hmac.digest(signing_key, message.encode(), "sha256").hex()
        headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={key_id.decode()}/{scope}, "
                                    f"SignedHeaders={signed}, Signature={signature}")
        request = urllib.request.Request("https://" + self.host + uri + ("?" + query if query else ""),
                                         data=data, headers=headers, method=method)
        with self.opener.open(request, timeout=4) as response:
            body = response.read(MAX_SYNC + 1)
            if len(body) > MAX_SYNC:
                raise ValueError("oversized response")
            return (body, response.headers) if metadata else body

    def layout(self, key):
        if key.startswith(self.prefix):
            parts = key[len(self.prefix):].split("/")
            if (len(parts) == 3 and PROJECT_ID.fullmatch(parts[0]) and JOB_ID.fullmatch(parts[1])
                    and parts[2] in SYNC_NAMES):
                return tuple(parts)

    def objects(self, credentials):
        query = {"list-type": "2", "prefix": self.prefix}
        seen = set()
        while True:
            body = self.request(credentials, "GET", query=query)
            if b"<!" in body.replace(b"\x00", b""):
                raise ValueError("invalid listing")
            xml = ET.fromstring(body.decode("utf-8"))
            if xml.tag.split("}")[-1] != "ListBucketResult":
                raise ValueError("invalid listing")
            for item in xml.findall("{*}Contents"):
                key = item.findtext("{*}Key") or ""
                if self.layout(key):
                    yield key, timestamp(item.findtext("{*}LastModified"))
            if xml.findtext("{*}IsTruncated") != "true":
                return
            token = xml.findtext("{*}NextContinuationToken")
            if not token or token in seen:
                raise ValueError("invalid listing pagination")
            seen.add(token)
            query["continuation-token"] = token

    def prune(self, credentials):
        # Use a shared lease so all machines using this prefix prune at most once a day.
        marker = self.prefix + ".prune"
        current = time.time()
        try:
            body, headers = self.request(credentials, "GET", marker, metadata=True)
            if float(body) > current - 86400:
                return
            etag = headers.get("ETag")
            if not etag:
                raise ValueError("missing pruning marker ETag")
            condition = {"if-match": etag}
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            condition = {"if-none-match": "*"}
        try:
            self.request(credentials, "PUT", marker, data=str(current).encode(), conditions=condition)
        except urllib.error.HTTPError as error:
            if error.code in (409, 412):
                return
            raise
        groups = {}
        for key, modified in self.objects(credentials):
            groups.setdefault(key.rsplit("/", 1)[0], {})[key] = modified
        for group in groups.values():
            if max(group.values()) < current - 30 * 86400:
                for key in sorted(group, key=lambda key: not key.endswith("/result.json")):
                    self.request(credentials, "DELETE", key)

    def manifest(self, credentials, key):
        data = json.loads(self.request(credentials, "GET", key))
        project, job_id, _ = self.layout(key)
        if (not isinstance(data, dict) or data.get("id") != job_id or data.get("project") != project
                or data.get("tool") not in ALL_TOOLS or data.get("state") not in ("running", "finished")
                or not isinstance(data.get("machine"), str) or not 0 < len(data["machine"]) <= 255
                or not isinstance(data.get("base"), str) or not COMMIT.fullmatch(data["base"])
                or not isinstance(data.get("remote"), str) or len(data["remote"]) > 4096
                or clean_remote(data["remote"]) != data["remote"] or not data["remote"]
                or type(data.get("writable")) is not bool or type(data.get("short")) is not bool
                or not isinstance(data.get("files"), dict)
                or any(name not in SYNC_FILES or not re.fullmatch(r"[0-9a-f]{64}", digest)
                       for name, digest in data["files"].items())):
            raise ValueError("invalid remote job metadata")
        return data


def clean_remote(remote):
    """The address without any sign-in, the same for an SSH and an HTTPS clone of one repository."""
    if "://" in remote:
        url = urllib.parse.urlsplit(remote)
        if url.scheme not in ("https", "http", "ssh", "git") or not url.hostname:
            return ""
        host = url.hostname.lower()
        if ":" in host:
            host = f"[{host}]"
        scheme = url.scheme if url.port else "https"
        host, path = f"{scheme}://{host}" + (f":{url.port}" if url.port else ""), url.path
    else:
        match = re.fullmatch(r"(?:[^@/:\s]+@)?([A-Za-z0-9.-]+):([^?#\s]+)", remote)
        if not match:
            return ""
        host, path = "https://" + match[1].lower(), "/" + match[2].lstrip("/")
    return host + path.rstrip("/").removesuffix(".git")


def origin(root):
    try:
        return clean_remote(os.fsdecode(git(root, "config", "--get", "remote.origin.url").rstrip(b"\n")))
    except (sp.CalledProcessError, ValueError):
        return ""


def safe_path(name):
    return all(part and part not in (".", "..") and part.lower() != ".git"
               and "\\" not in part and ":" not in part
               and not any(fnmatch.fnmatchcase(part.lower(), pattern)
                           for pattern in SECRET_LOOKING)
               for part in name.split("/"))


def regular_path(root, name):
    if not safe_path(name):
        return False
    path = root
    parts = name.split("/")
    for index, part in enumerate(parts):
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            return True
        if index < len(parts) - 1:
            if not stat.S_ISDIR(info.st_mode):
                return False
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_SYNC:
            return False
    return True


def ignored_path(root, name):
    return sp.run(["git", "-C", str(root), "check-ignore", "--no-index", "--", name],
                  stdout=sp.DEVNULL, stderr=sp.DEVNULL).returncode != 1


def sync_patch(root, base):
    tracked = set(diff(root, base, "--name-only", "-z").split(b"\0")) - {b""}
    new = set(git(root, "ls-files", "-z", "--others", "--exclude-standard").split(b"\0")) - {b""}
    # An index is unnecessary. Literal pathspecs also handle unusual filenames.
    chunks = bytearray()
    excluded = False
    for raw in sorted(tracked | new):
        name = os.fsdecode(raw)
        if not regular_path(root, name) or ignored_path(root, name):
            excluded = True
            continue
        if raw in tracked:
            chunk = git(root, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                        "--no-renames", "--binary", "--src-prefix=a/", "--dst-prefix=b/",
                        base, "--", name)
        else:
            proc = sp.run(["git", "-C", str(root), "diff", "--no-index", "--no-ext-diff",
                           "--binary", "--src-prefix=a/", "--dst-prefix=b/", "--", "/dev/null", name],
                          stdout=sp.PIPE, stderr=sp.DEVNULL, check=False)
            if proc.returncode != 1:
                raise ValueError("could not diff new file")
            chunk = proc.stdout
        if invalid_patch_headers(chunk) or len(chunks) + len(chunk) > MAX_SYNC:
            excluded = True
            continue
        chunks.extend(chunk)
    if excluded:
        say("sync omitted ignored, secret-looking, unsafe or oversized changes")
    return bytes(chunks)


def invalid_patch_headers(patch):
    return any(line.startswith((b"rename ", b"copy ", b"diff --cc ", b"diff --combined "))
               or (line.startswith((b"old mode ", b"new mode ", b"new file mode ", b"deleted file mode "))
                   and line.rsplit(b" ", 1)[-1] not in (b"100644", b"100755"))
               or (line.startswith(b"index ") and not re.fullmatch(
                   rb"index [0-9a-f]+\.\.[0-9a-f]+(?: 100(?:644|755))?", line))
               for line in patch.split(b"\n"))


def inspect_patch(root, patch, path):
    if not patch:
        return []
    if invalid_patch_headers(patch) or not patch.startswith(b"diff --git "):
        raise Refusal("unsafe remote patch")
    try:
        stats = git(root, "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true", "apply", "--numstat", "-z", "--", str(path))
        names = [record.split(b"\t", 2)[2] for record in stats.rstrip(b"\0").split(b"\0")]
    except (sp.CalledProcessError, IndexError):
        raise Refusal("invalid remote patch") from None
    if not all(regular_path(root, os.fsdecode(name)) and not ignored_path(root, os.fsdecode(name))
               for name in names):
        raise Refusal("unsafe remote patch path")
    return names


SYNC_ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, ET.ParseError,
               sp.SubprocessError, http.client.HTTPException, RecursionError)


class JobSync:
    def __init__(self, sync, job, root, result):
        self.sync, self.job, self.root = sync, job, root
        self.result = result
        self.remote = origin(root)
        self.worker = None
        self.previous = None
        self.next_poll = 0
        self.stop = threading.Event()

    def publish(self, final):
        try:
            progress = self.read("notes/progress.md")
            digest = sha(progress) if progress is not None else None
            if not final and self.previous == (digest,):
                return
            base = self.result["base"]
            remote = self.remote
            if not base or not remote:
                raise ValueError("sync requires an origin and a base commit")
            project = sha(remote.encode())[:24]
            prefix = f"{self.sync.prefix}{project}/{self.job.name}/"
            files = {"changes.patch": sync_patch(self.root, base)}
            for name in SYNC_FILES[:-1]:
                data = progress if name == "progress.md" else self.read(name)
                if data is not None:
                    files[name] = data
            metadata = {key: self.result.get(key) for key in ("tool", "writable", "short", "start")}
            if final:
                metadata.update({key: self.result.get(key) for key in ("end", "exit_code", "stop_reason")})
            metadata.update(id=self.job.name, project=project, machine=socket.gethostname(),
                            base=base, remote=remote, state="finished" if final else "running",
                            files={name: sha(data) for name, data in files.items()})
            credentials = self.sync.credentials()
            for name, data in files.items():
                if self.stop.is_set():
                    return
                self.sync.request(credentials, "PUT", prefix + name, data=data)
            if not self.stop.is_set():
                self.sync.request(credentials, "PUT", prefix + "result.json",
                                  data=json.dumps(metadata).encode())
                self.previous = (digest,)
        except SYNC_ERRORS:
            say("job sync failed" + ("" if final else "; will retry at the next poll"))
            return
        if final and not self.stop.is_set():
            try:
                self.sync.prune(credentials)
            except SYNC_ERRORS:
                say("could not prune remote jobs")

    def poll(self):
        current = time.monotonic()
        if current < self.next_poll:
            return
        if self.worker is None or not self.worker.is_alive():
            self.next_poll = current + POLL
            self.worker = threading.Thread(target=self.publish, args=(False,), daemon=True)
            self.worker.start()

    def finish(self):
        # Leave the agent/check loop independent of storage latency. Bound exit wait.
        deadline = time.monotonic() + 8
        if self.worker is not None:
            self.worker.join(timeout=4)
            if self.worker.is_alive():
                self.stop.set()
                say("job sync timed out before final copy")
                return
        self.worker = threading.Thread(target=self.publish, args=(True,), daemon=True)
        self.worker.start()
        self.worker.join(timeout=max(0, deadline - time.monotonic()))
        if self.worker.is_alive():
            self.stop.set()
            say("final job sync or pruning timed out")

    def read(self, name):
        try:
            return sync_read(self.job / name)
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            say("sync omitted an unsafe or oversized job note")
            return None


NOTE_NAME = re.compile(r"jobs/\d{4}-\d{2}-\d{2}-[0-9a-f]{8}\.md")
PRIVATE_NOTE = re.compile(
    r"@|(?<![\w/])~?[/\\]|[A-Za-z]:[\\/]|"
    r"\b(?:secret|password|passwd|credential|bearer|token|api[ _-]?key|private[ _-]?key)\b|"
    r"-----BEGIN|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b|\b[A-Za-z0-9+/=_-]{32,}\b", re.I)


def note_tail(job):
    try:
        data = sync_read(job / "notes/progress.md")
    except (OSError, ValueError):
        return ""
    brief = set()
    with contextlib.suppress(OSError, ValueError):
        brief = {line.strip() for line in sync_read(job / "brief.md").decode(errors="replace").splitlines()
                 if line.strip()}
    lines = []
    block = False
    for line in data.decode("utf-8", errors="replace").splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            block = not block
        elif (not block and line.strip() not in brief and not line.startswith((" ", "\t", "+", "-", ">", "$"))
              and not PRIVATE_NOTE.search(line)
              and not any(fnmatch.fnmatchcase(word.lower(), pattern)
                          for word in re.findall(r"[.\w-]+", line) for pattern in SECRET_LOOKING)
              and not re.search(r"\b(?:diff --git|command output|stdout|stderr|traceback)\b", line, re.I)):
            lines.append(line)
    data = "\n".join(lines).encode()
    tail = data[-8191:]
    if len(data) > len(tail) and data[-8192:-8191] != b"\n":
        tail = tail.partition(b"\n")[2]
    return tail.decode("utf-8", errors="ignore")


class SharedNotes:
    def __init__(self, config):
        if (not isinstance(config, dict) or not isinstance(config.get("repo"), str)
                or not config["repo"] or not isinstance(config.get("branch"), str)
                or not COMPONENT.fullmatch(config["branch"])
                or config["branch"].endswith((".", ".lock")) or ".." in config["branch"]):
            raise Refusal("notes requires a local clone and a valid branch")
        self.repo = Path(config["repo"]).expanduser().resolve()
        self.ref = "refs/heads/" + config["branch"]

    def command(self, directory, env, deadline, *args, data=None):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        cmd = ["git", "-C", str(directory), "-c", "core.hooksPath=/dev/null", *args]
        with sp.Popen(cmd, env=env, stdin=sp.PIPE if data is not None else sp.DEVNULL,
                      stdout=sp.PIPE, stderr=sp.DEVNULL, start_new_session=True) as proc:
            try:
                output, _ = proc.communicate(data, timeout=remaining)
            except sp.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                raise
            if proc.returncode:
                raise sp.CalledProcessError(proc.returncode, cmd)
            return output

    def remote(self, git, temp):
        url = os.fsdecode(git(self.repo, "remote", "get-url", "origin").rstrip(b"\n"))
        if not urllib.parse.urlsplit(url).scheme and ":" not in url:
            url = str((self.repo / url).resolve())
        remote = git(temp, "ls-remote", "--symref", "--", url, "HEAD", self.ref)
        default = next((line[5:].split(b"\t")[0] for line in remote.splitlines()
                        if line.startswith(b"ref: ") and line.endswith(b"\tHEAD")), None)
        if default is None or default == self.ref.encode():
            raise ValueError("notes branch must differ from the remote default")
        return url

    def session(self, temp, deadline):
        env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        env.update(GIT_INDEX_FILE=str(temp / "index"), GIT_TERMINAL_PROMPT="0",
                   GIT_ASKPASS="/bin/false", SSH_ASKPASS="/bin/false", GCM_INTERACTIVE="never",
                   GIT_SSH_COMMAND="ssh -oBatchMode=yes",
                   GIT_AUTHOR_NAME="offload", GIT_COMMITTER_NAME="offload",
                   GIT_AUTHOR_EMAIL="offload", GIT_COMMITTER_EMAIL="offload")

        def git(directory, *args, data=None):
            return self.command(directory, env, deadline, *args, data=data)

        git(temp, "init", "--bare", "-q")
        return git

    def fetch(self, git, temp, url):
        if not git(temp, "ls-remote", "--refs", "--", url, self.ref):
            return b""
        git(temp, "fetch", "--no-tags", "--", url, self.ref)
        return git(temp, "rev-parse", "FETCH_HEAD").strip()

    def publish(self, pages, deadline):
        with tempfile.TemporaryDirectory(prefix="offload-notes-") as directory:
            temp = Path(directory)
            git = self.session(temp, deadline)
            for attempt in range(4):
                url = self.remote(git, temp)
                base = self.fetch(git, temp, url)
                git(temp, "read-tree", os.fsdecode(base) if base else "--empty")
                for name, page in pages.items():
                    blob = git(temp, "hash-object", "-w", "--stdin", data=page).strip()
                    git(temp, "update-index", "--add", "--cacheinfo", f"100644,{os.fsdecode(blob)},{name}")
                tree = os.fsdecode(git(temp, "write-tree").strip())
                parents = ["-p", os.fsdecode(base)] if base else []
                commit = os.fsdecode(git(temp, "commit-tree", tree, *parents, "-m", "Update job notes").strip())
                try:
                    git(temp, "push", "--", url, f"{commit}:{self.ref}")
                    return
                except sp.CalledProcessError:
                    if attempt == 3:
                        raise

    def list(self):
        deadline = time.monotonic() + 20
        with tempfile.TemporaryDirectory(prefix="offload-notes-") as directory:
            temp = Path(directory)
            git = self.session(temp, deadline)
            base = self.fetch(git, temp, self.remote(git, temp))
            if not base:
                return
            tree = os.fsdecode(base)
            names = git(temp, "ls-tree", "-rz", "--name-only", tree, "--", "jobs/").decode(errors="replace")
            names = [name for name in names.split("\0") if NOTE_NAME.fullmatch(name)]
            entries = []
            for name in names:
                page = git(temp, "show", f"{tree}:{name}").decode(errors="replace")
                start = next((line for line in page.splitlines() if line.startswith("Start: ")), "")
                entries.append((start, name, page))
            for _, _, page in sorted(entries, reverse=True)[:20]:
                print(page)


class SpaceNotes:
    """Job notes in a private bucket; an optional git branch keeps a backup copy."""
    FIELDS = ("endpoint", "bucket", "prefix", "key_id_secret", "key_secret_secret")

    def __init__(self, config):
        if not isinstance(config, dict) or set(config) - set(self.FIELDS) - {"backup"}:
            raise Refusal("notes takes endpoint, bucket, prefix, two secret names and an optional backup")
        self.space = Sync({key: config.get(key) for key in self.FIELDS})
        self.backup = SharedNotes(config["backup"]) if "backup" in config else None
        self.cached = None
        self.lock = threading.Lock()

    def credentials(self):
        """Read the key once per process and keep it in memory only: Bitwarden throttles quick repeats."""
        with self.lock:
            for pause in (1, 3, None):
                if self.cached is not None:
                    break
                try:
                    self.cached = self.space.credentials()
                except SYNC_ERRORS:
                    if pause is None:
                        raise
                    time.sleep(pause)
            return self.cached

    def check(self, deadline):
        if deadline - time.monotonic() <= 0:
            raise TimeoutError

    def publish(self, pages, deadline):
        failure = None
        try:
            credentials = self.credentials()
            for name, page in pages.items():
                if not NOTE_NAME.fullmatch(name):
                    raise ValueError("invalid note name")
                self.check(deadline)
                self.space.request(credentials, "PUT", self.space.prefix + name, data=page)
        except SYNC_ERRORS as error:
            failure = error
        if self.backup:
            try:
                self.backup.publish(pages, deadline)
            except SYNC_ERRORS + (RuntimeError,):
                say("could not update the job notes backup")
        if failure is not None:
            raise failure

    def list(self, limit=20):
        deadline = time.monotonic() + 20
        credentials = self.credentials()
        query = {"list-type": "2", "prefix": self.space.prefix + "jobs/"}
        found, seen = [], set()
        while True:
            self.check(deadline)
            body = self.space.request(credentials, "GET", query=query)
            if b"<!" in body.replace(b"\x00", b""):
                raise ValueError("invalid listing")
            xml = ET.fromstring(body.decode("utf-8"))
            if xml.tag.split("}")[-1] != "ListBucketResult":
                raise ValueError("invalid listing")
            for item in xml.findall("{*}Contents"):
                key = item.findtext("{*}Key") or ""
                if key.startswith(self.space.prefix) and NOTE_NAME.fullmatch(key[len(self.space.prefix):]):
                    found.append((timestamp(item.findtext("{*}LastModified")), key))
            if xml.findtext("{*}IsTruncated") != "true":
                break
            token = xml.findtext("{*}NextContinuationToken")
            if not token or token in seen:
                raise ValueError("invalid listing pagination")
            seen.add(token)
            query["continuation-token"] = token
        entries = []
        for _, key in sorted(found, reverse=True)[:limit * 2]:
            self.check(deadline)
            page = self.space.request(credentials, "GET", key)[:MAX_NOTE_PAGE].decode(errors="replace")
            start = next((line for line in page.splitlines() if line.startswith("Start: ")), "")
            entries.append((start, key, page))
        for _, _, page in sorted(entries, reverse=True)[:limit]:
            print(page)


def notes_store(config):
    return SpaceNotes(config) if isinstance(config, dict) and "bucket" in config else SharedNotes(config)


def note_page(job, result):
    started = result["start"]
    name = f"jobs/{started[:10]}-{job.name[:8]}.md"
    project = Path(result["cwd"]).name
    model = result["model"]
    project = project if not PRIVATE_NOTE.search(project) else "[omitted]"
    model = model if COMPONENT.fullmatch(model) and not PRIVATE_NOTE.search(model) else "[omitted]"
    fields = {"Job": job.name, "Tool": result["tool"], "Model": model,
              "Project": json.dumps(project), "Start": started, "End": result.get("end"),
              "State": "handed off" if result.get("continued_by") else result["stop_reason"],
              "Waiting for": result.get("waiting_for"), "Parent job": result.get("parent")}
    metadata = "\n".join(f"{key}: {value or '-'}" for key, value in fields.items())
    return name, f"# Offload job\n\n{metadata}\n\n## Progress\n\n{note_tail(job)}\n".encode()


class Offload:
    def __init__(self):
        self.home = Path.home().resolve()
        self.state = self.home / ".local/state/offload"
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.state.resolve() != self.state or self.state.stat().st_mode & 0o077:
            raise Refusal("offload state must be a private directory")
        path = self.home / ".config/offload/config.json"
        self.config = load(path) if path.exists() else {}
        self.sync = Sync(self.config["sync"]) if "sync" in self.config else None
        self.auto_handoff = self.config.get("auto_handoff", False)
        if type(self.auto_handoff) is not bool:
            raise Refusal("auto_handoff must be a boolean")
        self.notes = notes_store(self.config["notes"]) if "notes" in self.config else None
        self.env = env_for_job()
        self.buffers = {tool: DEFAULT | self.config.get("buffers", {}).get(tool, {}) for tool in TOOLS}
        for tool in TOOLS:
            for key, value in self.buffers[tool].items():
                if key not in DEFAULT or not isinstance(value, (int, float)) or not 0 <= value <= 100:
                    raise Refusal(f"invalid {tool} buffer {key}")
        self.buffers["kimi"]["monthly"] = min(self.buffers["kimi"]["monthly"], 80)
        deepseek = self.config.get("deepseek", {})
        if not isinstance(deepseek, dict):
            raise Refusal("deepseek must be an object")
        self.deepseek = {"overflow": False, "command": "~/.local/state/deepseek/run.sh",
                         "model": "deepseek-flash", "min_balance_usd": 1.0, "start_until": None} | deepseek
        if (type(self.deepseek["overflow"]) is not bool or self.deepseek["model"] not in DEEPSEEK_MODELS
                or not isinstance(self.deepseek["min_balance_usd"], (int, float))):
            raise Refusal("invalid deepseek settings")
        self.lean_until = None
        if self.deepseek["start_until"] is not None:
            try:
                self.lean_until = dt.datetime.fromisoformat(self.deepseek["start_until"])
            except (TypeError, ValueError):
                pass
            if self.lean_until is None or self.lean_until.tzinfo is None:
                raise Refusal("deepseek.start_until must be a date and time with a time zone")
        self.deepseek["command"] = str(Path(self.deepseek["command"]).expanduser())

    def publish_notes(self, job, result, prior_worker=None, wait=False, previous=None):
        if not self.notes:
            return None
        deadline = time.monotonic() + 20

        def publish():
            try:
                if prior_worker:
                    prior_worker.join(timeout=max(0, deadline - time.monotonic()))
                pages = dict([note_page(job, result)])
                if previous:
                    pages.update([note_page(*previous)])
                self.notes.publish(pages, deadline)
            except SYNC_ERRORS + (RuntimeError,):
                say("could not publish shared job notes")

        worker = threading.Thread(target=publish, daemon=True)
        worker.start()
        if wait:
            worker.join(timeout=max(0, deadline - time.monotonic()))
        return worker

    def quota(self, tool):
        if tool == OVERFLOW:  # pay-per-use: capped by its prepaid balance (overflow_ready), not by windows
            return {}
        return quota(tool, self.home, self.env)

    def balance(self):
        try:
            out = sp.run([self.deepseek["command"], "--balance"], env=self.env, stdout=sp.PIPE,
                         stderr=sp.DEVNULL, timeout=30, check=True).stdout
            return float(out.decode().strip())
        except (OSError, ValueError, sp.SubprocessError):
            return None

    def overflow_ready(self, cwd, root):
        """None when DeepSeek may finish a job here, else the reason it may not."""
        if not self.deepseek["overflow"]:
            return "DeepSeek overflow is off (deepseek.overflow)"
        if reason := self.location(OVERFLOW, cwd, root):
            return reason
        if not os.access(self.deepseek["command"], os.X_OK):
            return "DeepSeek runner not found"
        balance = self.balance()
        if balance is None:
            return "DeepSeek balance unknown"
        if balance < self.deepseek["min_balance_usd"]:
            return f"DeepSeek balance ${balance:.2f} is below ${self.deepseek['min_balance_usd']:.2f}"
        return None

    def allowed(self, tool, root):
        if tool in SANDBOXED and root not in {
            Path(path).expanduser().resolve() for path in self.config.get("kimi_projects", [])
        }:
            return f"{'Kimi' if tool == 'kimi' else 'DeepSeek'} is not allowed in this folder (configure kimi_projects)"
        return None

    def location(self, tool, cwd, root, sandboxed=False):
        if tool not in SANDBOXED and not sandboxed:
            return None
        # Match the sandbox's nearest .git boundary as well as Git's worktree root.
        sandbox_root = next((p for p in (cwd, *cwd.parents) if (p / ".git").exists()), cwd)
        if cwd.resolve() != cwd or cwd != root or sandbox_root != root:
            return f"{'Kimi' if tool != OVERFLOW else 'DeepSeek'} requires an exact listed project folder"
        return self.allowed(tool if tool in SANDBOXED else "kimi", cwd)

    def signed_in(self, tool):
        if tool == OVERFLOW:
            return os.access(self.deepseek["command"], os.X_OK)
        if tool == "kimi":
            return kimi_subscription(self.home)
        try:
            check = sp.run(["codex", *AUTH, "login", "status"], env=self.env,
                           stdout=sp.PIPE, stderr=sp.STDOUT, timeout=10)
            return check.returncode == 0 and b"chatgpt" in check.stdout.lower()
        except (OSError, sp.TimeoutExpired):
            return False

    def pace_bias(self, cwd, root, sandboxed, readings):
        """Kimi first in a folder Kimi may work in: always (kimi_first, the default), or else only while Codex's
        weekly use is over pace (pace_routing). Other folders are left alone."""
        if self.location("kimi", cwd, root, sandboxed):
            return False
        if self.config.get("kimi_first", True) is True:
            say("Kimi first for this folder (kimi_first)")
            return True
        if self.config.get("pace_routing", True) is not True:
            return False
        readings["codex"] = self.quota("codex")
        if over_pace(readings["codex"]):
            say(describe_pace("codex", readings["codex"]) + "; trying Kimi first")
            return True
        return False

    def select(self, target, root, short, model=None, cwd=None, fallback=False, sandboxed=False, selection=None,
               bias=False):
        preferred = ("kimi" if model in KIMI_MODELS else "codex") if model else self.config.get("preferred", "codex")
        if preferred not in TOOLS:
            raise Refusal("preferred must be codex or kimi")
        choices = (preferred, other(preferred)) if target == "auto" else (target,)
        if fallback:
            choices = ("codex", "kimi")
        cached = {}
        biased = (bias and model is None and "kimi" in choices and len(choices) == 2
                  and self.pace_bias(cwd or root, root, sandboxed, cached))
        if biased:
            choices = ("kimi", "codex")
        refusals = []
        quota_refusal = codex_blocked = False
        for tool in choices:
            if reason := self.location(tool, cwd or root, root, sandboxed):
                refusals.append(reason)
                if fallback and tool == "codex":
                    break
                continue
            if not self.signed_in(tool):
                refusals.append(f"{tool} requires a subscription sign-in")
                if fallback and tool == "codex":
                    break
                continue
            # DeepSeek has no usage windows; its prepaid balance is checked in overflow_ready.
            readings = {} if tool == OVERFLOW else cached.pop(tool, None) or self.quota(tool)
            if any(value is None for value in readings.values()):
                say(describe(tool, readings))
            if tool != OVERFLOW and blocked(readings, self.buffers[tool]):
                quota_refusal = True
                codex_blocked |= tool == "codex"
                refusals.append(describe(tool, readings))
                if tool == "kimi" and biased and self.lean_until and dt.datetime.now(dt.timezone.utc) < self.lean_until:
                    if (reason := self.overflow_ready(cwd or root, root)) is None:
                        say(f"Kimi is at its buffer; DeepSeek starts this job (until {self.lean_until:%Y-%m-%d}, pay-per-use)")
                        if selection is not None:
                            selection.update(switched=False, pace=False)
                        return OVERFLOW
                    say(f"DeepSeek can't start it: {reason}")
            elif tool == "kimi" and not short and any(value is None for value in readings.values()):
                quota_refusal = True
                refusals.append(f"{describe(tool, readings)}; Kimi requires --short when quota is unknown")
            else:
                if selection is not None:
                    selection["switched"] = (not biased and ((target == "auto" and tool != preferred)
                                                             or (fallback and tool == "kimi")))
                    selection["pace"] = biased and tool == "kimi"
                return tool
        error = Refusal("\n".join(refusals), 75 if target == "auto" or quota_refusal else 1)
        error.waiting_for = "codex" if codex_blocked or "kimi" in choices else None
        raise error

    def start(self, opts, cwd, root, brief, task, parent=None):
        handoff = self.auto_handoff if opts.handoff is None else opts.handoff
        fallback = opts.to is None and handoff and self.auto_handoff
        sandboxed = getattr(opts, "sandboxed_check", False) and bool(opts.check)
        # With kimi_first, a start without --to tries both tools (Kimi first where it may work).
        target = opts.to or ("auto" if self.config.get("kimi_first", True) is True else "codex")
        job = self.state / uuid.uuid4().hex
        selection = {}
        try:
            bias = opts.to in (None, "auto") and not parent
            tool = self.select(target, root, opts.short, opts.model, cwd, fallback, sandboxed, selection, bias)
        except Refusal as error:
            if getattr(error, "waiting_for", None):
                job.mkdir(mode=0o700)
                result = dict(tool=target if target != "auto" else "codex",
                              model=opts.model or "default", start=now(), end=now(),
                              stop_reason="start refused", cwd=str(cwd), root=str(root),
                              exit_code=error.code, parent=parent, waiting_for="codex")
                save(job / "result.json", result)
                self.publish_notes(job, result, wait=True)
            raise
        automatic = handoff and not parent and not selection["switched"]
        model = opts.model
        if (target == "auto" or fallback) and model and (model in KIMI_MODELS) != (tool == "kimi"):
            model = None
        if tool == "kimi" and model is None:
            model = KIMI_DEFAULT
        if tool == OVERFLOW and model not in DEEPSEEK_MODELS:
            model = self.deepseek["model"]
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
                      writable=opts.write, check_command=opts.check, sandboxed_check=tool in SANDBOXED or getattr(opts, "sandboxed_check", False), short=opts.short, parent=parent)
        for filename in ("log", "stderr.log"):
            (job / filename).touch()
        save(job / "result.json", result)
        previous_note = None
        if parent:
            previous = self.state / parent
            prior = load(previous / "result.json")
            prior["continued_by"] = job.name
            save(previous / "result.json", prior)
            previous_note = (previous, prior)
        initial_notes = self.publish_notes(job, result.copy(), previous=previous_note)
        say(f"job {job.name} ({tool})")
        args = arguments(tool, model, cwd, opts.write, job, self.deepseek["command"])
        start_clock = time.monotonic()
        deadline = start_clock + SHORT if opts.short else None
        if tool == "codex" and not opts.write:
            note = ("Throughout the job emit standalone assistant messages starting with OFFLOAD PROGRESS "
                    "on its own line. The runner saves these to progress.md.")
        else:
            path = "/run/offload/progress.md" if tool in SANDBOXED else str(job / "notes/progress.md")
            note = f"Update {json.dumps(path)} as you work, before starting each major step."
        if self.notes:
            note += " Shared progress should contain summary prose only. Omit the brief, paths, commands, output, and private data."
        prompt = (note + " Record what is done, what you decided and why, what is left, and how to check.\n"
                  "The host runs any requested check separately. Use its exit status when given.\n\n" + task)

        env = self.env | {"OFFLOAD_PROJECT": str(root)}
        sync_job = JobSync(self.sync, job, root, result) if self.sync else None

        def limits():
            readings = self.quota(tool)
            if tool != OVERFLOW and blocked(readings, self.buffers[tool], running=True):
                say(describe(tool, readings))
                return "usage limit reached"
            if any(value is None for value in readings.values()):
                say(describe(tool, readings))
                if tool == "kimi" and time.monotonic() >= start_clock + SHORT:
                    return "Kimi usage unknown after five minutes"
            return None

        def poll():
            if sync_job:
                sync_job.poll()
            return limits()

        code, stop = 1, "runner failed"
        try:
            for attempt in range(4):
                if reason := self.location(tool, cwd, root, sandboxed):
                    raise Refusal(reason)
                code, reason = run_agent(args, prompt, cwd, env, job, result, poll, deadline)
                stop = reason or ("completed" if code == 0 else "agent failed")
                if not opts.check:
                    break
                output = job / f"check-{attempt + 1}.log"
                if result["sandboxed_check"] and (reason := self.location("kimi", cwd, root)):
                    raise Refusal(reason)
                check_code = run_check(opts.check, cwd, env, output, deadline, result["sandboxed_check"])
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
        except Refusal as error:
            code, stop = error.code, "runner refused"
            raise
        finally:
            save(job / "ending.json", snapshot(root))
            result.update(end=now(), stop_reason=stop, exit_code=code)
            if stop == "usage limit reached" and (tool == "codex" or fallback or parent):
                result["waiting_for"] = "codex"
            save(job / "result.json", result)
            if previous_note and stop != "runner refused":
                prior.pop("waiting_for", None)
                save(previous / "result.json", prior)
            self.publish_notes(job, result, prior_worker=initial_notes, wait=True, previous=previous_note)
            if sync_job:
                sync_job.finish()
        if stop == "usage limit reached":
            target = other(tool)
            if self.location(target, cwd, root) is None:
                say(f"offload handoff {job.name} --to {target}")
            if automatic:
                try:
                    return self.handoff(job.name, target, False, locked=True)
                except Refusal as error:
                    say(str(error))
            # Subscriptions first: DeepSeek (pay-per-use) finishes only when the other tool can't take over.
            if handoff and tool != OVERFLOW:
                if (reason := self.overflow_ready(cwd, root)) is None:
                    say(f"{tool} reached its usage buffer and {target} can't take over; "
                        "DeepSeek finishes the job (pay-per-use)")
                    try:
                        return self.handoff(job.name, OVERFLOW, False, locked=True)
                    except Refusal as error:
                        say(str(error))
                elif self.deepseek["overflow"]:
                    say(f"DeepSeek can't finish it: {reason}")
        return code if code >= 0 else 128 - code

    def handoff(self, job_id, target, yes, locked=False, short=False):
        if len(job_id) != 32 or any(c not in "0123456789abcdef" for c in job_id):
            raise Refusal("invalid job ID")
        job = self.state / job_id
        if not (job / "result.json").is_file():
            raise Refusal("unknown job ID")
        result = load(job / "result.json")
        root, cwd = Path(result["root"]), Path(result["cwd"])
        with (contextlib.nullcontext() if locked else lock(self.state, root)), lock(self.state, job):
            result = load(job / "result.json")
            if result.get("applied") is False:
                raise Refusal("apply this job with offload pull --yes before handoff")
            if result.get("stop_reason") == "start refused":
                raise Refusal("the first job did not start")
            if not result["end"]:
                raise Refusal("the first job is still running or has no recorded end")
            if result["tool"] == target:
                raise Refusal("handoff must use the other tool")
            if reason := self.location(target, cwd, root):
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
            previous_handoff = read_notes(job / "handoff.md") if result.get("imported_from") else ""
            context = f"\n# Prior handoff\n\n{previous_handoff}\n" if previous_handoff else ""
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

    def remote(self):
        if self.sync is None:
            raise Refusal("job sync is disabled")
        return self.sync

    def remote_jobs(self):
        sync = self.remote()
        try:
            credentials = sync.credentials()
            jobs = []
            for key, modified in sync.objects(credentials):
                if key.endswith("/result.json"):
                    try:
                        jobs.append((modified, sync.manifest(credentials, key)))
                    except SYNC_ERRORS:
                        say("skipped unreadable remote job")
            for modified, data in sorted(jobs, key=lambda item: item[0], reverse=True):
                date = dt.datetime.fromtimestamp(modified, dt.timezone.utc).isoformat(timespec="microseconds")
                print(data["id"], data["project"], json.dumps(data["machine"]),
                      data["tool"], data["state"], date)
            self.prune_remote(credentials)
        except SYNC_ERRORS:
            raise Refusal("could not list remote jobs") from None

    def prune_remote(self, credentials):
        try:
            self.sync.prune(credentials)
        except SYNC_ERRORS:
            say("could not prune remote jobs")

    def pull(self, job_id, directory, yes):
        if not JOB_ID.fullmatch(job_id):
            raise Refusal("invalid job ID")
        sync = self.remote()
        cwd = Path(directory).resolve(strict=True)
        root = folder(cwd)
        job = self.state / job_id
        with lock(self.state, root), lock(self.state, job):
            try:
                credentials = sync.credentials()
                matches = [(key, modified) for key, modified in sync.objects(credentials)
                           if sync.layout(key)[1:] == (job_id, "result.json")]
                if len(matches) != 1:
                    raise Refusal("remote job ID is missing or ambiguous")
                key, modified = matches[0]
                data = sync.manifest(credentials, key)
                if data["state"] == "running":
                    if modified >= time.time() - 1800:
                        raise Refusal("remote job is still running")
                    if not yes:
                        raise Refusal("remote job is stale but still marked running. Use --yes to continue")
                remote, base = origin(root), data["base"]
                if (cwd != root or not cwd.is_dir() or not remote or remote != data["remote"]
                        or sha(remote.encode())[:24] != data["project"]):
                    raise Refusal("working folder must be a clone of the job's origin")
                try:
                    git(root, "cat-file", "-e", base + "^{commit}")
                except sp.CalledProcessError:
                    raise Refusal("working folder does not have the job's base commit") from None
                if os.path.lexists(job):
                    if (job.is_symlink() or not job.is_dir() or job.stat().st_mode & 0o077
                            or not (job / "notes").is_dir() or (job / "notes").is_symlink()):
                        raise Refusal("job ID is already present in the local store")
                    existing = json.loads(sync_read(job / "result.json"))
                    if existing.get("imported_from") != remote or existing.get("root") != str(root):
                        raise Refusal("job ID is already present in the local store")
                    if existing.get("applied") and not yes:
                        raise Refusal("job is already available for local handoff")
                files = {}
                prefix = key.rsplit("/", 1)[0] + "/"
                for name, digest in data["files"].items():
                    content = sync.request(credentials, "GET", prefix + name)
                    if sha(content) != digest:
                        raise Refusal("remote job changed during download. Try again")
                    files[name] = content
                if "changes.patch" not in files:
                    raise Refusal("remote job is missing its patch")
                fresh = sync.manifest(credentials, key)
                if fresh != data:
                    raise Refusal("remote job changed during download. Try again")
            except SYNC_ERRORS:
                raise Refusal("could not fetch or validate remote job") from None

            with tempfile.TemporaryDirectory(dir=self.state) as temporary:
                staging = Path(temporary)
                patch = files["changes.patch"]
                path = staging / "changes.patch"
                private_write(path, patch)
                names = inspect_patch(root, patch, path)
                print("Changed files:\n" + (listed_paths(b"\0".join(names)) or "(none)"), flush=True)
                before = snapshot(root)
                applied = not patch
                if yes:
                    if git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all",
                           "--ignore-submodules=none"):
                        raise Refusal("working tree must be clean to apply the remote patch")
                    if patch:
                        try:
                            git(root, "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true", "apply", "--check", "--", str(path))
                            git(root, "-c", "core.protectHFS=true", "-c", "core.protectNTFS=true", "apply", "--", str(path))
                        except sp.CalledProcessError:
                            raise Refusal("remote patch failed to apply cleanly") from None
                        applied = True
                incoming = staging / "job"
                incoming.mkdir(mode=0o700)
                (incoming / "notes").mkdir(mode=0o700)
                for name in SYNC_FILES:
                    if name in files or name == "brief.md":
                        private_write(incoming / name, files.get(name, b""))
                private_write(incoming / "notes/progress.md", files.get("progress.md", b""))
                result = dict(tool=data["tool"], writable=data["writable"], short=data["short"],
                              start=dt.datetime.fromtimestamp(modified, dt.timezone.utc).isoformat(),
                              end=now(), stop_reason="imported " + data["state"] + " snapshot",
                              base=base, cwd=str(cwd), root=str(root), check=None, check_command=None,
                              sandboxed_check=data["tool"] == "kimi", imported_from=remote, applied=applied)
                save(incoming / "starting.json", before)
                save(incoming / "ending.json", snapshot(root) if applied else before)
                save(incoming / "result.json", result)
                if job.exists():
                    for path in incoming.iterdir():
                        if path.name not in ("notes", "result.json"):
                            os.replace(path, job / path.name)
                    for name in ("progress.md", "handoff.md"):
                        if name not in files:
                            (job / name).unlink(missing_ok=True)
                    os.replace(incoming / "notes/progress.md", job / "notes/progress.md")
                    os.replace(incoming / "result.json", job / "result.json")
                else:
                    incoming.rename(job)
            if not applied:
                say("run pull with --yes to apply the patch before handoff")
            self.prune_remote(credentials)


    def jobs(self):
        jobs = [(path.parent.name, load(path)) for path in self.state.glob("*/result.json")
                if len(path.parent.name) == 32]
        completed = {}
        for _, result in jobs:
            if result.get("stop_reason") == "completed" and result.get("exit_code") == 0:
                cwd = result["cwd"]
                completed[cwd] = max(completed.get(cwd, ""), result["end"])
        for job, result in sorted(jobs, key=lambda pair: pair[1]["start"], reverse=True)[:20]:
            state = result["stop_reason"]
            if result.get("waiting_for") == "codex" and completed.get(result["cwd"], "") <= result["end"]:
                state = "waiting for codex"
            print(job, result["start"], result["tool"], state, json.dumps(result["cwd"]))


def other(tool):
    return "kimi" if tool == "codex" else "codex"


def main(argv):
    if os.environ.get("OFFLOAD_ACTIVE"):
        raise Refusal("already inside an offloaded job")
    parser = argparse.ArgumentParser(prog="offload")
    if argv[:1] == ["handoff"] and len(argv) > 1:
        parser.prog = "offload handoff"
        parser.add_argument("id")
        parser.add_argument("--to", choices=ALL_TOOLS, required=True)
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--short", action="store_true", help="limit the continuation to five minutes")
        opts = parser.parse_args(argv[1:])
        return Offload().handoff(opts.id, opts.to, opts.yes, short=opts.short)
    if argv[:1] == ["pull"]:
        parser.prog = "offload pull"
        parser.add_argument("id")
        parser.add_argument("-C", dest="directory", default=".")
        parser.add_argument("--yes", action="store_true")
        opts = parser.parse_args(argv[1:])
        Offload().pull(opts.id, opts.directory, opts.yes)
        return 0
    if argv == ["jobs", "--notes"]:
        notes = Offload().notes
        if not notes:
            raise Refusal("shared job notes are disabled")
        try:
            notes.list()
        except SYNC_ERRORS:
            raise Refusal("could not read shared job notes") from None
        return 0
    if argv == ["jobs", "--remote"]:
        Offload().remote_jobs()
        return 0
    if argv == ["jobs"]:
        Offload().jobs()
        return 0
    parser.add_argument("-w", dest="write", action="store_true", help="allow edits in the project")
    parser.add_argument("-C", dest="directory", default=".")
    parser.add_argument("-m", dest="model")
    parser.add_argument("--to", choices=(*ALL_TOOLS, "auto"))
    parser.add_argument("--short", action="store_true", help="limit this job to five minutes")
    parser.add_argument("--check", metavar="CMD")
    handoff = parser.add_mutually_exclusive_group()
    handoff.add_argument("--handoff", action="store_true", default=None,
                         help="switch tools once when a running job hits its limit")
    handoff.add_argument("--no-handoff", dest="handoff", action="store_false")
    parser.add_argument("--limits", action="store_true")
    parser.add_argument("task", nargs="?", help="task text, or - to read from stdin")
    opts = parser.parse_args(argv)
    app = Offload()
    if opts.limits:
        for tool in TOOLS:
            readings = app.quota(tool)
            print(describe(tool, readings))
            if tool == "codex":
                print(describe_pace(tool, readings))
        if app.deepseek["overflow"]:
            balance = app.balance()
            print("deepseek overflow: on, balance " + (f"${balance:.2f}" if balance is not None else "unknown")
                  + f" (stops below ${app.deepseek['min_balance_usd']:.2f})")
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
