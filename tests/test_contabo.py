import unittest
from unittest import mock

from contabo import provider
from tests.hosting import API, Hosting, IP, V6, CREATE, FORM, AUTH

INSTANCES = "/v1/compute/instances"
INSTANCE = INSTANCES + "/7"
ACTION = INSTANCE + "/actions/"
SNAPS = INSTANCE + "/snapshots"


class ContaboAPI(API):
    hosts = ["https://api.contabo.com", "https://auth.contabo.com"]
    login, probe = FORM, {"size": "1"}
    account = {"id": "43434", "tenant": "DE", "name": FORM["username"]}
    collection, key, name_field = INSTANCES, "data", "displayName"
    running, off, intermediate = "running", "stopped", "provisioning"
    start, stop, shutdown = "start", "stop", ACTION + "shutdown"
    create_body = {"displayName": "new-pear", "productId": "small", "region": "EU", "sshKeys": [123],
                   "period": 1, "userData": CREATE["user_data"]}
    deletion = ("POST", INSTANCE + "/cancel", {})
    delete_answer = {"cancelDate": "2027-01-31"}
    snapshot_calls = [("POST", SNAPS, {"name": "copy", "description": "save"}),
                      ("POST", SNAPS + "/snap-7/rollback", {}), ("DELETE", SNAPS + "/snap-7", None)]
    offers = [{"id": pid, "title": title, "price": None, "memory_mb": None, "disk_gb": disk, "arch": None,
               "places": provider.REGIONS} for pid, title, disk in provider.PRODUCTS] + [
              {"id": "small", "title": "Small", "price": 4.99, "memory_mb": 2048, "disk_gb": 40,
               "arch": None, "places": ["EU"]}]

    def record(self, sid, name):
        return {"instanceId": sid, "name": "vmi%d" % sid, "displayName": name, "status": "running", "region": "EU",
                "customerId": "43434", "tenantId": "DE", "ramMb": 2048, "diskMb": 40960, "sshKeys": [123],
                "ipConfig": {"v4": {"ip": IP if sid == 7 else None}, "v6": {"ip": V6 if sid == 7 else None}},
                "additionalIps": [{"v4": {"ip": "198.51.100.%d" % sid}}]}

    def page(self, rows, params, key):
        p = int(params.get("page", 1))
        return {"data": rows[p-1:p], "_pagination": {"page": p, "totalPages": len(rows), "totalElements": len(rows), "size": 1},
                "_links": {"next": "https://other.invalid/trap"}}

    def detail(self, row):
        return {"data": [row]}

    def created(self, row):
        return 201, {"data": [{"instanceId": row["instanceId"], "status": "provisioning"}]}

    def reply(self, method, path, body, params):
        if method == "GET":
            if path == SNAPS:
                rows = [{"instanceId": i, "snapshotId": "snap-%d" % i, "name": "copy",
                         "createdDate": "2026-12-01"} for i in self.snap_ids]
                return 200, self.page(rows, params, "data")
            if path in [INSTANCES + "/6/products/available", INSTANCE + "/products/available"]:
                return 200, {"data": [{"productId": "small", "ramSizeGb": 2, "diskSizeGb": 40,
                                       "vsPrice": 4.99, "name": "Small"}]}
        if method == "POST":
            if path.startswith(ACTION):
                command = path.removeprefix(ACTION)
                self.change(command)
                return 201, {"data": [{"instanceId": 7, "action": command}]}
            if path == INSTANCE + "/cancel":
                return 201, {"data": [dict(self.delete_answer, instanceId=7)]}
            if path == SNAPS + "/snap-7/rollback":
                return 200, {"_links": {"self": path}}
            if path == SNAPS:
                return 201, {"data": [dict(body, instanceId=7, snapshotId="snap-7")]}
        if method == "DELETE" and path == SNAPS + "/snap-7":
            return 204, None
        return 404, None


