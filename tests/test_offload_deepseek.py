"""DeepSeek overflow: it finishes a job only when Codex or Kimi stop at their buffer, only in Kimi's folders."""
import json
import os

import test_offload as base
from test_offload import offload, patch, unittest

# Stand-in for ~/.local/state/deepseek/run.sh (which reads the key and starts OpenCode in the sandbox).
RUNNER = r'''
import json, os, pathlib, sys
args = sys.argv[1:]
home = pathlib.Path.home()
if args == ["--balance"]:
    print((home / "deepseek-balance").read_text())
    sys.exit(0)
assert os.environ["OFFLOAD_ACTIVE"] == "1"
assert not any("API_KEY" in k for k in os.environ)
assert args[0] == "--offload-job"
job, args = args[1], args[2:]
read_only = args[:1] == ["--offload-read-only"]
args = args[1:] if read_only else args
assert args[:6] == ["run", "--standalone", "--auto", "--archived", "--format", "json"], args
assert args[6] == "-m" and args[7].startswith("deepseek/")
prompt = sys.stdin.read()
assert "test brief" in prompt
(home / "deepseek-calls").open("a").write(json.dumps({"job": job, "model": args[7], "read_only": read_only}) + "\n")
(home / ".local/state/offload" / job / "notes/progress.md").write_text("DeepSeek finished it.")
for event in (
    {"type": "step_start", "part": {"type": "step-start"}},
    {"type": "text", "part": {"type": "text", "text": "DeepSeek answer"}},
    {"type": "step_finish", "part": {"type": "step-finish", "cost": 0.0021,
                                     "tokens": {"input": 900, "output": 40, "reasoning": 5,
                                                "cache": {"read": 300, "write": 0}}}},
):
    print(json.dumps(event), flush=True)
'''


