"""One program per question. Only the made-up SCP and the token live between calls."""
import base64
import hashlib
import http.server
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from netcup import provider

PROGRAM = Path(__file__).resolve().parents[1] / "netcup" / "provider.py"
AUTH, API = "/realms/scp/protocol/openid-connect", "/scp-core/api/v1"
SERVER = API + "/servers/7"
ISOS = API + "/users/94774/isos"
DISK = {"id": 13, "name": "sda", "capacityInMiB": 40960, "storageDriver": "SATA"}
SECRET = "refresh-of-the-test"
ACCESS = "access-of-the-test"
SIGNED = "signed-link-of-the-test"
ECHO = "Authorization: Bearer %s %s %s" % (ACCESS, SECRET, SIGNED)


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, code, obj=None):
        data = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def serve(self):
        s, method = self.server, self.command
        path, _, query = self.path.partition("?")
        length = int(self.headers.get("Content-Length", 0))
        if method == "PUT":
            digest, s.pieces = hashlib.sha256(), []
            while length:
                part = self.rfile.read(min(length, 65536))
                if not part:
                    return
                digest.update(part)
                s.pieces.append(len(part))
                length -= len(part)
            s.upload = (self.path, digest.hexdigest(), self.headers.get("Authorization"), self.headers.get("Content-Type"))
        raw = self.rfile.read(length)
        if path.startswith(AUTH) and method == "POST":
            body = dict(urllib.parse.parse_qsl(raw.decode()))
        else:
            body = json.loads(raw) if raw else None
        s.calls.append((method, self.path, body))
        if path == s.fail:
            if s.failure == "cut":
                return
            if s.failure == "hang":
                s.release.wait(10)
                return
            if s.failure == "error-page":
                self.send_response(429)
                self.end_headers()
                s.release.wait(10)    # we already have the status, no need to wait for the page
                return
            if s.failure == "trickle":
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(10):
                        self.wfile.write(b" ")
                        if s.release.wait(0.3):
                            return
                    self.wfile.write(b"[]")
                except ConnectionError:
                    pass
                return
            if s.failure == "partial":
                self.send_response(200)
                self.send_header("Content-Length", "80")
                self.end_headers()
                self.wfile.write(b"[]")
                return
            if s.failure == "bad":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(ECHO.encode())
                return
            return self.send(s.failure, {"message": ECHO, "error_description": ECHO})
        if path == AUTH + "/auth/device":
            return self.send(200, {"device_code": "private-device", "verification_uri_complete": "https://login.example/x",
                                   "user_code": "WDJB-MJHT", "expires_in": 60, "interval": 1})
        if path == AUTH + "/token":
            if body.get("grant_type") == "urn:ietf:params:oauth:grant-type:device_code" and body.get("device_code") == "private-device":
                if s.pending:
                    return self.send(400, {"error": s.pending.pop(0), "error_description": ECHO})
            elif body.get("grant_type") != "refresh_token" or body.get("refresh_token") != s.refresh:
                return self.send(400, {"error": "invalid_grant", "error_description": ECHO})
            elif s.rotate:
                s.refresh += "-new"
            return self.send(200, {"access_token": ACCESS, "refresh_token": s.refresh, "expires_in": 300})
        if path == "/store" and method == "PUT":
            s.stored.append(s.key)
            return self.send(200)
        if self.headers.get("Authorization") != "Bearer " + ACCESS:
            return self.send(401, {"message": ECHO})
        if method != "GET" and self.headers.get("Content-Type") != ("application/merge-patch+json" if method == "PATCH" else "application/json"):
            return self.send(400)
        if path == AUTH + "/userinfo":
            return self.send(200, {"id": 94774})
        if path == API + "/servers":
            return self.send(200, s.servers)
        if path == SERVER and method == "GET" and query == "loadServerLiveInfo=true":
            if s.states:
                s.state = s.states.pop(0)
            return self.send(200, dict(s.servers[0], architecture="AMD64", ipv4Addresses=s.ips,
                                       serverLiveInfo={"state": s.state, "maxServerMemoryInMiB": 2048}))
        if path == SERVER + "/disks":
            return self.send(200, [s.disk])
        if path == API + "/tasks/t1":
            state = s.tasks.pop(0) if s.tasks else "FINISHED"
            return self.send(200, {"uuid": "t1", "state": state, "responseError": {"message": ECHO}})
        if path == ISOS:
            return self.send(200, [{"key": key} for key in s.stored])
        if path.startswith(ISOS + "/"):
            s.key = urllib.parse.unquote(path.split("/")[-1])
            if method == "POST" and query == "multipart=false":
                return self.send(201, {"presignedUrl": s.url + "/store?signature=" + SIGNED})
            if method == "DELETE":
                s.stored.remove(s.key)
                return self.send(204)
        if path == SERVER and method == "PATCH":
            if "state" in body and not s.states:
                s.state = "SHUTOFF" if body["state"] == "OFF" else "RUNNING"
        elif path == SERVER + "/iso":
            if method == "GET":
                return self.send(200, s.drive)
            s.drive = {"isoAttached": method == "POST", "iso": body["userIsoName"] if method == "POST" else None}
        elif path == SERVER + "/snapshots:dryrun":
            return self.send(200, [{"message": "too many snapshots"}, {"code": "full"}])
        elif path == SERVER + "/snapshots":
            if method == "GET":
                return self.send(200, s.snaps)
            s.snaps.insert(0, dict(body, creationTime="2026-12-28"))
        elif path.startswith(SERVER + "/snapshots/"):
            if method == "DELETE":
                s.snaps = [snap for snap in s.snaps if snap["name"] != urllib.parse.unquote(path.split("/")[-1])]
        elif path == SERVER + "/rescuesystem":
            if method == "GET":
                return self.send(200, {"active": s.rescue, "password": "rescue-password" if s.rescue else None})
            s.rescue = method == "POST"
        elif not (path.startswith(SERVER + "/disks/") and path.endswith(":format")):
            return self.send(404)
        self.send(202, {"uuid": "t1", "state": "RUNNING"})

    do_GET = do_POST = do_PATCH = do_DELETE = do_PUT = serve


