"""Loopback HTTP and contract tests shared by the three new standalone programs."""
import email.utils
import http.server
import json
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from unittest import mock

from tests import check

ACCESS = "bearer-of-the-test"
PASSWORD = "password of the test /+&"
SECRET = "client-secret-of-the-test"
ECHO = "Authorization: Bearer " + ACCESS + " " + PASSWORD + " " + SECRET
IP = "203.0.113.7"
V6 = "2001:db8::7"
CREATE = dict(name="new-pear", offer="small", place="EU", ssh_key="123", user_data="#cloud-config\n")
FORM = dict(client_id="client", client_secret=SECRET, username="person@example.org", password=PASSWORD)
AUTH = "/auth/realms/contabo/protocol/openid-connect/token"


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, code, payload=None, **headers):
        if code == "cut":
            return
        data = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(400 if code == "short" else code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data) + (code == "short")))
        self.end_headers()
        self.wfile.write(data)

    def serve(self):
        api = self.server.api
        method = self.command
        path, _, query = self.path.partition("?")
        params = dict(urllib.parse.parse_qsl(query))
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.urls.append(self.path)
        self.server.requests.append(self.headers.get("x-request-id"))
        if path == AUTH:
            self.server.forms.append(dict(urllib.parse.parse_qsl(raw.decode())))
            if (self.headers.get("Authorization") or method != "POST"
                    or self.headers.get_content_type() != "application/x-www-form-urlencoded"):
                return self.send(400)
            if api.redirect_login:
                return self.send(307, {"message": ECHO}, Location=api.url + "/other")
            if self.server.forms[-1] != dict(FORM, grant_type="password"):
                return self.send(400, {"error_description": ECHO})
            return self.send(200, {"access_token": ACCESS})
        body = json.loads(raw) if raw else None
        api.calls.append((method, path, body, params))
        if self.headers.get("Authorization") != "Bearer " + ACCESS:
            return self.send(401, {"message": ECHO})
        if raw and self.headers.get_content_type() != "application/json":
            return self.send(400)
        if api.failures.get((method, path)):
            code, headers = api.failures[method, path].pop(0)
            return self.send(code, {"message": ECHO}, **headers)
        if path == api.collection:
            if method == "GET":
                return self.send(200, api.page(api.records, params, api.key))
            if method == "POST":
                api.records.append(api.record(9, body[api.name_field]))
                if api.lose:
                    return self.send("cut")
                return self.send(*api.created(api.records[-1]))
        if path == api.single and method == "GET":
            if api.states:
                api.records[1]["status"] = api.states.pop(0)
            return self.send(200, api.detail(api.records[1]))
        if method == "GET" and path.startswith(api.collection + "/"):
            for record in api.records:
                if path == "%s/%s" % (api.collection, record.get("id", record.get("instanceId"))):
                    if api.new_states:
                        record["status"] = api.new_states.pop(0)
                    return self.send(200, api.detail(record))
        return self.send(*api.reply(method, path, body, params))

    do_GET = do_POST = do_PUT = do_DELETE = serve


class API:
    name_field = "name"
    login = {"token": ACCESS}
    arch = None
    busy_status = 409
    delete_answer = None
    lose = stuck = failed = redirect_login = False
    tasks = None
    reset = 1  # the wait after a 429 whose RateLimit-Reset is nine seconds away

    def __init__(self):
        self.new_states = []
        self.single = self.collection + "/7"
        self.calls, self.states, self.commands, self.failures = [], [], [], {}
        self.records = [self.record(6, "plum"), self.record(7, "pear")]
        self.snap_ids = [6, 7]

    def fail(self, method, path, *codes, **headers):
        self.failures[method, path] = [(code, headers) for code in codes]

    def change(self, command):
        self.commands.append(command)
        if self.failed:
            self.states = ["error"]
        elif command == self.start or command == "restart":
            self.states = [self.running]
        elif command == self.stop or (command == "shutdown" and not self.stuck):
            self.states = [self.off]
        elif command == "rescue":
            self.states = ["rescue"]

    def paths(self):
        return [(m, p) for m, p, _, _ in self.calls]

    def changes(self):
        return [(m, p, b) for m, p, b, _ in self.calls if m != "GET"]