class TestContabo(Hosting, unittest.TestCase):
    provider, client, stub = provider, provider.Contabo, ContaboAPI

    def test_oauth_form_once_per_process_and_redirect(self):
        self.ok("servers")
        self.assertEqual(self.http.forms, [dict(FORM, grant_type="password")])
        self.assertEqual(self.http.urls[0], AUTH)
        self.api.redirect_login = True
        self.error("sign-in", "sign_in", **FORM)
        self.assertEqual(len(self.http.urls), 4)
        self.assertEqual(self.http.urls[-1], AUTH)

    def test_empty_account_and_existing_instance_catalogue(self):
        self.api.records.clear()
        self.assertEqual(self.ok("account"), {"name": FORM["username"]})
        # Somebody without an instance can still order: the products of the API description.
        rows = self.ok("offers")
        self.assertEqual(rows[0], {"id": "V153", "title": "Cloud VPS 4", "price": None, "memory_mb": None, "disk_gb": 100,
                                   "arch": None, "places": provider.REGIONS})
        self.assertTrue(all(path == INSTANCES for _, path in self.api.paths()))

    def test_find_provider_name_and_extra_address(self):
        self.assertEqual(self.ok("find", word="vmi7")["name"], "pear")
        self.assertEqual(self.ok("find", word="198.51.100.7")["id"], "7")

    def test_rescue_and_restart_only_from_rescue(self):
        self.ok("rescue_off", id="7")
        self.ok("rescue_on", id="7")
        self.assertTrue(self.ok("rescue", id="7")["active"])
        self.ok("rescue_off", id="7")
        self.assertFalse(self.ok("rescue", id="7")["active"])
        self.assertEqual(self.api.changes(), [("POST", ACTION + "rescue", {"sshKeys": [123]}),
                                              ("POST", ACTION + "restart", None)])

    def test_price_without_the_discount_of_a_change(self):
        # Fields and amounts from the example at GET .../products/available (api-v1.yaml).
        product = {"productId": "V153", "name": "VPS M", "ramSizeGb": 8, "diskSizeGb": 200, "vsPrice": 4.99, "vsOriginalPrice": 6.5}
        reply = self.api.reply
        for relocate, places in ((False, provider.REGIONS), (True, provider.REGIONS[1:])):
            answer = 200, {"data": [dict(product, locationChangeRequired=relocate)]}
            with mock.patch.object(self.api, "reply", side_effect=lambda m, path, *a: answer if path.endswith("/available") else reply(m, path, *a)):
                row = self.ok("offers")[0]
            self.assertEqual((row["id"], row["price"], row["memory_mb"], row["disk_gb"], row["places"]), ("V153", 6.5, 8192, 100, places))

    def test_cancelled_instance_is_no_answer_to_an_order(self):
        # cancelDate as in the example of the instance record (api-v1.yaml).
        self.api.records.append(dict(self.api.record(8, CREATE["name"]), cancelDate="2021-06-03"))
        self.assertEqual(self.ok("create", **CREATE)["id"], "9")
        self.assertEqual(self.ok("create", **CREATE)["id"], "9")
        self.assertEqual(len(self.api.changes()), 1)

    def test_order_that_needs_a_person(self):
        self.api.new_states = ["pending_payment"]
        self.error("busy", "create", **CREATE)
        self.assertIn("9", self.lines[-1]["error"]["text"])

    def test_missing_addresses(self):
        self.api.records[1].update(ipConfig=None, additionalIps=[{"v4": None}], displayName=None)
        self.assertEqual(self.ok("server", id="7")["addresses"], [])
        self.error("not-found", "find", word="nobody")

    def test_token_is_renewed_before_it_ends(self):
        client = self.client(self.token, self.url)
        with mock.patch.object(client, "_request", return_value=(200, {}, b'{"access_token": "abc", "expires_in": 300}')) as asked, \
                mock.patch.object(provider, "time") as clock:
            clock.monotonic.return_value = 0
            client._token()
            clock.monotonic.return_value = 269
            client._token()
            self.assertEqual(asked.call_count, 1)
            clock.monotonic.return_value = 270
            client._token()
            self.assertEqual(asked.call_count, 2)

    def test_snapshot_names_and_no_empty_description(self):
        for name in ("a" * 31, "copy_1", "caf\u00e9"):
            self.error("refused", "snapshot", id="7", name=name)
        self.assertFalse(self.api.changes())
        self.ok("snapshot", id="7", name="Snapshot-Server")
        self.assertEqual(self.api.changes(), [("POST", SNAPS, {"name": "Snapshot-Server"})])

    def test_rollback_never_takes_newer_snapshots_along(self):
        rows = [{"instanceId": 7, "snapshotId": "snap%d" % i, "name": name, "createdDate": date} for i, name, date in
                ((1628603855, "Snapshot-Server", "2021-06-02T12:32:03.363Z"), (1628603856, "later", "2021-06-03T12:32:03.363Z"))]
        reply = self.api.reply
        answer = lambda m, path, body, params: (200, self.api.page(rows, params, "data")) if (m, path) == ("GET", SNAPS) else (
            (200, {}) if path.endswith("/rollback") else reply(m, path, body, params))
        with mock.patch.object(self.api, "reply", side_effect=answer):
            self.error("refused", "revert", id="7", name="Snapshot-Server")
            self.assertFalse(self.api.changes())
            self.ok("revert", id="7", name="later")
        self.assertEqual(self.api.changes(), [("POST", SNAPS + "/snap1628603856/rollback", {})])

    def test_power_on_in_the_rescue_system(self):
        # kiwi-server powers off, asks for the rescue system and powers on.
        self.api.records[1]["status"] = "stopped"
        self.ok("rescue_on", id="7")
        self.ok("power", id="7", on=True)
        self.assertEqual(self.api.commands, ["rescue"])

    def test_requires_existing_ssh_key_id(self):
        self.error("refused", "create", **dict(CREATE, ssh_key="ssh-rsa public key"))
        self.assertFalse(self.api.changes())
