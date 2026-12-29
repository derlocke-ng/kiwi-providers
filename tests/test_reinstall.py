"""An existing server anew with a stock system and a start configuration, at the four companies whose API can do it."""
import base64
import json
import unittest

from aws import provider as aws
from contabo import provider as contabo
from hetzner import provider as hetzner
from ionos import provider as ionos
from tests import test_aws, test_contabo, test_hetzner, test_ionos
from tests.cloud import Cloud
from tests.hosting import Hosting

SCRIPT = "#!/bin/bash\necho start\n"
START = {"cloud-init": SCRIPT, "ignition": '{"ignition": {"version": "3.4.0"}}', "public": "ssh-ed25519 AAAAexample"}
DEBIAN = "11111111-aaaa-bbbb-cccc-222222222222"
AMI = "ami-0123456789abcdef0"




class Tools:
    def refused(self, kind, words, **args):
        self.error(kind, "reinstall", id=self.id, start=dict(START, **args))
        said = getattr(self, "answer", None) or self.lines[-1]
        self.assertIn(words, said["error"]["text"])


class HostingTools(Tools):
    login_of = None
    setUp, ask = Hosting.setUp, Hosting.ask

    def ok(self, method, **args):
        answer = self.ask(method, **args)
        self.assertEqual(list(answer), ["ok"], answer)
        return answer["ok"]

    def error(self, kind, method, **args):
        answer = self.ask(method, **args)
        self.assertEqual(answer.get("error", {}).get("kind"), kind, answer)
        self.answer = answer


class TestHetzner(HostingTools, unittest.TestCase):
    provider, id = hetzner, "7"

    class stub(test_hetzner.HetznerAPI):
        def reply(self, method, path, body, params):
            if path == test_hetzner.ACTION + "rebuild" and method == "POST":
                self.commands.append("rebuild")
                return 201, {"action": {"id": 88, "status": "running"}, "root_password": "rescue-password"}
            return super().reply(method, path, body, params)

    def test_rebuilt_with_the_start_configuration(self):
        self.assertIsNone(self.ok("reinstall", id="7", start=START))
        self.assertEqual(self.api.changes(), [("POST", test_hetzner.ACTION + "rebuild", {"image": "debian-13", "user_data": SCRIPT})])

    def test_an_armed_rescue_system_would_start_instead(self):
        self.api.records[1]["rescue_enabled"] = True
        self.ok("reinstall", id="7", start=START)
        self.assertEqual([p.rpartition("/")[2] for _, p, _ in self.api.changes()], ["disable_rescue", "rebuild"])

    def test_refused_before_anything_is_erased(self):
        self.api.records[1]["protection"] = {"delete": True, "rebuild": True}
        self.refused("refused", "nothing was erased")
        self.api.records[1].update(protection={"rebuild": False}, iso={"id": 13, "type": "public", "name": "x.iso"})
        self.refused("refused", "An ISO is attached")
        self.api.records[1].update(iso=None, locked=True)
        self.refused("busy", "locked")
        self.api.records[1]["locked"] = False
        self.refused("refused", "too long", **{"cloud-init": "x" * 32769})
        self.ok("reinstall_ready", id="7")
        self.assertEqual(self.api.changes(), [])

    def test_a_volume_is_a_disk_too(self):
        self.api.records[1]["volumes"] = [4711]
        self.assertEqual([d["key"] for d in self.ok("server", id="7")["disks"]][1:], ["4711"])

    def test_a_lost_answer_is_not_asked_again(self):
        for status, kind in (("cut", "away"), (503, "away"), (403, "refused")):
            self.api.calls.clear()
            self.api.fail("POST", test_hetzner.ACTION + "rebuild", status)
            self.error(kind, "reinstall", id="7", start=START)
            self.assertEqual(len(self.api.changes()), 1)

    def test_a_rebuild_that_failed(self):
        self.api.failed = True
        self.refused("refused", "failed")