class Orders:
    """The same saved-token contract for all five rental programs."""

    def test_definite_refusal_releases_the_name(self):
        for status in (403, 422):
            self.fail_order(status)
            answer = self.ask("create", **self.create)
            self.assertEqual(answer["error"]["kind"], "refused")
            self.assertIn("HTTP %d" % status, answer["error"]["text"])
            self.assertEqual(len(self.renewals), 2)
            self.assertNotEqual(self.renewals[0], self.token)
        self.assertEqual(self.order_count(), 2)

    def test_uncertain_order_is_not_repeated(self):
        for status in (408, 409, 425, 429, 503, self.unreadable, "short"):
            with self.subTest(status=status):
                args = dict(self.create, name="order-%s" % status)
                self.fail_order(status)
                count = self.order_count()
                self.assertIn("error", self.ask("create", **args))
                self.assertEqual(len(self.renewals), 1)
                saved = self.token
                answer = self.ask("create", **args)
                self.assertEqual(self.order_count(), count + 1)
                self.assertEqual(self.token, saved)
                self.assertRegex(answer["error"]["text"], r"^Check the .+(console|Console|Panel).+\. "
                                 r"If there is none, sign in again and order anew\.$")

    def test_sign_in_clears_an_invisible_order(self):
        self.fail_order("cut")
        self.error("away", "create", **self.create)
        self.assertTrue(self.token["orders"])
        self.token = self.ok("sign_in", **self.login)["token"]
        self.assertNotIn("orders", self.token)
        self.fail_order("cut")
        self.error("away", "create", **self.create)
        self.assertEqual(self.order_count(), 2)


