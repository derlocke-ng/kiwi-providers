import unittest
from unittest import mock

from digitalocean import provider
from tests.hosting import API, Hosting, Locking, IP, V6, ECHO, CREATE, ACCESS

DROPLETS = "/v2/droplets"
DROPLET = DROPLETS + "/7"
ACTIONS = DROPLET + "/actions"


class DropletAPI(API):
    hosts = "https://api.digitalocean.com"
    collection, key = DROPLETS, "droplets"
    account, probe = {"name": "DigitalOcean account"}, {"per_page": "1"}
    running, off, intermediate = "active", "off", "new"
    start, stop, shutdown = "power_on", "power_off", ACTIONS
    busy_status = 422
    tasks = ACTIONS + "/88"
    create_body = {"name": "new-pear", "region": "EU", "size": "small", "ssh_keys": [123],
                   "image": "ubuntu-24-04-x64", "user_data": CREATE["user_data"]}
    deletion = ("DELETE", DROPLET, None)
    snapshot_calls = [("POST", ACTIONS, {"type": "snapshot", "name": "copy"}),
                      ("POST", ACTIONS, {"type": "rebuild", "image": 77}), ("DELETE", "/v2/snapshots/77", None)]
    offers = [{"id": "small", "title": "Small", "price": 5, "places": ["EU"], "memory_mb": 2048,
               "disk_gb": 40, "arch": None}]
    pending = total_only = False
    reset = 9

    def record(self, sid, name):
        network = {"v4": [{"ip_address": "10.0.0.%d" % sid, "type": "private"}], "v6": []}
        if sid == 7:
            network["v4"].append({"ip_address": IP, "type": "public"})
            network["v6"].append({"ip_address": V6, "type": "public"})
        return {"id": sid, "name": name, "status": "active", "memory": 2048, "disk": 40, "networks": network}

    def page(self, rows, params, key):
        p = int(params.get("page", 1))
        links = {}
        if p < len(rows) and not self.total_only:
            links["pages"] = {"next": "https://other.invalid/trap?page=%d&token=%s" % (p+1, ACCESS)}
        return {key: rows[p-1:p], "links": links, "meta": {"total": len(rows)}}

    def detail(self, row):
        return {"droplet": row}

    def created(self, row):
        # The links are those of the example for 202 at POST /v2/droplets (DigitalOcean-public.v2.yaml).
        return 202, dict(self.detail(row), links={"actions": [
            {"id": 7515, "rel": "create", "href": "https://api.digitalocean.com/v2/actions/7515"}]})

    def reply(self, method, path, body, params):
        if method == "GET":
            if path == self.tasks:
                status = "in-progress" if self.pending else "errored" if self.failed else "completed"
                return 200, {"action": {"id": 88, "status": status, "message": ECHO}}
            if path == DROPLETS + "/9/actions/7515":
                return 200, {"action": {"id": 7515, "status": "errored" if self.failed else "completed", "message": ECHO}}
            if path == "/v2/sizes":
                size = {"slug": "small", "description": "Small", "memory": 2048, "disk": 40,
                        "price_monthly": 5, "regions": ["EU"], "available": True}
                return 200, self.page([dict(size, available=False), dict(size, regions=[]), size], params, "sizes")
            if path == "/v2/snapshots" and params.get("resource_type") == "droplet":
                rows = [{"id": str(i+70), "resource_type": "droplet", "resource_id": str(i),
                         "name": "copy", "created_at": "2026-12-01"} for i in self.snap_ids]
                return 200, self.page([dict(rows[-1], resource_type="volume")] + rows, params, "snapshots")
        if method == "POST" and path == ACTIONS:
            self.change(body["type"])
            return 201, {"action": {"id": 88, "status": "in-progress"}}
        if method == "DELETE" and path in (DROPLET, "/v2/snapshots/77"):
            return 204, None
        return 404, None


class TestDigitalOcean(Hosting, Locking, unittest.TestCase):
    provider, client, stub = provider, provider.DigitalOcean, DropletAPI

    def test_total_fallback_and_private_address(self):
        self.api.total_only = True
        self.assertEqual(self.ok("find", word="10.0.0.7")["id"], "7")

    def test_no_rescue_or_iso_endpoints(self):
        for method in ("rescue", "rescue_on", "rescue_off", "attached", "detach"):
            self.error("not-able", method, id="7")
        self.assertFalse(self.http.urls)

    def test_plain_utf8_limit_and_fingerprint(self):
        self.error("refused", "create", **dict(CREATE, user_data="é" * 32769))
        self.assertFalse(self.api.changes())
        self.ok("create", **dict(CREATE, ssh_key="aa:bb", image="own-image"))
        self.assertEqual(self.api.changes()[0][2], dict(self.api.create_body, ssh_keys=["aa:bb"], image="own-image"))

    def test_creation_waits_for_the_linked_action(self):
        self.ok("create", **CREATE)
        self.assertEqual(self.api.paths()[-2:], [("GET", DROPLETS + "/9/actions/7515"), ("GET", DROPLETS + "/9")])
        self.api.records.pop()
        self.api.failed = True
        self.error("refused", "create", **dict(CREATE, name="second"))
        self.assertIn("Droplet 9 ", self.lines[0]["say"])

    def test_locked_droplet_is_busy(self):
        self.api.records[1]["locked"] = True
        self.assertEqual(self.ok("snapshot_problems", id="7", online=True), ["The server is busy."])
        for method, args in (("power", {"on": False}), ("snapshot", {"name": "copy"})):
            self.error("busy", method, id="7", **args)
        self.assertFalse(self.api.changes())

    def test_ipv6_in_any_spelling(self):
        # The address is the example of network_v6.ip_address in DigitalOcean-public.v2.yaml.
        self.api.records[1]["networks"]["v6"][0]["ip_address"] = "2604:a880:0:1010::18a:a001"
        self.assertEqual(self.ok("find", word="2604:A880:0000:1010:0000:0000:018A:A001")["id"], "7")

    def test_pending_action_timeout(self):
        self.api.pending = True
        with mock.patch.object(provider, "TASK_TIMEOUT", 1), mock.patch.object(provider, "send"):
            with self.assertRaises(provider.Error) as failure:
                self.client(self.token, self.url).power("7", False)
        self.assertEqual(failure.exception.kind, "away")
        self.assertEqual(self.api.paths()[-1], ("GET", self.api.tasks))
        self.assertEqual(self.api.commands, ["shutdown"])