class TestContabo(HostingTools, unittest.TestCase):
    provider, id = contabo, "7"

    class stub(test_contabo.ContaboAPI):
        after = ["installing", "running"]
        images = [("Ubuntu 24.04", "u"), ("debian-12", "old"), ("debian-13", DEBIAN), ("debian-13-plesk", "p")]

        def reply(self, method, path, body, params):
            if method == "GET" and path == "/v1/compute/images":
                assert params["standardImage"] == "true"
                return 200, self.page([{"imageId": i, "name": n, "standardImage": True} for n, i in self.images], params, "data")
            if method == "PUT" and path == test_contabo.INSTANCE:
                self.states = list(self.after)
                return 200, {"data": [{"instanceId": 7, "tenantId": "DE"}]}
            return super().reply(method, path, body, params)

    def test_reinstalled_with_the_newest_debian(self):
        self.assertIsNone(self.ok("reinstall", id="7", start=START))
        self.assertEqual(self.api.changes(), [("PUT", test_contabo.INSTANCE, {"imageId": DEBIAN, "userData": SCRIPT, "defaultUser": "root"})])

    def test_refused_before_anything_is_erased(self):
        self.api.images = [("Ubuntu 24.04", "u")]
        self.refused("not-found", "nothing was erased")
        self.api.records[1]["cancelDate"] = "2027-01-31"
        self.refused("refused", "cancelled")
        del self.api.records[1]["cancelDate"]
        self.api.records[1]["status"] = "installing"
        self.refused("busy", "busy")
        self.api.records[1]["status"] = "running"
        self.api.images = [("Debian 12 (Bookworm)", "old"), ("Debian 13 (Trixie)", DEBIAN), ("Debian 14 (Docker)", "app")]
        self.assertEqual(self.ok("reinstall_ready", id="7"), DEBIAN)
        self.assertEqual(self.api.changes(), [])

    def test_stopped_on_the_way(self):
        self.api.after = ["stopped", "stopped", "installing", "running"]
        self.assertIsNone(self.ok("reinstall", id="7", start=START))

    def test_its_address_without_dhcp(self):
        self.assertIsNone(self.ok("server", id="7")["network"])
        self.api.records[1]["ipConfig"] = {"v4": {"ip": "203.0.113.7", "netmaskCidr": 19, "gateway": "203.0.96.1"}, "v6": None}
        self.assertEqual(self.ok("server", id="7")["network"],
                         {"address": "203.0.113.7/19", "gateway": "203.0.96.1", "dns": ["8.8.8.8", "8.8.4.4"]})

    def test_a_lost_answer_is_not_asked_again(self):
        self.api.fail("PUT", test_contabo.INSTANCE, "cut")
        self.error("away", "reinstall", id="7", start=START)
        self.assertEqual(len(self.api.changes()), 1)


class CloudTools(Tools):
    setUp, ask, ok, error = Cloud.setUp, Cloud.ask, Cloud.ok, Cloud.error


