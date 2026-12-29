"""Local Cloud API v6 including queued requests and two datacenters."""
import base64
import json
import time
import unittest
import urllib.parse
from unittest import mock

from ionos import provider
from tests.cloud import Cloud, ECHO, Handler, SECRET

BASE = "/cloudapi/v6"
DC = "00000000-0000-0000-0000-000000000001"
OTHER = "00000000-0000-0000-0000-000000000002"
SERVER = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
NEW = "11111111-2222-3333-4444-555555555555"
VOLUME = "99999999-8888-7777-6666-555555555555"
TEMPLATE = "dddddddd-1111-2222-3333-444444444444"
SID = DC + "/" + SERVER
DCS = "/datacenters"
SERVERS = DCS + "/" + DC + "/servers"
PATH = SERVERS + "/" + SERVER
STATUS = "/requests/task-1/status"
CREATE = dict(name="new", offer=TEMPLATE, place=DC, ssh_key="", user_data="")
BASIC = "Basic " + base64.b64encode(("user:" + SECRET).encode()).decode()


def server(uuid, name):
    return {"id": uuid, "properties": {"name": name, "ram": 2048, "hostname": name + ".internal",
                                       "vmState": "RUNNING", "cpuFamily": "INTEL_SKYLAKE"},
            "metadata": {"state": "AVAILABLE", "createdBy": "someone else"}}


class IonosHandler(Handler):
    def respond(self, raw):
        s = self.server
        url = urllib.parse.urlsplit(self.path)
        path, q = url.path.removeprefix(BASE), dict(urllib.parse.parse_qsl(url.query))
        body = json.loads(raw) if raw else None
        op = self.command, path
        s.calls.append((*op, q, body))
        if not url.path.startswith(BASE + "/"):
            return self.reply(404)
        if self.headers.get("Authorization") not in ("Bearer " + SECRET, BASIC):
            return self.reply(401, {"message": ECHO})
        if self.failure(op):
            return
        if self.command == "GET":
            if path == STATUS:
                state = s.tasks.pop(0) if s.tasks else "DONE"
                if isinstance(state, dict):
                    return self.reply(200, {"metadata": state})
                return self.reply(200, {"metadata": {"status": state, "message": ECHO}})
            if path == "/templates":
                return self.reply(200, {"items": [{"id": TEMPLATE, "properties": {"name": "Small", "cores": 1,
                                             "ram": 1024, "storageSize": 40, "category": "example"}},
                                                  {"id": NEW, "properties": {"name": "GPU", "cores": 8, "ram": 1024,
                                                   "storageSize": 40, "category": "example", "gpus": [{"count": 1}]}}]})
            if path.endswith("/nics") and path not in s.pages:
                return self.reply(200, {"items": []})
            if path in s.pages:
                rows = s.pages[path]
                offset = int(q.get("offset", 0))
                link = "https://elsewhere.invalid/more" if offset + 1 < len(rows) else None
                return self.reply(200, {"items": rows[offset:offset + 1], "offset": offset, "limit": 1,
                                        "_links": {"next": link}})
            if path == SERVERS + "/" + NEW:
                return self.reply(200, s.pages[SERVERS][-1])
            if path == PATH:
                if s.states:
                    s.record["properties"]["vmState"] = s.states.pop(0)
                return self.reply(200, s.record)
            return self.reply(404)
        if op == ("POST", SERVERS):
            created = server(NEW, body["properties"]["name"])
            s.pages[SERVERS].append(created)
            if s.lost:
                return
            return self.reply(202, created, Location=s.location)
        cube = s.record["properties"].get("type") == "CUBE"
        states = {"/resume": "RUNNING", "/suspend": "SUSPENDED"} if cube else {"/start": "RUNNING", "/stop": "SHUTOFF"}
        if self.command == "POST" and path.removeprefix(PATH) in states:
            if self.headers.get("Content-Type"):
                return self.reply(415)
            if not s.states:
                s.record["properties"]["vmState"] = states[path.removeprefix(PATH)]
        elif op not in (("PATCH", PATH), ("DELETE", PATH)):
            return self.reply(404)
        self.reply(202, Location=s.location)


