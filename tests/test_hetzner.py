import unittest
from unittest import mock

from hetzner import provider
from tests.hosting import API, Hosting, Locking, IP, V6, ECHO, CREATE

SERVERS = "/v1/servers"
SERVER = SERVERS + "/7"
ACTION = SERVER + "/actions/"
PLAN = {"name": "small", "description": "Small", "architecture": "x86", "memory": 2, "disk": 40,
        "locations": [{"name": "EU", "available": True}, {"name": "other", "available": False}],
        "prices": [{"location": "EU", "price_monthly": {"net": "4", "gross": "5"}}]}
ISO = {"type": "public", "id": 13, "name": "install.iso"}


class HetznerAPI(API):
    hosts = "https://api.hetzner.cloud"
    collection, key = SERVERS, "servers"
    probe = {"per_page": "1"}
    account = {"name": "Hetzner Cloud project"}
    running, off, intermediate = "running", "off", "migrating"
    start, stop, shutdown = "poweron", "poweroff", ACTION + "shutdown"
    tasks = "/v1/actions/88"
    arch = "AMD64"
    create_body = {"name": "new-pear", "location": "EU", "server_type": "small", "ssh_keys": ["123"],
                   "image": "ubuntu-24.04", "user_data": CREATE["user_data"]}
    deletion = ("DELETE", SERVER, None)
    snapshot_calls = [("POST", ACTION + "create_image", {"type": "snapshot", "description": "copy\nsave"}),
                      ("POST", ACTION + "rebuild", {"image": "77"}), ("DELETE", "/v1/images/77", None)]
    offers = [{"id": "small", "title": "Small", "price": {"EU": "6.1900"}, "places": ["EU"], "memory_mb": 2048,
               "disk_gb": 40, "arch": "AMD64"}]
    pending = False

    def record(self, sid, name):
        return {"id": sid, "name": name, "status": "running", "created": "2026-03-01", "server_type": dict(PLAN),
                "public_net": {"ipv4": {"ip": IP if sid == 7 else None}, "ipv6": {"ip": V6 if sid == 7 else None}},
                "private_net": [{"ip": "10.0.0.%d" % sid, "alias_ips": ["10.0.1.%d" % sid]}],
                "iso": None, "rescue_enabled": False}

    def page(self, rows, params, key):
        p = int(params.get("page", 1))
        return {key: rows[p-1:p], "meta": {"pagination": {"page": p, "next_page": p+1 if p < len(rows) else None}}}

    def detail(self, record):
        return {"server": record}

    def created(self, row):
        return 201, {"server": row, "action": {"id": 88, "status": "running"}, "root_password": ECHO}

    def reply(self, method, path, body, params):
        if method == "GET":
            if path == "/v1/pricing":
                # The amounts are the example's at GET /pricing (cloud.spec.json, pricing.primary_ips).
                return 200, {"pricing": {"currency": "EUR", "primary_ips": [{"type": "ipv4", "prices": [
                    {"location": "EU", "price_monthly": {"net": "1.0000", "gross": "1.1900"}}]}]}}
            if path == self.tasks:
                status = "running" if self.pending else "error" if self.failed else "success"
                return 200, {"action": {"id": 88, "status": status, "error": {"message": ECHO}}}
            if path == "/v1/isos":
                return 200, self.page([dict(ISO, type="private", name="private"), ISO, dict(ISO, id=44, name=None)], params, "isos")
            if path == "/v1/images" and params.get("type") == "snapshot":
                rows = [{"type": "snapshot", "id": 70+i, "created_from": {"id": i}, "status": "available",
                         "description": "copy\nsave", "name": None, "created": "2026-12-01"} for i in self.snap_ids]
                return 200, self.page(rows, params, "images")
            if path == "/v1/server_types":
                return 200, self.page([dict(PLAN, locations=[]), PLAN], params, "server_types")
        if method == "DELETE":
            if path == SERVER:
                return 200, {"action": {"id": 88, "status": "running"}}
            if path == "/v1/images/77":
                return 204, None
        if method == "POST" and path.startswith(ACTION):
            action = path.removeprefix(ACTION)
            result = {"action": {"id": 88, "status": "running"}}
            self.change(action)
            if action == "enable_rescue":
                result["root_password"] = "rescue-password"
                self.records[1]["rescue_enabled"] = True
            if action == "disable_rescue":
                self.records[1]["rescue_enabled"] = False
            if action == "attach_iso":
                self.records[1]["iso"] = ISO
            if action == "detach_iso":
                self.records[1]["iso"] = None
            return 201, result
        return 404, None