class TestIonos(CloudTools, unittest.TestCase):
    provider, id, login = ionos, test_ionos.SID, {"token": test_ionos.SECRET}
    VOLUMES, OLD, FRESH = test_ionos.PATH + "/volumes", test_ionos.VOLUME, "33333333-2222-3333-4444-555555555555"

    class handler(test_ionos.IonosHandler):
        def respond(self, raw):
            s, path = self.server, self.path.partition("?")[0].removeprefix(test_ionos.BASE)
            op, body = (self.command, path), json.loads(raw) if raw else None
            dc = test_ionos.DCS + "/" + test_ionos.DC
            if op == ("GET", dc):
                return self.reply(200, {"id": test_ionos.DC, "properties": {"location": "de/fra"}})
            if op == ("GET", "/locations/de/fra"):
                return self.reply(200, {"properties": {"imageAliases": s.aliases}})
            wanted = {("POST", dc + "/volumes"): "make", ("POST", TestIonos.VOLUMES): "attach",
                      ("DELETE", TestIonos.VOLUMES + "/" + TestIonos.OLD): "detach", ("DELETE", dc + "/volumes/" + TestIonos.OLD): "delete"}
            if op in wanted or op == ("PATCH", test_ionos.PATH):
                s.steps.append((wanted.get(op, "boot"), body))
                if self.failure(op):
                    return None
                return self.reply(202, {"id": TestIonos.FRESH} if op[1].endswith(dc + "/volumes") else b"", Location=s.location)
            if op[0] == "POST" and path.startswith(test_ionos.PATH + "/"):
                s.steps.append((path.rpartition("/")[2], None))
            return super().respond(raw)

    def setUp(self):
        Cloud.setUp(self)
        s = self.api
        s.record = test_ionos.server(test_ionos.SERVER, "fruit")
        s.pages = {test_ionos.SERVERS: [s.record], self.VOLUMES: [{"id": self.OLD, "properties": {
                       "name": "system", "size": 40, "type": "SSD", "availabilityZone": "ZONE_1"}}],
                   test_ionos.PATH + "/nics": [{"id": test_ionos.NEW, "properties": {"ips": ["203.0.113.7"]}}]}
        s.tasks, s.states, s.lost, s.steps = [], [], False, []
        s.aliases = ["ubuntu:latest", "debian:latest", "debian:12", "debian:13"]
        s.location = self.url + test_ionos.BASE + test_ionos.STATUS

    def test_a_new_boot_volume_and_the_old_one_deleted(self):
        self.assertIsNone(self.ok("reinstall", id=self.id, start=START))
        steps = dict(self.api.steps)
        self.assertEqual([s for s, _ in self.api.steps], ["stop", "make", "attach", "boot", "detach", "delete", "start"])
        self.assertIn({"made": "volume " + self.FRESH}, self.progress)
        made = steps["make"]["properties"]
        self.assertEqual(base64.b64decode(made.pop("userData")).decode(), SCRIPT)
        self.assertEqual(made, {"name": "system", "type": "SSD", "size": 40, "bus": "VIRTIO", "availabilityZone": "ZONE_1",
                                "imageAlias": "debian:13", "sshKeys": [START["public"]]})
        self.assertEqual((steps["attach"], steps["boot"]), ({"id": self.FRESH}, {"bootVolume": {"id": self.FRESH}}))

    def test_refused_before_anything_is_erased(self):
        self.api.record["properties"]["type"] = "CUBE"
        self.refused("not-able", "Take a vCPU or Dedicated Core server")
        self.api.record["properties"]["type"] = "VCPU"
        self.api.aliases = ["ubuntu:latest"]
        self.refused("not-found", "nothing was erased")
        self.api.pages[self.VOLUMES].append({"id": test_ionos.OTHER, "properties": {"name": "data", "size": 40, "type": "HDD"}})
        self.refused("refused", "2 volumes")
        self.api.pages[self.VOLUMES].pop()
        self.api.aliases = ["debian:13"]
        self.api.record["properties"]["bootCdrom"] = {"id": test_ionos.OTHER}
        self.refused("refused", "starts from a CD-ROM, so nothing was erased")
        self.api.record["properties"].update(bootCdrom=None, vmState="PAUSED")
        self.refused("busy", "between power states")
        self.api.record["properties"]["vmState"] = "RUNNING"
        self.ok("reinstall_ready", id=self.id)
        self.assertEqual(self.api.steps, [])

    def test_nothing_new_that_costs_money_before_the_server_is_off(self):
        self.api.fail, self.api.failures = ("POST", test_ionos.PATH + "/stop"), [422]
        self.error("refused", "reinstall", id=self.id, start=START)
        self.assertNotIn("make", dict(self.api.steps))

    def test_a_volume_left_behind_is_named(self):
        dc = test_ionos.DCS + "/" + test_ionos.DC
        for op, words in ((("POST", dc + "/volumes"), "attached to no server"), (("POST", self.VOLUMES), "The new volume " + self.FRESH),
                          (("PATCH", test_ionos.PATH), "The new volume " + self.FRESH),
                          (("DELETE", self.VOLUMES + "/" + self.OLD), "The old volume " + self.OLD),
                          (("DELETE", dc + "/volumes/" + self.OLD), "The old volume " + self.OLD)):
            for failure in (422, "cut"):
                with self.subTest(op=op, failure=failure):
                    self.api.fail, self.api.failures = op, [failure]
                    self.api.record["properties"]["vmState"] = "RUNNING"
                    self.refused("refused" if failure == 422 else "away", words)
                    self.assertIn("costs money until you delete it", self.answer["error"]["text"])