class TestIonos(Cloud, unittest.TestCase):
    provider, handler, client = provider, IonosHandler, provider.Ionos
    login, private = {"token": SECRET}, {"token", "password"}
    read, write = ("GET", DCS), ("DELETE", PATH)
    inventory, rent, create = ("GET", SERVERS), ("POST", SERVERS), CREATE
    other_offer = OTHER
    sid, bad_ids = SID, (SERVER, "dc/" + SERVER, DC + "/id", SID.replace("a", "g"))
    groups = {"servers", "power", "create", "reinstall"}
    before_delete = 3

    def setUp(self):
        super().setUp()
        s = self.api
        s.record = server(SERVER, "fruit")
        s.pages = {DCS: [{"id": OTHER}, {"id": DC}], DCS + "/" + OTHER + "/servers": [server(SERVER, "other")],
                   SERVERS: [server(OTHER, "first"), s.record],
                   PATH + "/volumes": [{"id": VOLUME, "properties": {"name": "system", "size": 20}},
                                       {"id": OTHER, "properties": {"name": "data", "size": 40}}],
                   PATH + "/cdroms": [{"id": TEMPLATE}],
                   # The address is the example of NicProperties.ips in the API description.
                   PATH + "/nics": [{"id": NEW, "properties": {"ips": None}},
                                    {"id": OTHER, "properties": {"ips": ["10.160.12.12", "2001:db8::7"]}}]}
        s.tasks, s.states, s.lost = [], [], False
        s.location = self.url + BASE + STATUS

    def after_delete(self):
        self.api.pages[SERVERS].remove(self.api.record)
        self.api.pages[SERVERS + "/" + NEW + "/nics"] = self.api.pages[PATH + "/nics"]

    def test_login(self):
        self.token = {}
        self.token = self.ok("sign_in", token=SECRET, user="", password="")["token"]
        self.assertEqual(self.api.calls, [("GET", DCS, {"limit": "1"}, None)])
        self.assertEqual(self.ok("account"), {"name": "IONOS Cloud (token)"})
        self.token = self.ok("sign_in", token="", user="user", password=SECRET)["token"]
        self.assertEqual(self.ok("account"), {"name": "user"})
        for fields in ({"token": "wrong"}, {"user": "user", "password": "wrong"}, {"user": "a"},
                       {"token": SECRET, "user": "user", "password": SECRET}):
            self.error("sign-in", "sign_in", **fields)

    def test_pages_ids_find_disks_and_state(self):
        rows = self.ok("servers")
        self.assertEqual([r["id"] for r in rows], [OTHER + "/" + SERVER, DC + "/" + OTHER, SID])
        self.assertEqual(rows[-1], {"id": SID, "name": "fruit", "address": "10.160.12.12", "label": "fruit · 10.160.12.12"})
        self.assertEqual((rows[1]["address"], rows[1]["label"]), ("", "first · " + DC + "/" + OTHER))
        server = self.ok("server", id=SID)
        self.assertEqual(server, {"id": SID, "name": "fruit", "state": "on", "addresses": ["10.160.12.12", "2001:db8::7"], "memory_mb": 2048,
                                  "arch": "AMD64", "raw": self.api.record,
                                  "disks": [{"name": "system", "size_gb": 20, "key": VOLUME},
                                            {"name": "data", "size_gb": 40, "key": OTHER}]})
        for word in ("fruit", "fruit.internal", SID, "10.160.12.12", "2001:DB8:0::7"):
            self.assertEqual(self.ok("find", word=word), server)
        self.api.record["properties"]["name"] = "web/1"
        self.assertEqual(self.ok("find", word="web/1")["id"], SID)
        self.api.record["properties"]["name"] = "fruit"
        self.api.pages[PATH + "/volumes"][0]["id"] = NEW
        self.assertEqual(self.ok("server", id=SID)["disks"][0]["key"], NEW)
        self.api.pages[SERVERS][0]["properties"]["name"] = "fruit"
        self.error("not-found", "find", word="fruit")
        for state, wanted in (("SHUTOFF", "off"), ("SUSPENDED", "off"), ("SHUTDOWN", "SHUTDOWN"), ("PAUSED", "PAUSED")):
            self.api.record["properties"]["vmState"] = state
            self.assertEqual(self.ok("state", id=SID), wanted)

    def test_boolean_nic_value_is_not_an_address(self):
        self.api.pages[PATH + "/nics"][1]["properties"]["ips"] = [True]
        self.error("not-found", "find", word="0.0.0.1")

    def test_without_a_network_card_it_says_so(self):
        self.api.pages[PATH + "/nics"] = []
        d = self.ok("server", id=SID)
        self.assertEqual((d["addresses"], d["note"]), ([], provider.NO_CARD))
        self.api.pages[PATH + "/nics"] = [{"id": NEW, "properties": {"ips": None}}]
        self.assertNotIn("note", self.ok("server", id=SID))

    def test_power_checks_request_then_vm_and_busy(self):
        s = self.api
        s.tasks, s.states = ["QUEUED", "RUNNING", "DONE"], ["RUNNING", "SHUTDOWN", "SHUTOFF"]
        with mock.patch.object(time, "sleep"), mock.patch.object(provider, "send"):
            self.client(self.login, self.url).power(SID, False)
        self.assertEqual([c[1] for c in s.calls], [PATH, PATH + "/stop", STATUS, STATUS, STATUS, PATH, PATH])
        self.assertEqual(s.calls[1], ("POST", PATH + "/stop", {}, None))
        s.location = BASE + STATUS
        self.ok("power", id=SID, on=True)
        self.assertTrue(self.progress)
        self.assertEqual(s.calls[-3][1], PATH + "/start")
        s.record["metadata"]["state"] = "BUSY"
        self.error("busy", "power", id=SID, on=False)
        self.assertEqual(s.calls[-1][1], PATH)

    def test_a_cube_is_suspended_and_resumed(self):
        s = self.api
        s.record["properties"]["type"] = "CUBE"
        self.ok("power", id=SID, on=False)
        self.assertEqual(s.record["properties"]["vmState"], "SUSPENDED")
        self.assertEqual(self.ok("state", id=SID), "off")
        self.ok("power", id=SID, on=True)
        self.assertEqual([c[1] for c in s.calls if c[0] == "POST"], [PATH + "/suspend", PATH + "/resume"])

    def test_task_failure_timeout_and_location_validation(self):
        s = self.api
        s.tasks = ["FAILED"]
        self.error("refused", "power", id=SID, on=False)
        self.assertEqual(s.calls[-1][1], STATUS)
        s.tasks = [{"status": "DONE", "targets": [{"status": "FAILED"}]}]
        self.error("refused", "delete", id=SID)
        s.states = ["SHUTOFF", "CRASHED"]
        self.error("refused", "power", id=SID, on=True)
        for location in ("https://api.ionos.com" + BASE + STATUS, self.url + BASE + "/datacenters",
                         "//evil.invalid" + BASE + STATUS, BASE + STATUS + "?token=" + SECRET,
                         BASE + "/requests/" + SECRET + "/status"):
            s.location = location
            self.error("refused", "delete", id=SID)
            self.assertEqual(s.calls[-1][0], "DELETE")
        s.location, s.tasks = BASE + STATUS, ["RUNNING"]
        with mock.patch.object(provider, "TIMEOUT", 1), mock.patch.object(provider, "send"):
            with self.assertRaisesRegex(provider.Error, "timed out"):
                self.client(self.login, self.url).delete(SID)
        self.assertEqual(s.calls[-1][1], STATUS)

    def test_failed_or_repeating_inventory_cannot_rent(self):
        self.api.pages[SERVERS].append(self.api.record)
        self.error("away", "create", **CREATE)
        self.assertEqual([call[0] for call in self.api.calls], ["GET"] * 3)

    def test_boot_device_must_be_unambiguous(self):
        self.error("refused", "boot_order", id=SID, order=["HDD"])
        self.assertTrue(all(c[0] == "GET" for c in self.api.calls))
        self.api.record["properties"]["bootVolume"] = {"id": OTHER}
        for order, field, key in [(["HDD"], "bootVolume", OTHER), (["CDROM", "HDD"], "bootCdrom", TEMPLATE)]:
            self.ok("boot_order", id=SID, order=order)
            self.assertEqual(self.api.calls[-2:], [("PATCH", PATH, {}, {field: {"id": key}}), ("GET", STATUS, {}, None)])

    def test_offers_create_and_delete(self):
        self.assertEqual(self.ok("offers"), [{"id": TEMPLATE, "title": "Small", "price": None, "memory_mb": 1024,
                                             "disk_gb": 40, "arch": None, "places": [OTHER, DC]}])
        for arg in ("user_data", "ssh_key"):
            self.error("refused", "create", **dict(CREATE, **{arg: SECRET}))
        # A new Cube has no NIC in this request.
        self.assertIn("address", self.ask("create", **CREATE)["error"]["text"])
        self.assertIn(DC + "/" + NEW, self.progress[0]["say"])
        # The volume is the one in the example at docs.ionos.com/cloud/compute-services/cubes/api-how-tos/create-an-instance.
        order = lambda name, **volume: {"properties": {"name": name, "templateUuid": TEMPLATE, "type": "CUBE"},
                                  "entities": {"volumes": {"items": [{"properties": dict(volume, name=name, type="DAS")}]}}}
        self.assertEqual(self.api.calls[-4:-2], [("POST", SERVERS, {}, order("new", licenceType="LINUX")), ("GET", STATUS, {}, None)])
        self.api.pages[SERVERS].pop()
        self.api.pages[SERVERS + "/" + NEW + "/nics"] = self.api.pages[PATH + "/nics"]
        self.ok("create", **dict(CREATE, name="with-image", image=OTHER, ssh_key="ssh-ed25519 AAAA", user_data="#cloud-config\n"))
        self.assertEqual(self.api.calls[-5][3], order("with-image", image=OTHER, sshKeys=["ssh-ed25519 AAAA"], userData="I2Nsb3VkLWNvbmZpZwo="))

    def test_delete_names_the_volumes_that_stay(self):
        self.api.pages[PATH + "/volumes"][0]["properties"]["type"] = "DAS"
        self.ok("delete", id=SID)
        self.assertEqual(self.api.calls[-2:], [("DELETE", PATH, {"deleteVolumes": "false"}, None), ("GET", STATUS, {}, None)])
        self.assertIn(OTHER, self.progress[-1]["say"])
        self.assertNotIn(VOLUME, self.progress[-1]["say"])

    def test_a_found_order_is_waited_for(self):
        s = self.api
        s.record["properties"]["name"], s.record["metadata"]["state"] = "new", "BUSY"
        with mock.patch.object(provider, "send"), mock.patch.object(
                time, "sleep", side_effect=lambda _: s.record["metadata"].update(state="AVAILABLE")) as pause:
            self.assertEqual(self.client(self.login, self.url).create(**CREATE), {"id": SID})
        pause.assert_called_once()
        self.assertEqual({c[0] for c in s.calls}, {"GET"})

    def test_lost_create_answer_and_duplicate_name(self):
        s = self.api
        s.lost = True
        self.error("away", "create", **CREATE)
        s.pages[SERVERS + "/" + NEW + "/nics"] = s.pages[PATH + "/nics"]
        self.assertEqual(self.ok("create", **CREATE), {"id": DC + "/" + NEW})
        s.pages[SERVERS][0]["properties"]["name"] = "new"
        self.error("refused", "create", **CREATE)
        self.assertEqual([c[0] for c in s.calls], ["GET", "GET", "POST"] + ["GET"] * 9)

    def test_failed_or_unavailable_server(self):
        record = self.api.record
        for state in ("FAILED", "INACTIVE", "DESTROYING", None):
            record["metadata"]["state"] = state
            self.error("refused", "create", **dict(CREATE, name="fruit"))
        record["metadata"]["state"] = "AVAILABLE"
        record["properties"]["vmState"] = "SUSPENDED"
        self.error("refused", "create", **dict(CREATE, name="fruit"))
        self.assertEqual({c[0] for c in self.api.calls}, {"GET"})

    def test_busy_then_failed(self):
        s = self.api
        s.record["metadata"]["state"] = "BUSY"
        with mock.patch.object(time, "sleep", side_effect=lambda _: s.record["metadata"].update(state="FAILED")), \
                mock.patch.object(provider, "send"), self.assertRaises(provider.Error):
            self.client(self.login, self.url).create(**dict(CREATE, name="fruit"))

    def test_refused_read_after_acceptance_keeps_order(self):
        self.api.fail, self.api.failures = ("GET", STATUS), [403]
        self.error("refused", "create", **CREATE)
        self.api.pages[SERVERS].pop()
        self.error("refused", "create", **CREATE)
        self.assertEqual(self.order_count(), 1)

    def test_id_before_failed_status(self):
        self.api.tasks = ["FAILED"]
        self.error("refused", "create", **CREATE)
        self.assertIn(DC + "/" + NEW, self.progress[0]["say"])
        self.assertEqual(self.api.calls[-1][1], STATUS)
