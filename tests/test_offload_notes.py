"""Job notes in a private bucket, with the git branch kept as a backup."""
import contextlib
import io
from types import SimpleNamespace
import urllib.request

from test_offload import offload, tempfile, time, unittest, patch
from test_offload_sync import CONFIG, CREDS, LocalTransport

NOTES = dict(CONFIG, prefix="offload")


def page(start, text="summary"):
    return f"# Offload job\n\nStart: {start}\n\n## Progress\n\n{text}\n".encode()


class SpaceNotesTests(unittest.TestCase):
    def store(self, config=NOTES):
        self.server = SimpleNamespace(objects={}, requests=[], fail=False, redirect=False)
        notes = offload.notes_store(config)
        notes.space.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), LocalTransport(self.server), offload.NoRedirect())
        creds = patch.object(notes.space, "credentials", return_value=CREDS)
        self.secret_calls = creds
        creds.start()
        self.addCleanup(creds.stop)
        return notes

    def test_picks_space_or_git(self):
        self.assertIsInstance(offload.notes_store(NOTES), offload.SpaceNotes)
        with tempfile.TemporaryDirectory() as clone:
            self.assertIsInstance(offload.notes_store({"repo": clone, "branch": "job-notes"}),
                                  offload.SharedNotes)
        for bad in (dict(NOTES, bucket="../x"), dict(NOTES, endpoint="http://example.invalid"),
                    dict(NOTES, extra=1), dict(NOTES, prefix="")):
            with self.assertRaises(offload.Refusal):
                offload.notes_store(bad)

    def test_publish_and_list_newest(self):
        notes = self.store()
        pages = {f"jobs/2026-12-{day:02d}-{day:08x}.md": page(f"2026-12-{day:02d}T10:00:00+00:00", f"day {day}")
                 for day in range(1, 25)}
        notes.publish(pages, time.monotonic() + 10)
        self.assertEqual(set(self.server.objects), {"offload/" + name for name in pages})
        self.server.objects["offload/jobs/../escape.md"] = (b"Start: 9999\nescape", time.time())
        self.server.objects["other/jobs/2026-12-30-00000000.md"] = (b"Start: 9999\nother", time.time())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            notes.list()
        text = output.getvalue()
        self.assertEqual(text.count("# Offload job"), 20)
        self.assertIn("day 24", text)
        self.assertNotIn("day 4\n", text)
        self.assertNotIn("escape", text)
        self.assertNotIn("other", text)

    def test_key_read_once_with_retry(self):
        notes = offload.notes_store(NOTES)
        with patch.object(notes.space, "credentials", side_effect=[ValueError, CREDS]) as read, \
                patch.object(offload.time, "sleep") as sleep:
            self.assertEqual(notes.credentials(), CREDS)
            self.assertEqual(notes.credentials(), CREDS)
            self.assertEqual(read.call_count, 2)
            sleep.assert_called_once_with(1)
        notes = offload.notes_store(NOTES)
        with patch.object(notes.space, "credentials", side_effect=ValueError), \
                patch.object(offload.time, "sleep"), self.assertRaises(ValueError):
            notes.credentials()

    def test_refuses_odd_names_and_reports_outage(self):
        notes = self.store()
        with self.assertRaises(ValueError):
            notes.publish({"../x.md": b"x"}, time.monotonic() + 10)
        self.server.fail = True
        with self.assertRaises(offload.SYNC_ERRORS):
            notes.publish({"jobs/2026-12-01-00000001.md": b"x"}, time.monotonic() + 10)

    def test_backup_gets_a_copy_even_if_the_space_fails(self):
        with tempfile.TemporaryDirectory() as clone:
            notes = self.store(dict(NOTES, backup={"repo": clone, "branch": "job-notes"}))
            name = "jobs/2026-12-01-00000001.md"
            with patch.object(notes.backup, "publish") as backup:
                notes.publish({name: b"x"}, time.monotonic() + 10)
                backup.assert_called_once()
                self.assertIn("offload/" + name, self.server.objects)
                self.server.fail = True
                with self.assertRaises(offload.SYNC_ERRORS):
                    notes.publish({name: b"y"}, time.monotonic() + 10)
                self.assertEqual(backup.call_count, 2)
            with patch.object(notes.backup, "publish", side_effect=OSError), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.server.fail = False
                notes.publish({name: b"z"}, time.monotonic() + 10)  # a backup failure alone is not fatal
            self.assertEqual(self.server.objects["offload/" + name][0], b"z")


if __name__ == "__main__":
    unittest.main()
