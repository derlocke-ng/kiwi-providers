import unittest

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
    offers = [{"id": "small", "title": "Small", "price": 4.99, "memory_mb": 2048, "disk_gb": 40,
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
        self.assertEqual(self.ok("offers"), [])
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

    def test_requires_existing_ssh_key_id(self):
        self.error("refused", "create", **dict(CREATE, ssh_key="ssh-rsa public key"))
        self.assertFalse(self.api.changes())
