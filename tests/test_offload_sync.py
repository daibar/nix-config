"""Exercise signed requests against a loopback S3 stand-in."""
import contextlib
import datetime as dt
import hashlib
import hmac
import http.client
import http.server
import io
import json
from types import SimpleNamespace
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from test_offload import offload, Path, tempfile, time, unittest, patch


CONFIG = dict(endpoint="https://example.invalid", bucket="example-bucket", prefix="example/jobs",
              key_id_secret="access-id-name", key_secret_secret="access-secret-name")
CREDS = (b"test-id", b"test-secret")
JOB = "a" * 32


class S3(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def handle_request(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        auth = self.headers["Authorization"]
        scope = self.headers["X-Amz-Date"][:8] + "/us-east-1/s3/aws4_request"
        path, _, query = self.path.partition("?")
        signed = auth.split("SignedHeaders=")[1].split(",")[0]
        headers = "".join(f"{name}:{self.headers[name]}\n" for name in signed.split(";"))
        digest = hashlib.sha256(data).hexdigest()
        canonical = "\n".join((self.command, path, query, headers, signed, digest))
        message = "\n".join(("AWS4-HMAC-SHA256", self.headers["X-Amz-Date"], scope,
                             hashlib.sha256(canonical.encode()).hexdigest()))
        key = b"AWS4" + CREDS[1]
        for part in scope.split("/"):
            key = hmac.new(key, part.encode(), "sha256").digest()
        signature = hmac.new(key, message.encode(), "sha256").hexdigest()
        expected = (f"AWS4-HMAC-SHA256 Credential=test-id/{scope}, SignedHeaders={signed}, "
                    f"Signature={signature}")
        if (auth != expected or self.headers.get("Host") != "example.invalid"
                or self.headers.get("x-amz-content-sha256") != digest or "x-amz-acl" in self.headers):
            self.send_error(403)
            return
        name = urllib.parse.unquote(path).removeprefix("/example-bucket").lstrip("/")
        self.server.requests.append((self.command, name))
        objects = self.server.objects
        etag = lambda body: '"' + hashlib.sha256(body).hexdigest() + '"'
        status, body, tag = 200, b"", None
        if self.server.fail:
            status = 503
        elif self.server.redirect:
            status = 307
        elif self.command == "PUT":
            previous = objects.get(name)
            if ((previous and self.headers.get("If-None-Match") == "*")
                    or ("If-Match" in self.headers
                        and (not previous or self.headers["If-Match"] != etag(previous[0])))):
                status = 412
            else:
                objects[name] = (data, time.time())
        elif self.command == "DELETE":
            objects.pop(name, None)
            status = 204
        elif not name:
            listing = ET.Element("ListBucketResult")
            # Deliberately ignore the requested prefix, like a hostile response.
            for key, (_, modified) in list(objects.items()):
                item = ET.SubElement(listing, "Contents")
                ET.SubElement(item, "Key").text = key
                ET.SubElement(item, "LastModified").text = dt.datetime.fromtimestamp(
                    modified, dt.timezone.utc).isoformat()
            body = ET.tostring(listing)
        elif name in objects:
            body = objects[name][0]
            tag = etag(body)
        else:
            status = 404
        self.send_response(status)
        if tag:
            self.send_header("ETag", tag)
        if status == 307:
            self.send_header("Location", "http://127.0.0.1:1/")
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_PUT = do_DELETE = handle_request


class LocalTransport(urllib.request.HTTPSHandler):
    """Feed HTTP wire bytes to the local server without opening a socket."""
    def __init__(self, server):
        self.server = server

    def https_open(self, request):
        url = urllib.parse.urlsplit(request.full_url)
        assert url.scheme == "https"
        body = request.data or b""
        line = request.get_method() + " " + request.selector + " HTTP/1.1\r\n"
        headers = dict(request.header_items()) | {"Content-Length": str(len(body))}
        wire = line + "".join(f"{key}: {value}\r\n" for key, value in headers.items()) + "\r\n"
        output = io.BytesIO()
        connection = SimpleNamespace(
            makefile=lambda *_: io.BytesIO(wire.encode() + body), sendall=output.write)
        S3(connection, ("local", 0), self.server)
        response = http.client.HTTPResponse(SimpleNamespace(makefile=lambda *_: io.BytesIO(output.getvalue())))
        response.begin()
        response.url, response.msg, response.code = request.full_url, response.reason, response.status
        return response


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.server = SimpleNamespace(objects={}, requests=[], fail=False, redirect=False)
        self.app = offload.Offload.__new__(offload.Offload)
        self.app.state = self.root / "state"
        self.app.state.mkdir(mode=0o700)
        self.app.sync = offload.Sync(CONFIG)
        self.app.sync.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                LocalTransport(self.server), offload.NoRedirect())
        creds = patch.object(self.app.sync, "credentials", return_value=CREDS)
        creds.start()
        self.addCleanup(creds.stop)
        self.source = self.repo("source")
        self.target = self.repo("target")
        self.remote = offload.origin(self.source)
        self.prefix = f"{CONFIG['prefix']}/{offload.sha(self.remote.encode())[:24]}/{JOB}/"
        self.job = self.root / JOB
        self.job.mkdir()
        (self.job / "notes").mkdir()
        (self.job / "notes/progress.md").write_text("progress")
        (self.job / "brief.md").write_text("brief")
        (self.job / "log").write_text("private log")
        result = dict(tool="codex", writable=True, short=False, base=offload.head(self.source))
        self.publisher = offload.JobSync(self.app.sync, self.job, self.source, result)

    def repo(self, name):
        root = self.root / name
        root.mkdir()
        git = lambda *args: offload.git(root, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args)
        git("init", "-q")
        git("remote", "add", "origin", "https://test:password@example.invalid/project.git?token=fake")
        (root / "tracked").write_text("base\n")
        (root / ".gitignore").write_text("ignored\n")
        with patch.dict("os.environ", dict(GIT_AUTHOR_DATE="2001-01-01T00:00:00Z",
                                            GIT_COMMITTER_DATE="2001-01-01T00:00:00Z")):
            git("add", ".")
            git("commit", "-qm", "base")
        return root

    def pull(self, yes=False, job=JOB):
        with contextlib.redirect_stdout(io.StringIO()):
            self.app.pull(job, self.target, yes)

    def replace_patch(self, content):
        key = self.prefix + "result.json"
        metadata, stamp = self.server.objects[key]
        metadata = json.loads(metadata)
        metadata["files"]["changes.patch"] = offload.sha(content)
        self.server.objects[key] = (json.dumps(metadata).encode(), stamp)
        self.server.objects[self.prefix + "changes.patch"] = (content, stamp)

    def test_signing_and_pull(self):
        (self.source / "tracked").write_text("updated\n")
        (self.source / "sub").mkdir()
        (self.source / "sub/new file").write_bytes(b"\x00binary")
        (self.source / ".env.local").write_text("marker")
        (self.source / "ignored").write_text("marker")
        (self.source / "link").symlink_to("tracked")
        (self.source / "large").write_bytes(b"x" * (offload.MAX_SYNC + 1))
        self.publisher.finish()
        self.assertEqual({name for name in self.server.objects if not name.endswith("/.prune")},
                         {self.prefix + f for f in
                         ("result.json", "changes.patch", "progress.md", "brief.md")})
        manifest = self.server.objects[self.prefix + "result.json"][0]
        self.assertNotIn(b"password", manifest)
        self.assertNotIn(b"token", manifest)
        patch_bytes = self.server.objects[self.prefix + "changes.patch"][0]
        for excluded in (b".env", b"ignored", b"link", b"large"):
            self.assertNotIn(excluded, patch_bytes)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.app.remote_jobs()
        self.assertIn(JOB, output.getvalue())
        self.assertIn("codex finished", output.getvalue())
        self.pull()
        self.assertEqual((self.target / "tracked").read_text(), "base\n")
        self.pull(True)
        self.assertEqual((self.target / "tracked").read_text(), "updated\n")
        self.assertEqual((self.target / "sub/new file").read_bytes(), b"\x00binary")
        self.assertEqual((self.app.state / JOB / "changes.patch").stat().st_mode & 0o777, 0o600)
        with patch.object(self.app, "allowed", return_value=None), patch.object(self.app, "start", return_value=0) as start:
            self.assertEqual(self.app.handoff(JOB, "kimi", False), 0)
            self.assertIn("progress", start.call_args.args[4])

    def test_retry_outage_and_redirect(self):
        self.server.fail = True
        with contextlib.redirect_stderr(io.StringIO()) as output:
            self.publisher.poll()
            self.publisher.worker.join()
            self.assertIn("retry", output.getvalue())
        self.assertFalse(self.server.objects)
        self.assertIsNone(self.publisher.previous)
        self.server.fail = False
        self.server.redirect = True
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.app.sync.request(CREDS, "GET")
        self.assertEqual(error.exception.code, 307)
        self.server.redirect = False
        self.publisher.next_poll = 0
        self.publisher.poll()
        self.publisher.worker.join()
        self.assertIn(self.prefix + "result.json", self.server.objects)

    def test_wrong_repo_dirty_tree_and_running(self):
        (self.source / "new").write_text("new")
        self.publisher.publish(False)
        with self.assertRaisesRegex(offload.Refusal, "still running"):
            self.pull(True)
        key = self.prefix + "result.json"
        self.server.objects[key] = (self.server.objects[key][0], time.time() - 1801)
        with self.assertRaisesRegex(offload.Refusal, "stale"):
            self.pull()
        offload.git(self.target, "remote", "set-url", "origin", "https://example.invalid/other.git")
        with self.assertRaisesRegex(offload.Refusal, "clone"):
            self.pull(True)
        offload.git(self.target, "remote", "set-url", "origin", self.remote)
        (self.target / "dirty").touch()
        with self.assertRaisesRegex(offload.Refusal, "clean"):
            self.pull(True)
        (self.target / "dirty").unlink()
        self.pull(True)

    def test_untrusted_names_manifest_and_patch(self):
        self.publisher.publish(True)
        with self.assertRaisesRegex(offload.Refusal, "invalid job ID"):
            self.pull(job="../" + JOB)
        clean, stamp = self.server.objects[self.prefix + "result.json"]
        bad = json.loads(clean)
        bad["files"]["../../../escape"] = offload.sha(b"")
        self.server.objects[self.prefix + "result.json"] = (json.dumps(bad).encode(), stamp)
        with self.assertRaises(offload.Refusal):
            self.pull(True)
        self.assertNotIn(("GET", self.prefix + "../../../escape"), self.server.requests)
        unavailable = json.loads(clean) | {"base": "0" * 40}
        self.server.objects[self.prefix + "result.json"] = (json.dumps(unavailable).encode(), stamp)
        with self.assertRaisesRegex(offload.Refusal, "base commit"):
            self.pull(True)
        self.server.objects[self.prefix + "result.json"] = (clean, stamp)
        self.server.objects[self.prefix + "changes.patch"] = (b"x" * (offload.MAX_SYNC + 1), stamp)
        with self.assertRaises(offload.Refusal):
            self.pull(True)
        for name, mode in (("../escape", "100644"), (".git/config", "100644"),
                           ("symlink", "120000"), (".env", "100644"),
                           ("existing-link/escape", "100644")):
            with self.subTest(name=name):
                (self.target / "existing-link").symlink_to(self.root)
                self.replace_patch(f"diff --git a/{name} b/{name}\nnew file mode {mode}\n"
                                   f"--- /dev/null\n+++ b/{name}\n@@ -0,0 +1 @@\n+bad\n".encode())
                with self.assertRaisesRegex(offload.Refusal, "unsafe remote patch"):
                    self.pull(True)
                (self.target / "existing-link").unlink()

    def test_pruning_stays_inside_exact_layout(self):
        old = time.time() - 31 * 86400
        removable = self.prefix + "changes.patch"
        retained = ["other/" + removable, self.prefix + "log", self.prefix + "../result.json",
                    self.prefix + "extra/result.json", self.prefix.replace(JOB, "z" * 32) + "result.json"]
        for name in [removable, *retained]:
            self.server.objects[name] = (b"", old)
        self.app.sync.prune(CREDS)
        self.assertNotIn(removable, self.server.objects)
        self.assertTrue(all(name in self.server.objects for name in retained))
        self.server.objects[removable] = (b"", old)
        self.app.sync.prune(CREDS)
        self.assertIn(removable, self.server.objects)
        with self.assertRaises(offload.Refusal):
            offload.Sync(CONFIG | {"prefix": ""})
        with self.assertRaises(offload.Refusal):
            offload.Sync(CONFIG | {"endpoint": "http://example.invalid"})
