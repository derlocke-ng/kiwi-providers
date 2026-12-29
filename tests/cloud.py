"""Common process and loopback fixtures for the two keys-based providers."""
import email.utils
import http.client
import http.server
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock

from tests import check
from tests.hosting import Orders

SECRET = "very-private-value"
SESSION = "temporary-session-value"
ECHO = "Authorization: " + SECRET + " " + SESSION


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data=b"", **headers):
        if isinstance(data, str):
            data = data.encode()
        elif not isinstance(data, bytes):
            data = json.dumps(data).encode()
        self.send_response(400 if status == "short" else status)
        self.send_header("Content-Length", str(len(data) + (status == "short")))
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def serve(self):
        s = self.server
        s.paths.append(self.path)
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.respond(raw)

    def failure(self, operation):
        s = self.server
        if s.fail == operation and s.failures:
            status = s.failures.pop(0)
            if status != "cut":
                self.reply(status, ECHO, Location=s.url + "/redirected", **{"Retry-After": s.retry})
            return True
        return False

    do_GET = do_POST = do_DELETE = do_PATCH = serve


class Cloud(Orders):
    before_delete = 0  # the questions a deletion asks first

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        s = self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), self.handler)
        s.url = self.url = "http://127.0.0.1:%s" % s.server_port
        s.calls, s.paths, s.fail, s.failures, s.retry = [], [], None, [], "0"
        threading.Thread(target=s.serve_forever, kwargs={"poll_interval": .01}, daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.token = dict(self.login)
        self.program = Path(self.provider.__file__).resolve()

    unreadable = 202

    def fail_order(self, status):
        self.api.fail, self.api.failures = self.rent, [status]

    def order_count(self):
        return sum((c[:2] if isinstance(self.rent, tuple) else c[0]) == self.rent for c in self.api.calls)

    def test_only_successful_delete_releases_the_name(self):
        args = dict(self.create, name="fruit")
        self.ok("create", **args)
        saved = self.token
        self.api.fail, self.api.failures = self.write, [403]
        self.error("refused", "delete", id=self.sid)
        self.assertEqual(self.token, saved)
        self.ok("delete", id=self.sid)
        self.assertEqual(len(self.renewals), 1)
        self.after_delete()
        self.assertNotEqual(self.ok("create", **args)["id"], self.sid)
        self.assertEqual(self.order_count(), 1)

    def ask(self, method, **args):
        q = {"do": method, "args": args, "token": self.token, "api": self.url}
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(self.program)], input=json.dumps(q) + "\n",
                                cwd=self.tmp, text=True, capture_output=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(list(self.tmp.iterdir()), [])
        lines = [json.loads(line) for line in result.stdout.splitlines()]
        # Kiwi saves renewals on receipt, even when the final answer is an error.
        self.renewals = [line["token"] for line in lines[:-1] if "token" in line]
        for line in lines[:-1]:
            if "token" in line:
                self.assertEqual(list(line), ["token"])
                self.token = line["token"]
                self.assertIsInstance(self.token, dict)
        lines[:-1] = [line for line in lines[:-1] if "token" not in line]
        self.progress = lines[:-1]
        for line in self.progress:
            self.assertIn(list(line), (["say"], ["made"]))
        for secret in (SECRET, SESSION, "Authorization"):
            self.assertNotIn(secret, str(self.api.paths))
            self.assertNotIn(secret, str(self.progress))
            self.assertNotIn(secret, str(lines[-1].get("error")))
        self.answer = lines[-1]
        return self.answer

    def ok(self, method, **args):
        answer = self.ask(method, **args)
        self.assertEqual(list(answer), ["ok"], answer)
        return answer["ok"]

    def error(self, kind, method, **args):
        answer = self.ask(method, **args)
        self.assertEqual(list(answer), ["error"], answer)
        self.assertEqual(answer["error"]["kind"], kind, answer)
        self.assertTrue(answer["error"]["text"])

    def test_manifest_and_methods(self):
        manifest = check.manifest(self.program.parent)
        self.assertEqual(manifest["status"], "untested")
        self.assertEqual(set(manifest["can"]), self.groups)
        self.assertEqual({field["key"] for field in manifest["fields"] if field["secret"]}, self.private)
        for method in ("_query", "_call", "__init__", "upload", "format_disk", "rescue"):
            self.error("not-able", method)
        self.error("refused", "power", id=self.sid, on="false")
        self.token = {}
        self.error("sign-in", "servers")
        self.assertFalse(self.api.paths)

    def test_bad_ids_never_reach_the_api(self):
        for sid in ("", "7", "../" + self.sid, self.sid + "/x", self.sid + "?next=1", self.sid + "\n", *self.bad_ids):
            with self.subTest(sid=sid):
                self.error("refused", "delete", id=sid)
        self.error("refused", "power", id="../" + self.sid, on=False)
        self.assertFalse(self.api.paths)

    def test_no_redirect_credential_echo_or_write_retry(self):
        s = self.api
        s.fail, s.failures = self.read, [307]
        self.error("refused", "account")
        self.assertEqual(len(s.paths), 1)
        for failure, kind in ((429, "busy"), (503, "away"), (409, "busy"), ("cut", "away")):
            s.fail, s.failures = self.write, [failure] * 4
            self.error(kind, "delete", id=self.sid)
            self.assertEqual(len(s.failures), 3)
        self.assertEqual(len(s.paths), 5 + 4 * self.before_delete)

    def test_reads_back_off_at_most_three_times(self):
        s = self.api
        s.fail, s.failures = self.read, [429, 500, 503]
        s.retry = "1"
        client = self.client(self.token, self.url)
        with mock.patch.object(time, "sleep") as sleep:
            client.account()
            self.assertEqual(sleep.call_args_list, [mock.call(1)] * 3)
        self.assertEqual(len(s.paths), 4)
        s.retry, s.failures = "0", [503] * 5
        self.error("away", "account")
        self.assertEqual(len(s.paths), 8)
        self.assertEqual(s.failures, [503])
        with mock.patch.object(time, "time", return_value=100):
            self.assertEqual(self.provider.delay(email.utils.formatdate(110, usegmt=True), 1), 10)

    def test_creation_never_retries_and_inventory_must_succeed(self):
        s = self.api
        s.fail, s.failures = self.inventory, [429] * 5
        self.error("busy", "create", **self.create)
        self.assertEqual(len(s.paths), 4)
        self.assertEqual(len(s.failures), 1)
        s.fail = self.rent
        for status, kind in ((429, "busy"), (502, "away")):
            s.failures = [status] * 4
            self.error(kind, "create", **dict(self.create, name=str(status)))
            self.error("refused", "create", **dict(self.create, name=str(status)))
            self.assertEqual(len(s.failures), 3)

    def test_secrets_as_arguments_are_not_used_in_diagnostics_or_urls(self):
        self.error("not-found", "find", word=SECRET)
        self.error("refused", "delete", id=SESSION)

    def test_tls_and_address_limits(self):
        manifest = check.manifest(self.program.parent)
        with mock.patch.object(http.client, "HTTPSConnection", side_effect=OSError) as https:
            with self.assertRaises(OSError):
                self.client(self.login).account()
            args, kw = https.call_args
            context = kw["context"]
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertIn("https://" + args[0], manifest["api"])
        for bad in ("http://169.254.169.254", "http://[fd00:ec2::254]", "https://169.254.169.254",
                    "https://elsewhere.invalid", "http://user@127.0.0.1", self.url + "?token=x"):
            with self.assertRaises(self.provider.Error):
                self.client(self.login, bad)
        self.assertFalse(self.api.paths)

    def test_invisible_order_after_a_cut_is_never_repeated(self):
        s = self.api
        s.fail, s.failures = self.rent, ["cut"]
        self.error("away", "create", **self.create)
        self.assertRegex(self.answer["error"]["text"], r"^Check the [^.]+(console|Console|Panel)[^.]+\.$")
        for args in (self.create, dict(self.create, offer=self.other_offer)):
            answer = self.ask("create", **args)
            self.assertEqual(self.order_count(), 1)
            self.assertRegex(answer["error"]["text"], "EC2|IONOS")
            self.assertIn("If there is none, sign in again and order anew.", answer["error"]["text"])