class TestHetzner(Hosting, Locking, unittest.TestCase):
    provider, client, stub = provider, provider.Hetzner, HetznerAPI

    def test_public_isos_only(self):
        self.assertEqual(self.ok("stored"), ["install.iso", "44"])
        self.assertIsNone(self.ok("attached", id="7"))
        self.error("not-found", "attach", id="7", key="private")
        self.error("not-able", "upload", key="mine", file="absent", sha256="wrong")
        self.error("not-able", "delete_media", key="mine")
        self.ok("attach", id="7", key="install.iso")
        self.assertEqual(self.ok("attached", id="7"), "install.iso")
        self.ok("detach", id="7")
        self.assertIsNone(self.ok("attached", id="7"))
        self.assertEqual(self.api.changes(), [("POST", ACTION + "attach_iso", {"iso": "install.iso"}),
                                              ("POST", ACTION + "detach_iso", None)])
        self.api.records[1]["iso"] = dict(ISO, type="private")
        self.error("not-able", "detach", id="7")
        self.assertEqual(self.api.paths().count(("GET", self.api.tasks)), 2)

    def test_rescue_password_only_in_result(self):
        self.assertEqual(self.ok("rescue_on", id="7"), {"active": True, "password": "rescue-password"})
        self.assertTrue(self.ok("rescue", id="7")["active"])
        self.ok("rescue_off", id="7")
        self.assertFalse(self.ok("rescue", id="7")["active"])
        self.assertEqual(self.api.changes(), [("POST", ACTION + "enable_rescue", {"type": "linux64"}),
                                              ("POST", ACTION + "disable_rescue", None)])
        self.api.failed = True
        self.error("refused", "rescue_on", id="7")

    def test_arm_private_alias_and_lock(self):
        self.api.records[1]["server_type"]["architecture"] = "arm"
        self.api.records[1].update(locked=True, primary_disk_size=48)
        server = self.ok("find", word="10.0.1.7")
        self.assertEqual((server["arch"], server["disks"][0]["size_gb"]), ("ARM64", 48))
        self.error("busy", "power", id="7", on=False)
        self.assertFalse(self.api.changes())

    def test_answer_of_the_documentation_to_a_creation(self):
        # From the example for 201 at POST /servers in https://docs.hetzner.cloud/cloud.spec.json, without the prices.
        server = {"id": 42, "name": "my-server", "status": "initializing", "created": "2016-01-30T23:50:00Z",
                  "public_net": {"ipv4": {"ip": "1.2.3.4", "blocked": False, "dns_ptr": "server01.example.com"},
                                 "ipv6": {"ip": "2001:db8::/64", "blocked": False,
                                          "dns_ptr": [{"ip": "2001:db8::1", "dns_ptr": "server.example.com"}]}},
                  "private_net": [{"network": 4711, "ip": "10.0.0.2", "alias_ips": [], "mac_address": "86:00:ff:2a:7d:e1"}],
                  "server_type": {"id": 1, "name": "cpx22", "memory": 4, "disk": 80, "architecture": "x86"},
                  "rescue_enabled": False, "locked": False, "primary_disk_size": 50}
        reply = {"server": server, "action": {"id": 1, "command": "create_server", "status": "running"},
                 "next_actions": [{"id": 13, "command": "start_server", "status": "running"}], "root_password": "rescue-password"}
        asked = []

        def api(method, path, body=None, **query):
            asked.append((method, path))
            if path.startswith("/actions/"):
                return {"action": {"id": int(path.removeprefix("/actions/")), "status": "success"}}
            return reply if method == "POST" else {"server": dict(server, status="running")}

        client = self.client(self.token, self.url)
        with mock.patch.object(client, "_existing", return_value=None), mock.patch.object(client, "_api", side_effect=api), \
                mock.patch.object(provider, "send") as said:
            self.assertEqual(client.create("my-server", "cpx22", "nbg1"), {"id": "42", "name": "my-server"})
        self.assertEqual(asked, [("POST", "/servers"), ("GET", "/actions/1"), ("GET", "/actions/13"), ("GET", "/servers/42")])
        self.assertNotIn("rescue-password", str(said.call_args_list))
        self.assertEqual(client._describe(server)["addresses"], ["1.2.3.4", "2001:db8::1", "10.0.0.2"])

    def test_ipv6_network_is_found_by_its_first_address(self):
        self.api.records[1]["public_net"]["ipv6"]["ip"] = "2001:db8:1::/64"
        self.assertEqual(self.ok("find", word="2001:DB8:1:0::1")["id"], "7")

    def test_offers_leave_out_what_is_gone(self):
        # The second location of the example at GET /server_types: a deprecation whose last day has passed.
        gone = {"announced": "2018-02-28T00:00:00Z", "unavailable_after": "2018-05-31T00:00:00Z"}
        plan = dict(PLAN, locations=[{"name": "EU", "available": True, "deprecation": gone, "recommended": False}])
        with mock.patch.dict(PLAN, plan):
            self.assertEqual(self.ok("offers"), [])

    def test_rescue_that_was_booted_is_not_disarmed_again(self):
        self.ok("rescue_off", id="7")
        self.assertFalse(self.api.changes())

    def test_action_timeout_and_delete_wait(self):
        self.api.pending = True
        with mock.patch.object(provider, "TASK_TIMEOUT", 1):
            with self.assertRaises(provider.Error) as failure:
                self.client(self.token, self.url).delete("7")
        self.assertEqual(failure.exception.kind, "away")
        self.assertEqual(self.api.paths(), [("GET", SERVER), ("DELETE", SERVER), ("GET", self.api.tasks)])

    def test_missing_create_action_still_checks_next_actions(self):
        for name, fields in (("absent", {}), ("null", {"action": None})):
            def created(row):
                return 201, dict(fields, server=row, next_actions=[None, {"id": 88, "status": "running"}])

            with self.subTest(name=name), mock.patch.object(self.api, "created", side_effect=created):
                self.ok("create", **dict(CREATE, name=name))
                self.assertEqual(self.api.paths()[-2:], [("GET", self.api.tasks), ("GET", SERVERS + "/9")])
                self.api.records.pop()

    def test_deprecation_deadlines(self):
        for deadline in (None, "2099-12-31T23:59:59+02:00"):
            with mock.patch.dict(PLAN["locations"][0], deprecation={"unavailable_after": deadline}):
                self.assertEqual(self.ok("offers"), self.api.offers)