class TestNetcup(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        s = self.api = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        s.url = "http://127.0.0.1:%d" % s.server_port
        s.servers = [{"id": 7, "name": "v2202", "hostname": "crumble.internal", "nickname": "crumble"}]
        s.ips, s.disk = [{"ip": "203.0.113.9"}, {"ip": "203.0.113.10"}], dict(DISK)
        s.state, s.states, s.tasks, s.calls, s.pending = "RUNNING", [], [], [], []
        s.drive, s.stored, s.snaps, s.rescue = {"isoAttached": False}, [], [], False
        s.refresh, s.rotate = SECRET, True
        s.fail, s.failure, s.release = None, None, threading.Event()
        threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(s.server_close)
        self.addCleanup(s.shutdown)
        self.addCleanup(s.release.set)
        self.token = {"refresh_token": SECRET, "at": 1}

    def ask(self, method, **args):
        q = {"do": method, "args": args, "token": self.token, "api": self.api.url}
        result = subprocess.run([sys.executable, "-I", "-B", str(PROGRAM)], input=json.dumps(q) + "\n", cwd=self.tmp,
                                text=True, capture_output=True, timeout=8)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.lines = [json.loads(line) for line in result.stdout.splitlines()]
        for line in self.lines[:-1]:
            self.assertIn(list(line), (["say"], ["token"]))
            if "token" in line:
                self.token = line["token"]
        for line in self.lines:
            if "say" in line or "error" in line:
                for secret in (SECRET, ACCESS, SIGNED, "Authorization", "private-device", "rescue-password"):
                    self.assertNotIn(secret, json.dumps(line))
        return self.lines[-1]

    def ok(self, method, **args):
        last = self.ask(method, **args)
        self.assertEqual(list(last), ["ok"], last)
        return last["ok"]

    def error(self, kind, method, **args):
        last = self.ask(method, **args)
        self.assertEqual(list(last), ["error"], last)
        self.assertEqual(last["error"]["kind"], kind, last)
        self.assertTrue(last["error"]["text"])
        return last["error"]["text"]

    def test_device_login(self):
        self.token = {}
        login = self.ok("sign_in")
        self.assertEqual(login["show"], "https://login.example/x")
        self.assertEqual(login["code"]["user_code"], "WDJB-MJHT")
        self.assertEqual(self.api.calls, [("POST", AUTH + "/auth/device", {"client_id": "scp", "scope": "offline_access openid"})])
        self.api.pending = ["authorization_pending"]
        self.token = self.ok("sign_in", code=login["code"])["token"]
        self.assertEqual(self.token["refresh_token"], SECRET)
        self.assertEqual(set(self.token), {"refresh_token", "at"})
        self.assertEqual(len(self.api.calls), 3)
        self.assertIn("say", self.lines[0])
        self.assertNotIn(ACCESS, str(self.lines))
        self.assertEqual(self.ok("account"), {"id": "94774"})

    def test_expired_code_and_missing_or_expired_login(self):
        code = self.ok("sign_in")["code"]
        code["expires_at"] = 0
        self.assertIn("nobody confirmed", self.error("sign-in", "sign_in", code=code))
        self.token = {}
        self.assertIn("not logged in", self.error("sign-in", "servers"))
        self.assertEqual(len(self.api.calls), 1)
        self.token = {"refresh_token": "old"}
        self.assertIn("expired", self.error("sign-in", "servers"))

    def test_renewal_survives_a_lost_answer_and_an_unchanged_token_is_left_alone(self):
        self.api.fail, self.api.failure = API + "/servers", "cut"
        self.error("away", "servers")
        self.assertEqual(self.lines[0], {"token": self.token})
        self.assertEqual(self.token["refresh_token"], SECRET + "-new")
        self.assertGreater(self.token["at"], 1)
        self.api.rotate = False
        self.ok("account")
        self.assertEqual(len(self.lines), 1)

    def test_list_find_and_probe(self):
        self.assertEqual(self.ok("servers"), [{"id": "7", "name": "crumble", "address": "203.0.113.9", "label": "crumble · v2202 · 203.0.113.9"}])
        self.assertEqual(len([q for q in self.api.calls if q[1] == AUTH + "/token"]), 1)
        server = self.ok("server", id="7")
        self.assertEqual(server["raw"]["id"], 7)
        self.assertEqual((server["id"], server["name"], server["arch"], server["memory_mb"], server["state"]), ("7", "crumble", "AMD64", 2048, "on"))
        self.assertEqual(server["addresses"], ["203.0.113.9", "203.0.113.10"])
        for word in ("7", "crumble", "crumble.internal", "v2202", "203.0.113.9"):
            self.assertEqual(self.ok("find", word=word), server)
        self.assertIn(("GET", API + "/servers?ip=203.0.113.9", None), self.api.calls)
        self.assertIn("names no netcup server", self.error("not-found", "find", word="absent"))
        self.api.servers *= 2
        self.assertIn("names 2 netcup servers", self.error("not-found", "find", word="crumble"))
        self.api.ips = []
        self.assertEqual(self.ok("servers"), [])

    def test_disks_and_format_only_the_named_disk(self):
        disk, = self.ok("disks", id="7")
        self.assertEqual((disk["name"], disk["size_gb"]), ("sda", 40))
        self.assertEqual(self.ok("server", id="7")["disks"], [{"name": "sda", "size_gb": 40, "key": disk["key"]}])
        self.api.disk["id"] += 1
        self.assertNotEqual(self.ok("disks", id="7")[0]["key"], disk["key"])
        self.ok("format_disk", id="7", name="sda")
        self.assertEqual(self.api.calls[-2:], [("POST", SERVER + "/disks/sda:format", None), ("GET", API + "/tasks/t1", None)])

    def test_device_names_for_the_installer(self):
        for driver, device in [("SATA", "/dev/sda"), ("VIRTIO", "/dev/vda"), ("VIRTIO_SCSI", "/dev/sda"), ("IDE", "/dev/sda"), ("other", None)]:
            self.api.disk["storageDriver"] = driver
            disk, = self.ok("disks", id="7")
            self.assertEqual((disk["driver"], disk["device"]), (driver, device))

    def test_power_waits_for_the_task_and_then_for_live_state(self):
        self.api.tasks, self.api.states = ["RUNNING", "FINISHED"], ["RUNNING", "SHUTOFF"]
        self.ok("power", id="7", on=False)
        self.assertIn({"say": "powering off"}, self.lines)
        self.assertEqual(self.api.calls[1:], [("PATCH", SERVER + "?stateOption=POWEROFF", {"state": "OFF"})]
                         + [("GET", API + "/tasks/t1", None)] * 2 + [("GET", SERVER + "?loadServerLiveInfo=true", None)] * 2)
        self.assertEqual(self.ok("state", id="7"), "off")
        self.ok("power", id="7", on=True)
        self.assertIn(("PATCH", SERVER, {"state": "ON"}), self.api.calls)
        self.ok("boot_order", id="7", order=["HDD", "CDROM"])
        self.assertIn(("PATCH", SERVER, {"bootorder": ["HDD", "CDROM"]}), self.api.calls)
        self.api.state = "PAUSED"
        self.assertEqual(self.ok("state", id="7"), "PAUSED")

    def test_upload_and_remove(self):
        path = self.tmp / "master.iso"
        data = b"ISO" * 1000000
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        self.ok("upload", key="a b.iso", file=str(path), sha256=digest)
        self.assertTrue(any("uploading" in line.get("say", "") for line in self.lines))
        self.assertEqual(self.api.upload, ("/store?signature=" + SIGNED, digest, None, "application/octet-stream"))
        self.assertGreater(len(self.api.pieces), 1)
        self.assertEqual(sum(self.api.pieces), len(data))
        self.assertEqual(self.ok("stored"), ["a b.iso"])
        self.ok("delete_media", key="a b.iso")
        self.assertEqual(self.ok("stored"), [])
        self.assertIn(("DELETE", ISOS + "/a%20b.iso", None), self.api.calls)

    def test_wrong_checksum_does_not_attach_or_erase_anything(self):
        path = self.tmp / (SECRET + ".iso")
        path.write_bytes(b"bad")
        text = self.error("refused", "upload", key="mine", file=str(path), sha256="0" * 64)
        self.assertIn("changed during upload. Nothing was attached.", text)
        self.assertEqual(self.api.upload[1], hashlib.sha256(b"bad").hexdigest())
        self.assertEqual(self.api.calls[-1][0], "PUT")

    def test_thin_image_is_sent_whole_including_bytes_beyond_the_stock_image(self):
        path, base = self.tmp / "master.iso.thin", self.tmp / "base.iso"
        base.write_bytes(b"a" * 100000)
        data = b"a" * 65535 + b"new" + b"a" * (100000 - 65538) + b"end"
        digest = hashlib.sha256(data).hexdigest()
        path.write_text(json.dumps({"base": str(base), "size": len(data), "stock": [100000, base.stat().st_mtime_ns],
                                    "ranges": [[65535, base64.b64encode(b"new").decode()], [100000, base64.b64encode(b"end").decode()]]}))
        self.ok("upload", key="thin.iso", file=str(path), sha256=digest)
        self.assertEqual(self.api.upload[1], digest)
        base.write_bytes(b"other")
        self.assertIn("stock image", self.error("refused", "upload", key="thin.iso", file=str(path), sha256=digest))

    def test_an_unknown_drive_is_not_an_empty_one(self):
        self.assertIsNone(self.ok("attached", id="7"))
        self.ok("attach", id="7", key="x.iso")
        self.assertIn(("POST", SERVER + "/iso", {"userIsoName": "x.iso", "changeBootDeviceToCdrom": True}), self.api.calls)
        self.assertEqual(self.ok("attached", id="7"), "x.iso")
        self.ok("detach", id="7")
        self.assertIsNone(self.ok("attached", id="7"))
        for self.api.drive in ({}, {"isoAttached": True}, {"isoAttached": True, "iso": ""}):
            self.assertIn("Cannot tell", self.error("refused", "attached", id="7"))

    def test_snapshots(self):
        self.api.snaps = [{"name": "mine", "creationTime": "2026-12-01"}]
        self.assertEqual(self.ok("snapshot_problems", id="7", online=True), ["too many snapshots", "full"])
        self.assertEqual(self.api.calls[-1], ("POST", SERVER + "/snapshots:dryrun", {"onlineSnapshot": True}))
        self.ok("snapshot", id="7", name="before boot", description="test", online=False)
        first, last = self.ok("snapshots", id="7")
        self.assertEqual(first["name"], "mine")
        self.assertEqual(last, {"name": "before boot", "description": "test", "onlineSnapshot": False, "creationTime": "2026-12-28"})
        self.ok("revert", id="7", name="before boot")
        self.assertIn(("POST", SERVER + "/snapshots/before%20boot/revert", None), self.api.calls)
        self.ok("delete_snapshot", id="7", name="before boot")
        self.assertEqual(self.ok("snapshots", id="7"), [first])

    def test_rescue(self):
        self.ok("rescue_on", id="7")
        self.assertEqual(self.ok("rescue", id="7"), {"active": True, "password": "rescue-password"})
        self.ok("rescue_off", id="7")
        self.assertEqual(self.ok("rescue", id="7"), {"active": False, "password": None})
        self.assertFalse(any(m == "PATCH" for m, _, _ in self.api.calls))

    def test_failure_kinds_and_no_echo(self):
        self.api.fail = API + "/servers"
        for status, kind in [(401, "sign-in"), (403, "refused"), (404, "not-found"), (409, "busy"), (429, "busy"), (500, "away")]:
            with self.subTest(status=status):
                self.api.failure = status
                self.assertIn(str(status), self.error(kind, "servers"))
        self.api.fail, self.api.failure = AUTH + "/auth/device", 500
        self.error("away", "sign_in")
        self.api.fail, self.api.failure = "/store", 409
        path = self.tmp / "test.iso"
        path.write_bytes(b"x")
        self.assertIn("storage refused", self.error("busy", "upload", key="x", file=str(path), sha256="wrong"))
        self.api.tasks = ["ERROR"]
        self.assertIn("failed", self.error("refused", "snapshot", id="7", name=SECRET, description="", online=True))

    def test_net_cuts_hangs_and_broken_answers(self):
        for self.api.failure in ("cut", "partial", "bad", "hang"):
            with self.subTest(failure=self.api.failure):
                self.api.fail = SERVER + "/iso"
                text = self.error("away", "attached", id="7")
                if self.api.failure in ("cut", "hang"):
                    self.assertIn("the ISO on server 7", text)
                    self.assertIn("try again in a minute", text)
        self.api.fail, self.api.failure = AUTH + "/token", "cut"
        self.assertIn("the login", self.error("away", "servers"))

    def test_a_slow_error_page_keeps_its_status_and_a_trickle_cannot_keep_a_call_open(self):
        self.api.fail, self.api.failure = API + "/servers", "error-page"
        self.error("busy", "servers")
        self.api.failure = "trickle"
        self.error("away", "servers")

    def test_a_lost_upload_answer_names_neither_the_token_nor_the_storage_url(self):
        self.api.fail, self.api.failure = "/store", "cut"
        path = self.tmp / (ACCESS + ".iso")
        path.write_bytes(b"ISO")
        self.assertIn("ISO upload", self.error("away", "upload", key="test.iso", file=str(path), sha256="wrong"))

    def test_only_the_named_methods_and_valid_power_commands(self):
        for method in ("create", "_http", "__init__", "api", "wait"):
            self.error("not-able", method)
        self.error("refused", "power", id="7", on="false")
        self.error("refused", "power", id="7.5", on=False)
        self.assertFalse(self.api.calls)

    def test_tokens_in_arguments_are_never_repeated_in_progress_or_errors(self):
        for name in (self.api.refresh, self.api.refresh + "-new-new", ACCESS):
            self.api.tasks = ["ERROR"]
            self.error("refused", "format_disk", id="7", name=name)
        self.error("not-found", "find", word=self.api.refresh)

    def test_a_task_that_never_finishes_and_a_server_that_never_switches_off(self):
        client = provider.Netcup(self.token, self.api.url)
        for task in ({"uuid": "t1"}, None):
            with self.subTest(task=task), mock.patch.object(client, "_api", return_value={"state": "RUNNING"}), \
                    mock.patch.object(client, "state", return_value="on"), mock.patch.object(client, "_say"), \
                    mock.patch.object(time, "monotonic", side_effect=[0, 0, provider.TASK_TIMEOUT]), mock.patch.object(time, "sleep"):
                with self.assertRaisesRegex(provider.Error, "powering off did not finish"):
                    client._wait(task, "powering off", 7, "off")

    def test_slow_down(self):
        client = provider.Netcup({}, self.api.url)
        code = client.sign_in()["code"]
        self.api.pending = ["slow_down"]
        with mock.patch.object(time, "sleep") as sleep, mock.patch.object(client, "_say"):
            self.assertEqual(client.sign_in(code)["token"]["refresh_token"], SECRET)
            self.assertEqual(sleep.call_args_list, [mock.call(1), mock.call(6)])

    def test_progress_and_read_sizes_at_the_sending_end(self):
        path = self.tmp / "master.iso"
        path.write_bytes(b"a" * (4 << 20))
        client = provider.Netcup(self.token, self.api.url)
        sizes, read = [], provider._Told.read

        def piece(stream, n):
            sizes.append(n)
            return read(stream, n)

        with mock.patch.object(provider._Told, "read", piece), mock.patch.object(provider._Told, "EVERY", 0), \
                mock.patch.object(client, "_say") as say, mock.patch.object(provider, "send"):
            client.upload("x.iso", str(path))
        self.assertGreater(len(sizes), 4)
        self.assertTrue(all(0 < size <= 1 << 20 for size in sizes))
        say.assert_any_call("4 of 4 MB uploaded")

    def test_a_large_thin_range_is_decoded_in_pieces(self):
        path, base = self.tmp / "master.iso.thin", self.tmp / "stock.iso"
        base.write_bytes(b"0123456789")
        own = b"abc" * 1000000 + b"x"
        data = b"01234" + own
        path.write_text(json.dumps({"base": str(base), "size": len(data), "stock": [10, base.stat().st_mtime_ns],
                                    "ranges": [[5, base64.b64encode(own).decode()]]}))
        client = provider.Netcup(self.token, self.api.url)
        with mock.patch.object(base64, "b64decode", wraps=base64.b64decode) as decode, mock.patch.object(provider, "send"):
            client.upload("x.iso", str(path), hashlib.sha256(data).hexdigest())
        self.assertGreater(decode.call_count, 1)
        self.assertLessEqual(max(len(call.args[0]) for call in decode.call_args_list), 1 << 20)