class TestAWS(CloudTools, unittest.TestCase):
    provider, id, login = aws, test_aws.SID, test_aws.LOGIN

    class handler(test_aws.AwsHandler):
        def do_GET(self):
            s = self.server
            s.streams.append(self.path)
            regions = {test_aws.REGION: {"image": AMI}} if s.known else {}
            self.reply(200, {"architectures": {"x86_64": {"images": {"aws": {"regions": regions}}}}})

        def reply(self, status, data=b"", **headers):
            # (what the shared stand-in does not know comes here as 404)
            action, params = self.server.calls[-1] if self.command == "POST" and self.server.calls else ("", {})
            if status == 404 and action == "DescribeInstanceAttribute":
                status, data = 200, test_aws.xml(action + "Response", {params["Attribute"]: {"value": self.server.shutdown_is}})
            elif status == 404 and action == "ModifyInstanceAttribute":
                self.server.modified = self.server.record["instanceState"]["name"], params["UserData.Value"]
                status, data = 200, test_aws.xml(action + "Response", {"return": "true"})
            super().reply(status, data, **headers)

    def setUp(self):
        Cloud.setUp(self)
        s = self.api
        s.record = test_aws.instance(test_aws.SID, "fruit")
        s.record["networkInterfaceSet"] = [{"association": {"publicIp": "203.0.113.7", "ipOwnerId": "123456789012"}}]
        s.instances = [s.record]
        s.status, s.session, s.error, s.bad, s.change = 400, test_aws.SESSION, None, None, None
        s.tasks, s.states, s.snap_states, s.snaps = ["pending", "in-progress"], [], [], []
        s.rented, s.lost, s.hidden, s.refused = set(), False, False, {}
        s.streams, s.known, s.shutdown_is, s.modified = [], True, "stop", None

    def changes(self):
        return [a for a, _ in self.api.calls if not a.startswith(("Describe", "Get"))]

    def test_stopped_for_the_configuration_and_running_for_the_volume(self):
        self.assertIsNone(self.ok("reinstall", id=self.id, start=START))
        self.assertEqual(self.changes(), ["StopInstances", "ModifyInstanceAttribute", "StartInstances", "CreateReplaceRootVolumeTask"])
        self.assertEqual((self.api.modified[0], base64.b64decode(self.api.modified[1]).decode()), ("stopped", START["ignition"]))
        task = dict(self.api.calls)["CreateReplaceRootVolumeTask"]
        self.assertEqual((task["ImageId"], task["DeleteReplacedRootVolume"], "SnapshotId" in task), (AMI, "true", False))
        self.assertEqual(self.api.streams, ["/streams/stable.json"])

    def test_refused_before_anything_is_erased(self):
        self.api.shutdown_is = "terminate"
        self.refused("refused", "would delete the instance")
        self.api.shutdown_is, self.api.known = "stop", False
        self.refused("not-found", "nothing was erased")
        self.api.record["networkInterfaceSet"][0]["association"]["ipOwnerId"] = "amazon"
        self.refused("refused", "no Elastic IP")
        self.api.record["networkInterfaceSet"][0]["association"]["ipOwnerId"], self.api.known = "123456789012", True
        self.assertEqual(self.ok("reinstall_ready", id=self.id), AMI)
        self.assertEqual(self.changes(), [])

    def test_a_root_volume_that_was_not_replaced(self):
        self.api.tasks = ["pending", "failed"]
        self.refused("refused", "failed to replace")


class TestWhoCan(unittest.TestCase):
    def test_digitalocean_cannot(self):
        # https://docs.digitalocean.com/products/droplets/how-to/provide-user-data/, read 2026-12-29:
        # "You cannot modify user data after a Droplet is created."
        from pathlib import Path
        from tests import check
        root = Path(__file__).resolve().parents[1]
        self.assertEqual({p: "reinstall" in check.manifest(root / p)["can"] for p in ("aws", "contabo", "digitalocean", "hetzner", "ionos")},
                         {"aws": True, "contabo": True, "digitalocean": False, "hetzner": True, "ionos": True})


if __name__ == "__main__":
    unittest.main()
