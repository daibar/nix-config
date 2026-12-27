"""Offline integration tests using stand-ins for both agents and bubblewrap."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import tempfile
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


offload = module("offload", "home-manager/codex/offload.py")
sandbox = module("sandbox", "home-manager/kimi/sandbox.py")
STAND_IN = r'''
import json, os, pathlib, subprocess, sys, time
args = sys.argv[1:]
if "app-server" in args:
    for line in sys.stdin:
        request = json.loads(line)
        if request["method"] == "initialize":
            print(json.dumps({"id": 0, "result": {}}), flush=True)
        if request["method"] == "account/rateLimits/read":
            print(json.dumps({"id": 1, "result": {"rateLimits": {
                "primary": {"usedPercent": 79, "windowDurationMins": 300, "resetsAt": 1},
                "secondary": {"usedPercent": 84, "windowDurationMins": 10080, "resetsAt": 2}
            }}}), flush=True)
elif "login" in args:
    print("Logged in using ChatGPT")
elif args == ["provider", "list"]:
    pass
elif args[:1] == ["--offload-check"]:
    with (pathlib.Path.home() / "sandboxed-checks").open("a") as record:
        record.write(args[1] + "\n")
    sys.exit(subprocess.call(["/bin/sh", "-c", args[1]]))
else:
    assert os.environ["OFFLOAD_ACTIVE"] == "1"
    assert "OPENAI_API_KEY" not in os.environ and "KIMI_API_KEY" not in os.environ
    prompt = sys.stdin.read()
    assert prompt and all("test brief" not in arg for arg in args)
    if "--offload-job" in args:
        assert args[-4:] == ["--prompt", "--stdin", "--output-format", "stream-json"]
        notes = (pathlib.Path.home() / ".local/state/offload" /
                 args[1] / "notes/progress.md")
        notes.write_text("Kimi made a decision.")
        print(json.dumps({"role": "assistant", "content": "Kimi answer"}), flush=True)
    else:
        assert args[-1] == "-"
        if "--add-dir" in args:
            notes = pathlib.Path(args[args.index("--add-dir") + 1]) / "progress.md"
            notes.write_text("Codex made a decision.")
        else:
            print(json.dumps({"type": "item.completed", "item": {
                "type": "agent_message", "text": "OFFLOAD PROGRESS\nCodex made a decision."
            }}), flush=True)
        print(json.dumps({"type": "item.completed", "item": {
            "type": "agent_message", "text": "Codex answer"}}), flush=True)
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 7}}), flush=True)
    if "fix the failure" in prompt.lower() and "retry marker" in prompt:
        pathlib.Path("passed").touch()
    if "wait for cutoff" in prompt and "--offload-job" not in args:
        pathlib.Path("worker").write_text(str(os.getpid()))
        time.sleep(30)
'''


class Jobs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.home = self.path / "home"
        self.project = self.path / "odd project\n"
        self.bin = self.path / "bin"
        self.project.mkdir()
        self.bin.mkdir()
        subprocess.run(["git", "init", "-q", self.project], check=True)
        for name in ("codex", "kimi"):
            self.executable(name, STAND_IN)
        config = self.home / ".config/offload/config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"kimi_projects": [str(self.project)], "preferred": "kimi"}))
        creds = self.home / ".kimi-code/credentials/kimi-code.json"
        creds.parent.mkdir(parents=True)
        creds.write_text(json.dumps({"access_token": "test-token", "expires_at": 1}))
        (creds.parent.parent / "config.toml").write_text(
            '[providers."managed:kimi-code"]\ntype = "kimi"\napi_key = ""\noauth = { key = "oauth/kimi-code" }\n')
        env = patch.dict(os.environ, HOME=str(self.home), PATH=f"{self.bin}:{os.environ['PATH']}",
                         OPENAI_API_KEY="dummy", KIMI_API_KEY="dummy")
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("OFFLOAD_ACTIVE", None)
        self.app = offload.Offload()
        self.good = {tool: dict.fromkeys(offload.WINDOWS[tool], (5, "tomorrow"))
                     for tool in offload.TOOLS}

    def executable(self, name, source):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n" + source)
        path.chmod(0o700)
        return path

    def opts(self, tool="codex", **overrides):
        return argparse.Namespace(**(dict(to=tool, model=None, write=True, check=None,
                                          short=False, handoff=False) | overrides))

    def start(self, opts, brief="test brief"):
        with offload.lock(self.app.state, self.project), contextlib.redirect_stdout(io.StringIO()):
            return self.app.start(opts, self.project, self.project, brief, brief)

    def latest(self, tool):
        return next(path.parent for path in self.app.state.glob("*/result.json")
                    if offload.load(path)["tool"] == tool)

    def test_arguments_and_codex_rpc(self):
        args = offload.arguments("codex", "example-model", self.project, False, self.path)
        self.assertEqual(args[args.index("--cd") + 1], str(self.project))
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        self.assertEqual(args[-3:], ["--model", "example-model", "-"])
        result = self.app.quota("codex")
        self.assertEqual(result["5h"][0], 79)
        self.assertEqual(result["weekly"][0], 84)
        with patch.object(offload.urllib.request, "build_opener") as opener:
            self.assertTrue(all(value is None for value in self.app.quota("kimi").values()))
            opener.assert_not_called()

    def test_source_entrypoint_stdin_and_job_list(self):
        command = ["bash", str(ROOT / "home-manager/codex/offload.sh")]
        completed = subprocess.run([*command, "-C", self.project, "-"], input="test brief from stdin",
                                   text=True, capture_output=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.strip(), "Codex answer")
        job = self.latest("codex")
        self.assertEqual((job / "brief.md").read_text(), "test brief from stdin")
        self.assertIn(job.name, subprocess.check_output([*command, "jobs"], text=True))
        self.assertIn("kimi 5h: unknown", subprocess.check_output([*command, "--limits"], text=True))

    def test_kimi_quota_response(self):
        path = self.home / ".kimi-code/credentials/kimi-code.json"
        path.write_text(json.dumps({"access_token": "test-token", "expires_at": time.time() + 100}))
        data = {"usages": {"limit_5h": {"used_ratio": 0.8, "reset_time": "a"},
                           "limit_month_total": {"used_ratio": 0.81, "reset_time": "b"},
                           "limit_month_code": {"used_ratio": 0.95, "reset_time": "c"}},
                "usage": {"limit": "1000", "remaining": "150", "resetTime": "d"}}
        with patch.object(offload.urllib.request, "build_opener") as opener:
            connection = opener.return_value.open
            connection.return_value = io.BytesIO(json.dumps(data).encode())
            result = self.app.quota("kimi")
            self.assertEqual(result, {"5h": (80, "a"), "weekly": (85, "d"),
                                      "monthly": (81, "b"), "monthly code": (95, "c")})
            self.assertEqual(connection.call_args.args[0].get_header("Authorization"),
                             "Bearer test-token")

    def test_buffer_edges_unknown_and_payment_refusal(self):
        with patch.object(self.app, "quota", side_effect=self.good.get):
            self.assertEqual(self.app.select("auto", self.project, False), "kimi")
            for window, edge in [("5h", 80), ("weekly", 85), ("monthly", 80)]:
                self.good["kimi"][window] = edge, "tomorrow"
                self.assertEqual(self.app.select("auto", self.project, False), "codex")
                self.good["kimi"][window] = edge - 0.01, "tomorrow"
                self.assertEqual(self.app.select("auto", self.project, False), "kimi")
                self.good["kimi"][window] = 5, "tomorrow"
            self.good["kimi"]["monthly"] = None
            self.assertEqual(self.app.select("auto", self.project, False), "codex")
            self.assertEqual(self.app.select("kimi", self.project, True), "kimi")
            self.good["codex"]["weekly"] = None
            self.assertEqual(self.app.select("codex", self.project, False), "codex")
            self.good["codex"]["5h"] = 80, "reset-a"
            self.good["kimi"]["monthly"] = 80, "reset-b"
            with self.assertRaisesRegex(offload.Refusal, "reset-b") as error:
                self.app.select("auto", self.project, False)
            self.assertEqual(error.exception.code, 75)
        self.assertFalse(offload.blocked({"5h": (94.99, None)}, offload.DEFAULT, running=True))
        self.assertTrue(offload.blocked({"5h": (95, None)}, offload.DEFAULT, running=True))
        config = self.home / ".kimi-code/config.toml"
        config.write_text(config.read_text() + 'api_key = "dummy"\n')
        self.assertFalse(self.app.signed_in("kimi"))

    def test_handoff_both_ways_checks_and_odd_paths(self):
        odd = 'space "quote"\nline'
        with patch.object(self.app, "quota", side_effect=self.good.get):
            self.assertEqual(self.start(self.opts(write=False, check="printf 'recorded'; exit 0")), 0)
            first = self.latest("codex")
            self.assertEqual((first / "brief.md").read_text(), "test brief")
            self.assertIn("Codex made a decision", (first / "progress.md").read_text())
            (self.project / odd).write_text("changed after")
            with self.assertRaisesRegex(offload.Refusal, "--yes"):
                self.app.handoff(first.name, "kimi", False)
            with self.assertRaisesRegex(offload.Refusal, "other tool"):
                self.app.handoff(first.name, "codex", True)
            self.assertEqual(self.app.handoff(first.name, "kimi", True), 0)
            text = (first / "handoff.md").read_text()
            for expected in ("test brief", "Codex made a decision", json.dumps(odd), "recorded", "completed"):
                self.assertIn(expected, text)
            second = self.latest("kimi")
            self.assertEqual(self.app.handoff(second.name, "codex", False), 0)
            self.assertIn("Kimi made a decision", (second / "handoff.md").read_text())
            self.app.config["kimi_projects"] = []
            with self.assertRaisesRegex(offload.Refusal, "not allowed"):
                self.app.handoff(first.name, "kimi", True)

    def test_check_retry_uses_exit_code_and_stops_after_three_retries(self):
        with patch.object(self.app, "quota", side_effect=self.good.get):
            self.assertEqual(self.start(self.opts(check="echo retry marker; test -f passed")), 0)
            job = self.latest("codex")
            result = offload.load(job / "result.json")
            self.assertEqual(result["tokens"]["input_tokens"], 14)
            self.assertEqual(result["check"], {"exit_code": 0, "output": "check-2.log"})
            self.assertFalse((self.home / "sandboxed-checks").exists())
            self.assertEqual(self.start(self.opts("kimi", check="echo success; exit 9")), 9)
            result = offload.load(self.latest("kimi") / "result.json")
            self.assertEqual(result["check"], {"exit_code": 9, "output": "check-4.log"})
            self.assertEqual((self.home / "sandboxed-checks").read_text(), "echo success; exit 9\n" * 4)
            # Codex takes over: the files still hold Kimi's code, so the check stays in the sandbox.
            self.app.handoff(self.latest("kimi").name, "codex", True)
            self.assertEqual((self.home / "sandboxed-checks").read_text(), "echo success; exit 9\n" * 8)

    def test_lock_and_running_refusal(self):
        with offload.lock(self.app.state, self.project):
            with self.assertRaisesRegex(offload.Refusal, "already running"):
                with offload.lock(self.app.state, self.project):
                    self.fail("acquired locked folder")
        job = self.app.state / ("a" * 32)
        job.mkdir()
        offload.save(job / "result.json", {"root": str(self.project), "cwd": str(self.project), "end": None})
        with self.assertRaisesRegex(offload.Refusal, "still running"):
            self.app.handoff(job.name, "kimi", False)

    def test_cutoff_and_single_automatic_handoff(self):
        def quota(tool):
            result = self.good[tool].copy()
            if tool == "codex" and (self.project / "worker").exists():
                result["5h"] = 95, "tomorrow"
            return result

        with patch.object(self.app, "quota", side_effect=quota), patch.object(offload, "POLL", 0.05):
            self.assertEqual(self.start(self.opts(handoff=True), "test brief: wait for cutoff"), 0)
        first = self.latest("codex")
        second = self.latest("kimi")
        result = offload.load(first / "result.json")
        self.assertEqual(result["stop_reason"], "usage limit reached")
        self.assertEqual(result["exit_code"], 75)
        self.assertEqual(offload.load(second / "result.json")["parent"], first.name)
        self.assertEqual(len(list(self.app.state.glob("*/result.json"))), 2)
        with self.assertRaises(ProcessLookupError):
            os.kill(int((self.project / "worker").read_text()), 0)

    def test_auto_start_fallback_waiting_and_exact_folders(self):
        # The Codex-first start with a fallback to Kimi (kimi_first off).
        self.app.config["kimi_first"] = False
        self.app.auto_handoff = True
        opts = self.opts(None, handoff=None)
        full = self.good | {"codex": self.good["codex"] | {"5h": (80, "tomorrow")}}
        subfolder = self.project / "subfolder"
        subfolder.mkdir()
        self.git(self.project, "commit", "--allow-empty", "-m", "base")
        worktree = self.path / "worktree"
        self.git(self.project, "worktree", "add", "--detach", str(worktree))
        with patch.object(self.app, "quota", side_effect=full.get):
            for cwd, root, options in ((subfolder, self.project, opts), (worktree, worktree, opts),
                                       (self.project, self.project, self.opts("codex", handoff=None)),
                                       (self.project, self.project, self.opts(None, handoff=False))):
                with self.subTest(cwd=cwd, options=options):
                    with self.assertRaises(offload.Refusal) as refused:
                        self.app.start(options, cwd, root, "test brief", "test brief")
                    self.assertEqual(refused.exception.code, 75)
            self.assertEqual(self.start(opts), 0)
        self.assertEqual(len([p for p in self.app.state.glob("*/result.json")
                              if offload.load(p)["tool"] == "kimi"]), 1)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.app.jobs()
        self.assertEqual(output.getvalue().count("waiting for codex"), 2)
        with self.assertRaises(SystemExit) as invalid:
            offload.main(["--handoff", "--no-handoff", "test brief"])
        self.assertEqual(invalid.exception.code, 2)
        config = self.home / ".config/offload/config.json"
        config.write_text(json.dumps({"auto_handoff": 1}))
        with self.assertRaisesRegex(offload.Refusal, "boolean"):
            offload.Offload()

    def test_auto_cutoff_refused_or_switched_once(self):
        self.app.auto_handoff = True
        opts = self.opts("codex", handoff=None)

        def quota(tool):
            if (self.project / "worker").exists() or tool == "kimi":
                return self.good[tool] | {"5h": (95, "tomorrow")}
            return self.good[tool]

        with patch.object(self.app, "quota", side_effect=quota), patch.object(offload, "POLL", 0.05):
            self.app.config["kimi_projects"] = []
            self.assertEqual(self.start(opts, "test brief: wait for cutoff"), 75)
            first = self.latest("codex")
            self.assertEqual(offload.load(first / "result.json")["waiting_for"], "codex")
            self.assertEqual(len(list(self.app.state.glob("*/result.json"))), 1)
        self.app.config["kimi_projects"] = [str(self.project)]
        full = self.good | {"codex": self.good["codex"] | {"5h": (80, "tomorrow")}}
        with patch.object(self.app, "quota", side_effect=full.get), patch.object(
                offload, "run_agent", return_value=(75, "usage limit reached")) as launch:
            self.assertEqual(self.start(self.opts(None, handoff=None)), 75)
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(launch.call_args.args[0][0], "kimi")

    def git(self, repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=test",
                                        "-c", "user.email=test", *args], stderr=subprocess.PIPE)

    def notes_repo(self):
        remote = self.path / "remote.git"
        self.git(self.path, "init", "--bare", "--initial-branch=main", str(remote))
        clone = self.path / "clone"
        self.git(self.path, "clone", str(remote), str(clone))
        (clone / "tracked").write_text("initial")
        self.git(clone, "add", "tracked")
        self.git(clone, "commit", "-m", "initial")
        self.git(clone, "push", "origin", "main")
        (clone / "tracked").write_text("staged")
        self.git(clone, "add", "tracked")
        (clone / "tracked").write_text("unstaged")
        return clone, remote, offload.SharedNotes({"repo": str(clone), "branch": "job-notes"})

    def test_shared_notes_concurrent_push_and_default_branch(self):
        clone, remote, notes = self.notes_repo()
        before = [(clone / name).read_bytes() for name in (".git/HEAD", ".git/index", "tracked")]
        barrier = threading.Barrier(2)
        command = notes.command
        pushes = []
        push_lock = threading.Lock()

        def race(directory, env, deadline, *args, **kwargs):
            if args[0] == "push":
                with push_lock:
                    pushes.append(args)
                    first_attempt = len(pushes) <= 2
                if first_attempt:
                    barrier.wait(timeout=5)
            return command(directory, env, deadline, *args, **kwargs)

        with patch.object(notes, "command", side_effect=race), ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(notes.publish, {f"jobs/2026-01-01-{i:08x}.md": f"entry {i}".encode()},
                                time.monotonic() + 15) for i in range(2)]
            for job in jobs:
                job.result()
        self.assertEqual(len(pushes), 3)
        self.assertEqual(len(self.git(remote, "ls-tree", "-r", "--name-only", "job-notes").splitlines()), 2)
        self.assertEqual(before, [(clone / name).read_bytes() for name in (".git/HEAD", ".git/index", "tracked")])
        notes.ref = "refs/heads/main"
        with self.assertRaisesRegex(ValueError, "default"):
            notes.publish({}, time.monotonic() + 5)

    def test_shared_notes_lifecycle_and_privacy(self):
        clone, remote, notes = self.notes_repo()
        self.app.notes = notes

        def launch(args, prompt, cwd, env, job, result, poll, deadline):
            (job / "notes/progress.md").write_text(
                "A long but harmless summary.\n" * 400
                + "Safe decision.\npassword = sample\ncontact user@example.invalid\n"
                "Read ~/private-file\nInspect sample.pem\n```\nraw command output\n```\n"
                "test brief\nDone.\n")
            return (75, "usage limit reached") if result["tool"] == "codex" else (0, None)

        with patch.object(
                self.app, "quota", side_effect=self.good.get), patch.object(offload, "run_agent", side_effect=launch):
            self.assertEqual(self.start(self.opts(handoff=True)), 0)
        names = self.git(remote, "ls-tree", "-r", "--name-only", "job-notes").decode().splitlines()
        self.assertEqual(len(names), 2)
        pages = [self.git(remote, "show", f"job-notes:{name}").decode() for name in names]
        self.assertTrue(any("State: handed off" in page for page in pages))
        self.assertTrue(any(f"Parent job: {self.latest('codex').name}" in page for page in pages))
        for page in pages:
            tail = page.split("## Progress\n\n")[1].strip()
            self.assertLessEqual(len(tail.encode()), 8192)
            self.assertIn("Safe decision.", tail)
            self.assertIn("Done.", tail)
            for private in ("password", "example.invalid", "private-file", "sample.pem",
                            "raw command output", "test brief", str(self.path)):
                self.assertNotIn(private, page)
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            notes.list()
        self.assertEqual(output.getvalue().count("# Offload job"), 2)

    def test_shared_notes_cli_shows_newest_twenty(self):
        clone, _, notes = self.notes_repo()
        pages = {f"jobs/2026-01-01-{i:08x}.md": f"Start: 2026-01-01T00:00:{i:02d}Z\nEntry {i:02d}".encode()
                 for i in range(22)}
        notes.publish(pages, time.monotonic() + 10)
        config = self.home / ".config/offload/config.json"
        config.write_text(json.dumps({"notes": {"repo": str(clone), "branch": "job-notes"}}))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(offload.main(["jobs", "--notes"]), 0)
        entries = [line for line in output.getvalue().splitlines() if line.startswith("Entry ")]
        self.assertEqual(entries, [f"Entry {i:02d}" for i in range(21, 1, -1)])

    def test_shared_notes_failed_or_hung_git_keeps_exit_code(self):
        _, _, notes = self.notes_repo()
        self.app.notes = notes
        self.executable("git", "import time\ntime.sleep(60)\n")
        original = notes.command

        def quick(directory, env, deadline, *args, **kwargs):
            return original(directory, env, min(deadline, time.monotonic() + 0.1), *args, **kwargs)

        # Only notes Git fails. The job's ordinary Git calls and agent are stand-ins.
        path = os.environ["PATH"].split(os.pathsep, 1)[1]
        def project_git(root, *args):
            return subprocess.check_output(["git", "-C", str(root), *args],
                                           env={**os.environ, "PATH": path}, stderr=subprocess.DEVNULL)

        with patch.object(offload, "git", side_effect=project_git), patch.object(notes, "command", side_effect=quick), patch.object(self.app, "quota", side_effect=self.good.get):
            started = time.monotonic()
            self.assertEqual(self.start(self.opts()), 0)
            self.assertLess(time.monotonic() - started, 5)
            self.executable("git", "raise SystemExit(1)\n")
            self.assertEqual(self.start(self.opts()), 0)

    def test_bwrap_arguments_and_narrow_mount(self):
        job_id = "b" * 32
        job = self.app.state / job_id
        job.mkdir(mode=0o700)
        (job / "notes").mkdir(mode=0o700)
        notes = sandbox.offload_notes(self.home, job_id)
        args = sandbox.command("/real-kimi", ["--prompt", "--stdin"], self.project, self.home,
                               {"LANG": "C", "FAKE_SECRET": "dummy"}, "/proxy", True, notes, True)
        fake_bwrap = self.executable("bwrap", "import json, sys\nprint(json.dumps(sys.argv[1:]))\n")
        recorded = json.loads(subprocess.check_output([fake_bwrap, *args[1:]]))
        joined = "\n".join(recorded)
        self.assertIn("--clearenv", recorded)
        self.assertIn("--ro-bind\n" + str(self.project) + "\n" + str(self.project), joined)
        self.assertIn("--ro-bind\n" + str(self.project / ".git"), joined)
        self.assertIn("--bind\n" + str(notes) + "\n/run/offload", joined)
        self.assertNotIn("FAKE_SECRET", joined)
        self.assertNotIn("--bind\n" + str(self.home) + "\n", joined)
        self.assertNotIn(str(self.home / ".config"), joined)
        with self.assertRaises(ValueError):
            sandbox.offload_notes(self.home, "../../.ssh")
        notes.rmdir()
        notes.symlink_to(self.home / ".config")
        with self.assertRaises(ValueError):
            sandbox.offload_notes(self.home, job_id)


if __name__ == "__main__":
    unittest.main()