class DeepSeek(base.Jobs):
    def setUp(self):
        super().setUp()
        runner = self.executable("deepseek-runner", RUNNER)
        (self.home / "deepseek-balance").write_text("4.99")
        self.app.auto_handoff = True
        self.app.deepseek |= {"overflow": True, "command": str(runner)}

    def cutoff(self, tool):
        def quota(name):
            if name == offload.OVERFLOW:
                return {}
            if name == tool and (self.project / "worker").exists():
                return self.good[name] | {"5h": (95, "tomorrow")}
            return self.good[name]
        return quota

    def calls(self):
        path = self.home / "deepseek-calls"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_kimi_takes_over_first_when_it_has_room(self):
        with patch.object(self.app, "quota", side_effect=self.cutoff("codex")), patch.object(offload, "POLL", 0.05):
            self.assertEqual(self.start(self.opts("codex", handoff=None), "test brief: wait for cutoff"), 0)
        self.latest("kimi")
        self.assertEqual(self.calls(), [])

    def test_deepseek_finishes_when_codex_and_kimi_are_both_out(self):
        quota = self.cutoff("codex")

        def both_out(name):
            if name == "kimi":
                return self.good["kimi"] | {"5h": (95, "tomorrow")}
            return quota(name)

        with patch.object(self.app, "quota", side_effect=both_out), patch.object(offload, "POLL", 0.05):
            self.assertEqual(self.start(self.opts("codex", handoff=None), "test brief: wait for cutoff"), 0)
        first, second = self.latest("codex"), self.latest(offload.OVERFLOW)
        self.assertEqual(offload.load(first / "result.json")["stop_reason"], "usage limit reached")
        result = offload.load(second / "result.json")
        self.assertEqual(result["parent"], first.name)
        self.assertEqual(result["model"], "deepseek-flash")
        self.assertTrue(result["sandboxed_check"])
        self.assertEqual(result["tokens"], {"input": 900, "output": 40, "reasoning": 5, "cached_input": 300})
        self.assertEqual(result["cost_usd"], 0.0021)
        self.assertEqual((second / "notes/progress.md").read_text(), "DeepSeek finished it.")
        self.assertEqual(self.calls(), [{"job": second.name, "model": "deepseek/deepseek-flash",
                                         "read_only": False}])
        self.assertFalse(any(offload.load(p)["tool"] == "kimi" and offload.load(p)["stop_reason"] != "start refused"
                             for p in self.app.state.glob("*/result.json")))

    def test_overflow_off_leaves_the_job_waiting(self):
        self.app.deepseek["overflow"] = False

        def both_out(name):
            if name == "kimi" or (self.project / "worker").exists():
                return self.good[name] | {"5h": (95, "tomorrow")}
            return self.good[name]

        with patch.object(self.app, "quota", side_effect=both_out), patch.object(offload, "POLL", 0.05):
            self.assertEqual(self.start(self.opts("codex", handoff=None), "test brief: wait for cutoff"), 75)
        self.assertEqual(self.calls(), [])
        self.assertEqual(offload.load(self.latest("codex") / "result.json")["waiting_for"], "codex")

    def test_not_outside_kimi_folders_or_below_the_balance_floor(self):
        for setting, value in (("kimi_projects", []), ("balance", "0.50"), ("balance", "unavailable")):
            with self.subTest(setting=setting, value=value):
                for path in self.app.state.iterdir():
                    if path.is_dir():
                        for item in sorted(path.rglob("*"), reverse=True):
                            item.unlink() if not item.is_dir() or item.is_symlink() else item.rmdir()
                        path.rmdir()
                (self.project / "worker").unlink(missing_ok=True)
                if setting == "kimi_projects":
                    self.app.config["kimi_projects"] = []
                else:
                    self.app.config["kimi_projects"] = [str(self.project)]
                    (self.home / "deepseek-balance").write_text(value)
                quota = self.cutoff("codex")
                with patch.object(self.app, "quota", side_effect=lambda name: (
                        self.good["kimi"] | {"5h": (95, "tomorrow")} if name == "kimi" else quota(name))), \
                        patch.object(offload, "POLL", 0.05):
                    self.start(self.opts("codex", handoff=None), "test brief: wait for cutoff")
                self.assertEqual(self.calls(), [])
        (self.home / "deepseek-balance").write_text("0.50")
        self.assertIn("below $1.00", self.app.overflow_ready(self.project, self.project) or "")

    def test_starts_jobs_only_while_the_lean_lasts_and_kimi_is_out(self):
        out = self.good["kimi"] | {"monthly": (81, "tomorrow")}
        now = offload.dt.datetime.now(offload.dt.timezone.utc)
        day = offload.dt.timedelta(days=1)
        for until, kimi, balance, folder, expected in (
                (now + day, out, "4.99", True, "deepseek"), (now - day, out, "4.99", True, "codex"),
                (None, out, "4.99", True, "codex"), (now + day, self.good["kimi"], "4.99", True, "kimi"),
                (now + day, out, "0.50", True, "codex"), (now + day, out, "4.99", False, "codex")):
            with self.subTest(until=until, balance=balance, folder=folder, expected=expected):
                self.app.lean_until = until
                self.app.config["kimi_projects"] = [str(self.project)] if folder else []
                (self.home / "deepseek-balance").write_text(balance)
                with patch.object(self.app, "quota", side_effect=lambda name: kimi if name == "kimi" else self.good[name]):
                    chosen = self.app.select("auto", self.project, False, cwd=self.project, selection={}, bias=True)
                self.assertEqual(chosen, expected)
        self.app.lean_until = now + day
        self.app.config["kimi_projects"] = [str(self.project)]
        (self.home / "deepseek-balance").write_text("4.99")
        with patch.object(self.app, "quota", side_effect=lambda name: out if name == "kimi" else self.good[name]):
            self.assertEqual(self.start(self.opts(None, handoff=None)), 0)
        self.assertEqual([c["model"] for c in self.calls()], ["deepseek/deepseek-flash"])

    def test_never_chosen_at_start_and_settings_checked(self):
        with patch.object(self.app, "quota", side_effect=self.good.get):
            self.assertEqual(self.start(self.opts(None, handoff=None)), 0)
        self.assertEqual(self.calls(), [])
        args = offload.arguments(offload.OVERFLOW, "deepseek-v4-pro", self.project, False,
                                 self.app.state / ("0" * 32), "/runner")
        self.assertEqual(args[:4], ["/runner", "--offload-job", "0" * 32, "--offload-read-only"])
        self.assertEqual(args[-2:], ["-m", "deepseek/deepseek-v4-pro"])
        config = self.home / ".config/offload/config.json"
        config.write_text(json.dumps({"deepseek": {"overflow": True, "model": "gpt"}}))
        with self.assertRaisesRegex(offload.Refusal, "deepseek"):
            offload.Offload()
        config.write_text(json.dumps({"deepseek": {"start_until": "2027-01-18"}}))
        with self.assertRaisesRegex(offload.Refusal, "time zone"):
            offload.Offload()
        config.write_text(json.dumps({"deepseek": {"overflow": "yes"}}))
        with self.assertRaisesRegex(offload.Refusal, "deepseek"):
            offload.Offload()


# Run only the DeepSeek tests here; the base tests run from test_offload.py.
for _name in dir(base.Jobs):
    if _name.startswith("test") and _name not in DeepSeek.__dict__:
        setattr(DeepSeek, _name, None)


if __name__ == "__main__":
    unittest.main()
