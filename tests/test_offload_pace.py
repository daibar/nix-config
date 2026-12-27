"""Codex weekly pace: eligible jobs go to Kimi first while Codex runs ahead of its week."""
import contextlib
import datetime as dt
import io
import json
import time

import test_offload as base
from test_offload import offload, patch, unittest

DAY = 86400


def weekly(used, days_left, current):
    reset = dt.datetime.fromtimestamp(current + days_left * DAY, dt.timezone.utc).isoformat()
    return {"5h": (5, reset), "weekly": (used, reset)}


class Pace(unittest.TestCase):
    J = base.Jobs
    setUp = J.setUp
    executable, opts, start, latest, git = J.executable, J.opts, J.start, J.latest, J.git

    def test_pace_math(self):
        current = time.time()
        # 54% used 16 hours into the week: far over pace.
        over = weekly(54, 7 - 16 / 24, current)
        used, gone, projected = offload.pace(over, current)
        self.assertAlmostEqual(gone, 100 * 16 / 168, places=3)
        self.assertGreater(projected, 500)
        self.assertTrue(offload.over_pace(over, current))
        self.assertIn("over pace", offload.describe_pace("codex", over, current))
        # Half used at half time, or within the 5-point margin, is fine.
        self.assertFalse(offload.over_pace(weekly(50, 3.5, current), current))
        self.assertFalse(offload.over_pace(weekly(54, 3.5, current), current))
        self.assertTrue(offload.over_pace(weekly(56, 3.5, current), current))
        self.assertIn("on pace", offload.describe_pace("codex", weekly(10, 3.5, current), current))
        # Unknown or odd resets never count as over pace.
        for odd in ({"weekly": None}, {"weekly": (90, None)}, {"weekly": (90, "tomorrow")},
                    weekly(90, -1, current), weekly(90, 9, current)):
            self.assertFalse(offload.over_pace(odd, current))
        self.assertIn("unknown", offload.describe_pace("codex", {"weekly": None}))

    def quotas(self, codex_used, days_left=6):
        current = time.time()
        return self.good | {"codex": weekly(codex_used, days_left, current)}

    def config(self, **extra):
        path = self.home / ".config/offload/config.json"
        # These tests cover pace routing on its own, so kimi_first is off unless a test turns it on.
        path.write_text(json.dumps({"kimi_projects": [str(self.project)], "auto_handoff": True,
                                    "kimi_first": False} | extra))
        self.app = offload.Offload()

    def chosen(self, opts, quotas):
        with patch.object(self.app, "quota", side_effect=quotas.get), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.start(opts), 0)
        return offload.load(max(self.app.state.glob("*/result.json"), key=lambda p: p.stat().st_mtime))["tool"]

    def test_over_pace_sends_eligible_jobs_to_kimi(self):
        self.config()
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(60)), "kimi")
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(5)), "codex")

    def test_explicit_choices_and_opt_out_are_kept(self):
        self.config()
        over = self.quotas(60)
        self.assertEqual(self.chosen(self.opts("codex", handoff=None), over), "codex")
        self.assertEqual(self.chosen(self.opts(None, handoff=None, model="gpt-test"), over), "codex")
        self.config(pace_routing=False)
        self.assertEqual(self.chosen(self.opts(None, handoff=None), over), "codex")

    def test_kimi_first_by_default(self):
        # The default: Kimi first in its own folders whatever Codex's pace, with or without auto handoff.
        self.config(kimi_first=True)
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(5)), "kimi")
        self.config(kimi_first=True, auto_handoff=False)
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(5)), "kimi")
        # Explicit choices are kept.
        self.assertEqual(self.chosen(self.opts("codex", handoff=None), self.quotas(5)), "codex")
        # Folders Kimi may not use still go to Codex.
        self.config(kimi_first=True, kimi_projects=[])
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(5)), "codex")
        # Kimi at its own limit: the job goes to Codex.
        self.config(kimi_first=True)
        full_kimi = self.quotas(5) | {"kimi": dict.fromkeys(offload.WINDOWS["kimi"], (99, "tomorrow"))}
        self.assertEqual(self.chosen(self.opts(None, handoff=None), full_kimi), "codex")
        # The setting is on unless the config turns it off.
        path = self.home / ".config/offload/config.json"
        path.write_text(json.dumps({"kimi_projects": [str(self.project)]}))
        self.app = offload.Offload()
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(5)), "kimi")

    def test_kimi_limits_still_hold(self):
        # A folder Kimi may not use stays on Codex, however far over pace Codex is.
        self.config(kimi_projects=[])
        self.assertEqual(self.chosen(self.opts(None, handoff=None), self.quotas(60)), "codex")
        # Kimi at its own limit: the job goes to Codex.
        self.config()
        full_kimi = self.quotas(60) | {"kimi": dict.fromkeys(offload.WINDOWS["kimi"], (99, "tomorrow"))}
        self.assertEqual(self.chosen(self.opts(None, handoff=None), full_kimi), "codex")


if __name__ == "__main__":
    unittest.main()