class Hosting(Orders):
    """A mixin. Each TestCase supplies an API, a module and its client class."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.api = self.stub()
        self.program = Path(self.provider.__file__).resolve()
        self.http = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.api = self.api
        self.http.urls, self.http.requests, self.http.forms = [], [], []
        self.api.url = self.url = "http://127.0.0.1:%d" % self.http.server_port
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.token = self.login = self.api.login

    create = CREATE
    unreadable = 201  # The failure fixture returns a message without a server.

    def fail_order(self, status):
        self.api.fail("POST", self.api.collection, status)

    def order_count(self):
        return self.api.paths().count(("POST", self.api.collection))

    def ask(self, method, **args):
        q = {"do": method, "args": args, "token": self.token, "api": self.url}
        result = subprocess.run([sys.executable, "-I", "-B", "-S", str(self.program)], input=json.dumps(q) + "\n",
                                cwd=self.tmp, text=True, capture_output=True, timeout=9)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertEqual(list(self.tmp.iterdir()), [])
        self.lines = [json.loads(line) for line in result.stdout.splitlines()]
        # Kiwi saves renewals on receipt, even when the final answer is an error.
        self.renewals = [line["token"] for line in self.lines[:-1] if "token" in line]
        for line in self.lines[:-1]:
            if "token" in line:
                self.assertEqual(list(line), ["token"])
                self.token = line["token"]
                self.assertIsInstance(self.token, dict)
        self.lines[:-1] = [line for line in self.lines[:-1] if "token" not in line]
        for line in self.lines[:-1]:
            self.assertEqual(list(line), ["say"])
        for secret in (ACCESS, PASSWORD, SECRET, "Authorization", "rescue-password", "wrong-token"):
            for line in self.lines:
                if "error" in line or "say" in line:
                    self.assertNotIn(secret, str(line))
            for url in self.http.urls:
                self.assertNotIn(secret, urllib.parse.unquote_plus(url))
        if self.api.login == FORM:
            ids = [uuid.UUID(x) for x in self.http.requests]
            self.assertTrue(all(x.version == 4 for x in ids))
            self.assertEqual(len(ids), len(set(ids)))
        return self.lines[-1]

    def ok(self, method, **args):
        answer = self.ask(method, **args)
        self.assertEqual(list(answer), ["ok"], answer)
        return answer["ok"]

    def error(self, kind, method, **args):
        answer = self.ask(method, **args)
        self.assertEqual(list(answer), ["error"], answer)
        self.assertEqual(answer["error"]["kind"], kind, answer)
        self.assertTrue(answer["error"]["text"])

    def test_manifest_and_login(self):
        manifest = check.manifest(self.program.parent)
        self.assertEqual(manifest["status"], "untested")
        self.assertEqual({f["key"] for f in manifest["fields"]}, set(self.api.login))
        for field in manifest["fields"]:
            if field["key"] in ("token", "password", "client_secret"):
                self.assertTrue(field["secret"])
        self.assertEqual(manifest["api"], self.api.hosts)
        self.token = {}
        self.error("sign-in", "account")
        self.assertFalse(self.http.urls)
        for field in self.api.login:
            self.error("sign-in", "sign_in", **dict(self.api.login, **{field: ""}))
        self.assertFalse(self.http.urls)
        wrong = dict(FORM, password="wrong-token") if self.api.login == FORM else {"token": "wrong-token"}
        self.error("sign-in", "sign_in", **wrong)
        self.api.calls.clear()
        self.token = self.ok("sign_in", **self.api.login)["token"]
        self.assertEqual(self.token, self.api.login)
        self.assertEqual(self.api.calls, [("GET", self.api.collection, None, self.api.probe)])
        self.assertEqual(self.ok("account"), self.api.account)
        self.api.fail("GET", self.api.collection, 401)
        self.error("sign-in", "sign_in", **self.api.login)

    def test_default_hosts_and_verified_tls(self):
        # Exercise the actual connection builder without contacting the company.
        p = self.provider
        client = self.client(self.token)
        with mock.patch.object(p.http.client, "HTTPSConnection") as https:
            response = https.return_value.getresponse.return_value.__enter__.return_value
            response.status = 401
            with self.assertRaises(p.Error):
                client.account()
            call = https.call_args
            context = call.kwargs["context"]
            self.assertTrue(context.check_hostname)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            hosts = self.api.hosts
            self.assertEqual("https://" + call.args[0], hosts if isinstance(hosts, str) else hosts[1])
            if isinstance(hosts, list):
                self.assertEqual(client.base, hosts[0])
        self.url = "http://example.invalid"
        self.error("refused", "account")
        self.url = "http://user:pass@127.0.0.1:%s" % self.http.server_port
        self.error("refused", "account")
        self.assertFalse(self.http.urls)

    def test_redirect_is_never_followed(self):
        for code in (302, 307):
            self.api.fail("GET", self.api.collection, code, Location=self.url + "/other")
            self.error("refused", "servers")
        self.assertEqual(self.api.paths(), [("GET", self.api.collection)] * 2)

    def test_server_pages_addresses_and_disk_key(self):
        rows = self.ok("servers")
        self.assertEqual([r["id"] for r in rows], ["6", "7"])
        self.assertEqual(rows[1]["address"], IP)
        self.assertIn("pear", rows[1]["label"])
        server = self.ok("server", id="7")
        self.assertEqual(server["raw"], self.api.records[1])
        self.assertEqual((server["id"], server["name"], server["arch"], server["memory_mb"], server["state"]),
                         ("7", "pear", self.api.arch, 2048, "on"))
        self.assertEqual(server["addresses"][:2], [IP, V6])
        disk, = server["disks"]
        self.assertEqual(disk["size_gb"], 40)
        self.assertTrue(disk["name"] and disk["key"])
        other = self.client(self.token, self.url)._describe(self.api.records[0])
        self.assertNotEqual(disk["key"], other["disks"][0]["key"])
        for word in ("7", "pear", IP, V6):
            self.assertEqual(self.ok("find", word=word), server)
        self.error("not-found", "find", word=SECRET)
        self.api.records.append(self.api.record(8, "pear"))
        self.error("not-found", "find", word="pear")

    def test_invalid_ids_bad_power_and_unsupported_methods(self):
        for sid in ("../7", "7/../8", "7?tag=x", "7%2F8", "7\n", "７", "-1", "3.5", True, None, 7.5):
            self.error("refused", "delete", id=sid)
        self.error("refused", "power", id="7", on="false")
        self.error("not-able", "_api", method_name="GET")
        self.error("not-able", "boot_order", id="7", order=["HDD"])
        self.error("not-able", "format_disk", id="7", name="primary")
        self.error("not-able", "disks", id="7")
        self.assertFalse(self.http.urls)

    def test_retries_obey_headers_and_stop(self):
        api = self.api
        api.fail("GET", api.collection, 429, 503, **{"Retry-After": "0"})
        self.ok("account")
        self.assertEqual(len(api.calls), 3)
        for code, kind in [(429, "busy"), (502, "away")]:
            api.calls.clear()
            api.fail("GET", api.collection, *([code] * 5), **{"Retry-After": "0"})
            self.error(kind, "account")
            self.assertEqual(len(api.calls), 3)
        with mock.patch.object(time, "sleep") as sleep, mock.patch.object(time, "time", return_value=100):
            for code, headers, seconds in [(429, {"Retry-After": "7"}, 7), (429, {"RateLimit-Reset": "109"}, api.reset),
                                           (503, {"RateLimit-Reset": "109"}, 1),
                                           (429, {"Retry-After": email.utils.formatdate(105, usegmt=True)}, 5)]:
                api.fail("GET", api.collection, code, **headers)
                self.client(self.token, self.url).account()
                sleep.assert_called_with(seconds)
        api.fail("GET", api.collection, 429, **{"Retry-After": "999999"})
        self.error("away", "account")

    def test_power_and_live_state(self):
        api = self.api
        self.assertIsNone(self.ok("power", id="7", on=False))
        self.assertEqual(api.commands, ["shutdown"])
        self.assertEqual(api.paths()[-1], ("GET", api.single))
        if api.tasks:
            self.assertEqual(api.paths()[-2], ("GET", api.tasks))
        self.assertEqual(self.ok("state", id="7"), "off")
        self.ok("power", id="7", on=False)
        self.ok("power", id="7", on=True)
        self.assertEqual(api.commands, ["shutdown", api.start])
        self.assertEqual(self.ok("state", id="7"), "on")
        api.states = [api.intermediate]
        self.assertEqual(self.ok("state", id="7"), api.intermediate)
        self.error("busy", "power", id="7", on=False)
        self.assertEqual(len(api.changes()), 2)

    def test_grace_before_force_and_timeout(self):
        api, p = self.api, self.provider
        api.stuck = True
        with mock.patch.object(p, "time") as clock, mock.patch.object(p, "send"):
            clock.monotonic.return_value = 0

            def advance(seconds):
                self.assertEqual(api.commands, ["shutdown"])
                clock.monotonic.return_value += seconds

            clock.sleep.side_effect = advance
            self.client(self.token, self.url).power("7", False)
            self.assertEqual(clock.monotonic.return_value, 60)
        self.assertEqual(api.commands, ["shutdown", api.stop])
        self.assertEqual(api.records[1]["status"], api.off)
        api.stuck = False
        with mock.patch.object(p, "TASK_TIMEOUT", 1), mock.patch.object(p, "send"):
            # Acknowledged, but the live state never catches up.
            with mock.patch.object(api, "change"):
                with self.assertRaises(p.Error) as failure:
                    self.client(self.token, self.url).power("7", True)
            self.assertEqual(failure.exception.kind, "away")

    def test_live_state_can_lag_a_completed_action(self):
        api, p = self.api, self.provider

        def lag(command):
            api.commands.append(command)
            api.states = [api.running, api.off]

        with mock.patch.object(api, "change", side_effect=lag), mock.patch.object(p, "send"), mock.patch.object(time, "sleep") as pause:
            self.client(self.token, self.url).power("7", False)
        self.assertEqual(api.commands, ["shutdown"])
        self.assertFalse(api.states)
        pause.assert_called_once_with(p.POLL_SECONDS)

    def test_incomplete_listing_or_wrong_server_stops_before_a_write(self):
        api = self.api
        page = api.page

        def incomplete(rows, params, key):
            result = page(rows, params, key)
            if "_pagination" in result:
                result["_pagination"]["totalElements"] += 1
            elif "links" in result:
                result["meta"]["total"] += 1
            else:
                result["meta"]["pagination"]["total_entries"] = len(rows) + 1
            return result

        with mock.patch.object(api, "page", side_effect=incomplete):
            self.error("away", "create", **CREATE)
        api.records[1] = api.record(99, "not-pear")
        self.error("away", "power", id="7", on=False)
        self.assertFalse(api.changes())

    def test_busy_and_failed_actions_do_not_trigger_force(self):
        api = self.api
        api.fail("POST", api.shutdown, api.busy_status)
        self.error("busy", "power", id="7", on=False)
        api.failed = True
        self.error("refused", "power", id="7", on=False)
        self.assertEqual(api.commands, ["shutdown"])
        self.assertEqual(len(api.changes()), 2)

    def test_lost_create_then_retry_finds_last_page(self):
        api = self.api
        api.lose = True
        self.error("away", "create", **CREATE)
        self.assertEqual(api.paths(), [("GET", api.collection)] * 2 + [("POST", api.collection)])
        self.assertEqual(api.changes(), [("POST", api.collection, api.create_body)])
        self.assertEqual(self.ok("create", **CREATE), {"id": "9", "name": CREATE["name"]})
        self.assertEqual(len(api.changes()), 1)
        api.records.append(api.record(10, CREATE["name"]))
        self.error("not-found", "create", **CREATE)
        self.assertEqual(len(api.changes()), 1)

    def test_only_successful_delete_releases_the_name(self):
        api = self.api
        args = dict(CREATE, name="pear")
        self.ok("create", **args)
        saved = self.token
        api.fail(*api.deletion[:2], 403)
        self.error("refused", "delete", id="7")
        self.assertEqual(self.token, saved)
        api.calls.clear()
        self.assertEqual(self.ok("delete", id="7"), api.delete_answer)
        self.assertEqual(api.paths()[:2], [("GET", api.single), api.deletion[:2]])
        self.assertNotIn("pear", self.token["orders"])
        api.records.pop()
        self.assertEqual(self.ok("create", **args)["id"], "9")
        self.assertEqual(self.order_count(), 1)

    def test_refused_read_after_acceptance_keeps_order(self):
        api = self.api
        api.fail("GET", api.collection + "/9", 403)
        self.error("refused", "create", **CREATE)
        api.records.pop()
        self.error("refused", "create", **CREATE)
        self.assertEqual(self.order_count(), 1)

    def test_create_and_delete_only_one_id(self):
        api = self.api
        self.assertEqual(self.ok("create", **CREATE), {"id": "9", "name": CREATE["name"]})
        self.assertEqual(self.ok("delete", id="7"), api.delete_answer)
        self.assertEqual(api.changes(), [("POST", api.collection, api.create_body), api.deletion])

    def test_create_names_the_id_and_waits_until_the_server_runs(self):
        api, p = self.api, self.provider
        api.new_states = [api.intermediate if api.intermediate != "migrating" else "initializing", api.running]
        with mock.patch.object(p, "send") as said, mock.patch.object(time, "sleep"):
            self.assertEqual(self.client(self.token, self.url).create(**CREATE)["id"], "9")
        self.assertIn(" 9 ", next(c.kwargs["say"] for c in said.call_args_list if "say" in c.kwargs))
        self.assertFalse(api.new_states)
        self.assertEqual(api.paths()[-1], ("GET", api.collection + "/9"))
        # The answer to an order that was lost: the server is found, and waited for as well.
        api.new_states = [api.intermediate if api.intermediate != "migrating" else "initializing", api.running]
        with mock.patch.object(p, "send"), mock.patch.object(time, "sleep"):
            self.assertEqual(self.client(self.token, self.url).create(**CREATE)["id"], "9")
        self.assertFalse(api.new_states)
        self.assertEqual(len(api.changes()), 1)

    def test_failed_lookup_or_write_never_replayed(self):
        api = self.api
        api.fail("GET", api.collection, 403)
        self.error("refused", "create", **CREATE)
        self.assertFalse(api.changes())
        for code, kind in [(503, "away"), (429, "busy")]:
            for method, path, args in [("create", api.collection, dict(CREATE, name=str(code))), ("delete", api.deletion[1], {"id": "7"})]:
                api.calls.clear()
                verb = "POST" if method == "create" else api.deletion[0]
                api.fail(verb, path, code, **{"Retry-After": "0"})
                self.error(kind, method, **args)
                if method == "create":
                    self.error("refused", method, **args)
                self.assertEqual(len(api.changes()), 1)

    def test_no_retry_of_power_write_or_echo_of_arguments(self):
        api = self.api
        api.fail("POST", api.shutdown, 503)
        self.error("away", "power", id="7", on=False)
        self.assertEqual(len(api.changes()), 1)
        self.error("not-found", "delete_snapshot", id="7", name=ACCESS)
        self.error("not-found", "find", word=PASSWORD)
        self.assertEqual(len(api.changes()), 1)

    def test_offers(self):
        self.assertEqual(self.ok("offers"), self.api.offers)

    def test_snapshots_scoped_to_one_server(self):
        api = self.api
        self.assertEqual(self.ok("snapshot_problems", id="7", online=True), [])
        self.assertTrue(self.ok("snapshot_problems", id="7", online=False))
        self.error("busy", "snapshot", id="7", online=False, name="later")
        self.assertFalse(api.changes())
        self.ok("snapshot", id="7", name="copy", description="save", online=True)
        snapshot, = self.ok("snapshots", id="7")
        self.assertEqual(snapshot["name"], "copy")
        self.ok("revert", id="7", name="copy")
        self.ok("delete_snapshot", id="7", name="copy")
        self.assertEqual(api.changes(), api.snapshot_calls)
        api.snap_ids.append(7)
        self.error("not-found", "revert", id="7", name="copy")
        self.error("not-found", "delete_snapshot", id="7", name="copy")
        self.assertEqual(api.changes(), api.snapshot_calls)

    def test_invisible_order_after_a_cut_is_never_repeated(self):
        api = self.api
        api.lose = True
        self.error("away", "create", **CREATE)
        self.assertRegex(self.lines[-1]["error"]["text"], r"^Check the [^.]+(console|Console|Panel)[^.]+\.$")
        api.records.pop()
        api.lose = False
        for args in (CREATE, dict(CREATE, offer="changed")):
            answer = self.ask("create", **args)
            self.assertEqual(len(api.changes()), 1)
            self.assertRegex(answer["error"]["text"], "Contabo|DigitalOcean|Hetzner")
            self.assertIn("If there is none, sign in again and order anew.", answer["error"]["text"])

    def test_repeated_inventory_cannot_rent(self):
        self.api.records.append(self.api.records[0])
        self.error("away", "create", **CREATE)
        self.assertFalse(self.api.changes())

    def test_known_name_stays_used_after_disappearing(self):
        self.ok("create", **dict(CREATE, name="pear"))
        self.api.records.pop()
        self.assertIn("error", self.ask("create", **dict(CREATE, name="pear")))
        self.assertFalse(self.api.changes())

    def test_new_and_found_servers_must_run(self):
        api = self.api
        api.new_states = [api.off]
        self.assertIn("error", self.ask("create", **CREATE))
        for state in (api.off, "archive", "deleting", "error"):
            api.new_states = [state]
            with self.subTest(state=state):
                self.assertIn("error", self.ask("create", **CREATE))
        self.assertEqual(len(api.changes()), 1)

    def test_running_without_an_address(self):
        self.api.records[1].update(ipConfig=None, additionalIps=[], networks={}, public_net={}, private_net=[])
        answer = self.ask("create", **dict(CREATE, name="pear"))
        self.assertIn("address", answer["error"]["text"])
        self.assertFalse(self.api.changes())


class Locking:
    def test_locked_server_waits(self):
        api = self.api
        row = api.records[1]
        row["locked"] = True
        client = self.client(self.token, self.url)
        with mock.patch.object(self.provider, "send"), mock.patch.object(client, "_pause", side_effect=lambda _: row.update(locked=False)) as pause:
            self.assertEqual(client.create(**dict(CREATE, name="pear"))["id"], "7")
        pause.assert_called_once()
        self.assertFalse(api.changes())

    def test_boolean_is_not_an_address(self):
        for value in (True, False):
            self.assertIs(self.provider.same_address(value), value)
